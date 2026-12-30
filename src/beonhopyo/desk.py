"""The ticket desk: who holds what and who is next. State is one SQLite file per user, and every change is one
transaction, so any number of processes can come to the desk at once.

The rules, all in _settle():
1. Tickets whose holder is gone or whose time is up are taken back.
2. Waiting tickets are looked at in order of their number. One that can get everything it needs gets all of it at once.
   One that cannot gets nothing, but what it needs is kept from later tickets. So nobody holds one thing while waiting
   for another, and a request for much is not overtaken forever by requests for little.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import proc
from .needs import Need, Pool, Problem, assign_ports, ports_text, size_text
from .ports import is_free

SCHEMA = 1
PATIENCE = 300  # seconds a place in the queue, or a granted ticket nobody has picked up, is kept without being asked about
UNNAMED = "unnamed"

TABLES = """
CREATE TABLE tickets(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  state TEXT NOT NULL,            -- waiting, granted (its owner has not seen it yet) or held
  wrapped INTEGER NOT NULL,       -- 1: belongs to a running command. 0: taken by hand, has a time limit
  pid INTEGER, born TEXT,         -- the process it belongs to, if any
  child INTEGER, child_born TEXT, -- the command itself, which can outlive its wrapper
  who TEXT NOT NULL, needs TEXT NOT NULL,
  made REAL NOT NULL, seen REAL NOT NULL, since REAL, seconds REAL, until REAL);
CREATE TABLE held(ticket INTEGER NOT NULL, need INTEGER NOT NULL, space TEXT NOT NULL, unit TEXT, n INTEGER NOT NULL);
CREATE UNIQUE INDEX one_holder ON held(space, unit) WHERE unit IS NOT NULL;
CREATE TABLE uses(space TEXT NOT NULL, at REAL NOT NULL, n INTEGER NOT NULL);
CREATE TABLE pools(name TEXT PRIMARY KEY, pool TEXT NOT NULL);
"""


def home() -> Path:
    if own := os.environ.get("BEONHOPYO_HOME"):
        path = Path(os.path.expanduser(own))
        if not path.is_absolute():  # it would be another desk in every folder, and nobody would notice
            raise Problem(f'BEONHOPYO_HOME must be a full path, not "{own}". Otherwise every folder has tickets of its own.')
        return path
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "beonhopyo"


@dataclass
class Ticket:
    id: int
    state: str
    who: str
    needs: list[Need]
    env: dict[str, str] = field(default_factory=dict)
    until: float | None = None
    why: list[str] = field(default_factory=list)  # what a waiting ticket waits for

    @property
    def mine(self) -> bool:
        return self.state == "held"


class View:
    """What is taken at this moment, counting what is kept for tickets further ahead."""

    def __init__(self) -> None:
        self.units: dict[tuple[str, str], str] = {}  # (space, unit): who has it, in words
        self.sums: dict[str, int] = {}
        self.closed: dict[str, str] = {}  # sizes and rates that a ticket ahead is saving up for


class Desk:
    def __init__(self, folder: Path | None = None, port_test=is_free, clock=time.time):
        self.folder = Path(folder or home())
        self.port_test, self.clock = port_test, clock
        file = self.folder / "tickets.db"
        try:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.db = sqlite3.connect(file, timeout=30, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            if self._version() == 0:
                with self._change():
                    if self._version() == 0:
                        for statement in re.sub(r"--.*", "", TABLES).split(";"):
                            self.db.execute(statement)
                        self.db.execute(f"PRAGMA user_version={SCHEMA}")
            version = self._version()
        except (OSError, sqlite3.Error) as e:
            raise Problem(f"Cannot use the state file {file}: {e}. Set BEONHOPYO_HOME to a folder you can write to.") from e
        if version != SCHEMA:
            self.close()
            raise Problem(f"{file} was made by another version of beonhopyo. When nothing is running under it, delete it.")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Desk:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    @contextmanager
    def _change(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    # what people and programs call

    def known_pools(self) -> dict[str, Pool]:
        """Pools as they were last declared, so that a request from another folder means the same thing."""
        return {r["name"]: Pool.from_dict(json.loads(r["pool"])) for r in self.db.execute("SELECT * FROM pools ORDER BY name")}

    def ask(self, needs: list[Need], who: str, *, wrapped: bool, pid: int | None = None, seconds: float | None = None, now_or_never: str | None = None) -> Ticket:
        """Draw a ticket. now_or_never is a sentence that says why this one must not wait. It is then refused instead."""
        born = proc.identity(pid) if pid else None
        if pid and born is None:
            raise Problem(f"There is no running process {pid}.")
        if seconds is not None and seconds <= 0:
            raise Problem("The time to hold a ticket must be more than 0.")
        refused = None
        with self._change():
            self._clean()
            self._declare(needs)
            now = self.clock()
            if not wrapped and who != UNNAMED:
                other = self.db.execute("SELECT id, state FROM tickets WHERE who=? AND wrapped=0 ORDER BY state='waiting' DESC", (who,)).fetchone()
                if other and other["state"] == "waiting":
                    raise Problem(
                        f"{who} is already waiting with ticket {other['id']}. Wait for it, or give it back and ask for everything in one request. "
                        "If that is another agent, use a different name."
                    )
                if other:
                    now_or_never = (
                        f"{who} already holds ticket {other['id']}. Waiting for more while holding something can block everybody, so ask for everything at once."
                    )
            row = [{"pool": n.pool.as_dict(), "n": n.n} for n in needs]
            sql = "INSERT INTO tickets(state, wrapped, pid, born, who, needs, made, seen, seconds) VALUES('waiting',?,?,?,?,?,?,?,?)"
            number = self.db.execute(sql, (int(wrapped), pid, born, who, json.dumps(row), now, now, seconds)).lastrowid
            why = self._settle().get(number, [])
            if now_or_never and self._row(number)["state"] == "waiting":
                self._remove(number)
                refused = f"{now_or_never} Not free now: {'; '.join(why)}."
            else:
                ticket = self._claim(number, why)
        if refused:
            raise Problem(refused)
        return ticket

    def look(self, number: int) -> Ticket:
        """Ask whether it is this ticket's turn, and pick it up if so."""
        with self._change():
            self._row(number)
            # Not at every look: a look that changes nothing writes nothing to the disk, however many are waiting.
            now = self.clock()
            self.db.execute("UPDATE tickets SET seen=? WHERE id=? AND wrapped=0 AND abs(?-seen)>10", (now, number, now))
            return self._claim(number, self._settle().get(number, []))

    def wait(self, number: int, timeout: float | None = None, on_wait=None) -> Ticket:
        """Wait for a ticket's turn. After the timeout it is returned still waiting, and keeps its place."""
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            ticket = self.look(number)
            left = None if end is None else end - time.monotonic()
            if ticket.mine or (left is not None and left <= 0):
                return ticket
            if on_wait:
                on_wait(ticket)
            # Whoever gives something back also passes it on, so most of the time it is enough to read our own line.
            for _ in range(5):
                time.sleep(0.1 if left is None else min(0.1, max(left, 0.001)))
                row = self.db.execute("SELECT state FROM tickets WHERE id=?", (number,)).fetchone()
                if row is None or row["state"] != "waiting" or (end is not None and time.monotonic() >= end):
                    break

    def by_hand(self, number: int) -> None:
        """Refuse to treat the ticket of a running command as one that somebody can pick up."""
        if self._row(number)["wrapped"]:
            raise Problem(f"Ticket {number} belongs to a running command.")

    def attach(self, number: int, pid: int | None) -> None:
        """Say which process a ticket belongs to from now on. None: only its time limit counts."""
        born = proc.identity(pid) if pid else None
        if pid and born is None:
            raise Problem(f"There is no running process {pid}.")
        with self._change():
            self.by_hand(number)
            self.db.execute("UPDATE tickets SET pid=?, born=?, seen=? WHERE id=?", (pid, born, self.clock(), number))

    def started(self, number: int, child: int) -> None:
        with self._change():
            self.db.execute("UPDATE tickets SET child=?, child_born=? WHERE id=?", (child, proc.identity(child), number))

    def give(self, number: int, who: str | None = None, force: bool = False, own: bool = False) -> None:
        """Give a ticket back, or leave the queue. own: the wrapper of the command itself is calling."""
        with self._change():
            self._clean()
            row = self._row(number)
            if not (force or own):
                if row["wrapped"]:
                    raise Problem(f"Ticket {number} belongs to a running command ({row['who']}) and is given back when that ends. Use --force to take it away.")
                if who and row["who"] not in (who, UNNAMED):
                    raise Problem(f"Ticket {number} belongs to {row['who']}, not to {who}. Use --force if that one is surely done.")
            self._remove(number)
            self._settle()

    def keep(self, number: int, seconds: float) -> Ticket:
        """Give a held ticket a new time limit, counted from now."""
        if seconds <= 0:
            raise Problem("The time to hold a ticket must be more than 0.")
        with self._change():
            self._clean()
            row = self._row(number)
            if row["state"] != "held" or row["wrapped"]:
                raise Problem(f"Ticket {number} is {'part of a running command and has no time limit' if row['wrapped'] else 'still waiting'}.")
            self.db.execute("UPDATE tickets SET seconds=?, until=? WHERE id=?", (seconds, self.clock() + seconds, number))
            return self._ticket(self._row(number), [])

    def inside(self, number: int, needs: list[Need]) -> dict[str, str] | None:
        """For a command started under ticket `number`: the variables for these needs if the ticket already covers them all.
        Raises LookupError if that ticket is no longer held."""
        with self._change():
            self._clean()
            rows = self.db.execute("SELECT h.* FROM held h JOIN tickets t ON t.id=h.ticket WHERE t.id=? AND t.state='held'", (number,)).fetchall()
            if not self.db.execute("SELECT 1 FROM tickets WHERE id=? AND state='held'", (number,)).fetchone():
                raise LookupError
        ports = {int(r["unit"]) for r in rows if r["space"] == "port"}
        chosen = assign_ports(needs, ports.__contains__)
        if chosen is None:
            return None
        got: dict[int, list[str]] = {i: [str(p) for p in ps] for i, ps in chosen.items()}
        for i, need in enumerate(needs):
            if need.pool.kind == "units":
                got[i] = [r["unit"] for r in rows if r["space"] == need.pool.space][: need.n]
                if len(got[i]) < need.n:
                    return None
            elif need.pool.kind == "size":
                if sum(r["n"] for r in rows if r["space"] == need.pool.space) < need.n:
                    return None
            elif need.pool.kind == "rate":
                return None  # every use of a rate counts, also a second one
        return variables(needs, got)

    def status(self) -> dict:
        with self._change():
            self._clean()
            why = self._settle()
            now = self.clock()
            tickets = []
            for r in self.db.execute("SELECT * FROM tickets ORDER BY id").fetchall():
                t = self._ticket(r, why.get(r["id"], []))
                waiting = r["state"] == "waiting"
                tickets.append(
                    {
                        "ticket": t.id,
                        "state": "waiting" if waiting else "held",
                        "who": t.who,
                        "needs": [str(n) for n in t.needs],
                        "got": {k: v for k, v in t.env.items() if k != "BEONHOPYO_TICKET"},
                        "seconds": round(max(0.0, now - (r["made"] if waiting else r["since"]))),
                        "seconds_left": None if r["until"] is None else round(max(0.0, r["until"] - now)),
                        "waiting_for": t.why,
                    }
                )
            pools = []
            for p in self.known_pools().values():
                if p.kind == "rate":
                    used = self._used(p, now)
                elif p.kind == "size":
                    used = self.db.execute("SELECT COALESCE(SUM(n), 0) FROM held WHERE space=?", (p.space,)).fetchone()[0]
                else:
                    mine = {str(u) for u in _units(p)}
                    used = sum(r["unit"] in mine for r in self.db.execute("SELECT unit FROM held WHERE space=?", (p.space,)))
                pools.append({"pool": p.name, "kind": p.kind, "used": p.show(used), "total": p.show(p.capacity()), "per_seconds": p.per or None})
        return {"tickets": tickets, "pools": pools}

    # inside one transaction

    def _row(self, number: int) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM tickets WHERE id=?", (number,)).fetchone()
        if row is None:
            raise Problem(f"There is no ticket {number} any more. It was given back, its time was up, or nobody asked about it for {PATIENCE // 60} minutes.")
        return row

    def _remove(self, number: int) -> None:
        self.db.execute("DELETE FROM held WHERE ticket=?", (number,))
        self.db.execute("DELETE FROM tickets WHERE id=?", (number,))

    def _declare(self, needs: list[Need]) -> None:
        """One name means one pool on the whole machine. It can only change its contents while nobody uses it."""
        known = self.known_pools()
        for pool in (n.pool for n in needs if n.pool.name != "port"):
            old = known.get(pool.name)
            if old == pool:
                continue
            if old:
                for r in self.db.execute("SELECT id, needs FROM tickets").fetchall():
                    if any(n["pool"]["name"] == pool.name for n in json.loads(r["needs"])):
                        raise Problem(
                            f'Pool "{pool.name}" is declared as {describe(pool)} here, but ticket {r["id"]} uses it as {describe(old)}. '
                            "A name means the same pool on the whole machine. Make the declarations equal or use another name."
                        )
            self.db.execute("INSERT OR REPLACE INTO pools VALUES(?,?)", (pool.name, json.dumps(pool.as_dict())))

    def _clean(self) -> None:
        now = self.clock()
        for r in self.db.execute("SELECT * FROM tickets").fetchall():
            gone = r["until"] is not None and r["until"] <= now
            if r["pid"] and not gone:
                gone = not (proc.alive(r["pid"], r["born"]) or proc.alive(r["child"], r["child_born"]))
            if not r["wrapped"] and r["state"] != "held" and now - r["seen"] > PATIENCE:
                gone = True
            if gone:
                self._remove(r["id"])
        self.db.execute("DELETE FROM uses WHERE at<=? OR at>?", (now - 86400, now + 60))

    def _settle(self) -> dict[int, list[str]]:
        """Hand out everything that can be handed out. Returns, for each ticket still waiting, what it waits for."""
        self._clean()
        now = self.clock()
        view = View()
        for r in self.db.execute("SELECT * FROM held").fetchall():
            if r["unit"] is not None:
                view.units[r["space"], r["unit"]] = f"held by #{r['ticket']}"
            else:
                view.sums[r["space"]] = view.sums.get(r["space"], 0) + r["n"]
        why = {}
        uses = []
        for r in self.db.execute("SELECT * FROM tickets WHERE state='waiting' ORDER BY id").fetchall():
            needs = load_needs(r["needs"])
            got, missing = self._fit(needs, view, now, r["id"])
            if missing:
                why[r["id"]] = missing
                continue
            for i, need in enumerate(needs):
                p = need.pool
                if p.kind == "rate":
                    uses.append((p.space, now, need.n))  # written at the end, because the view already counts it
                elif p.kind == "size":
                    self.db.execute("INSERT INTO held VALUES(?,?,?,NULL,?)", (r["id"], i, p.space, need.n))
                for unit in got.get(i, []):
                    self.db.execute("INSERT INTO held VALUES(?,?,?,?,1)", (r["id"], i, p.space, unit))
                    view.units[p.space, unit] = f"held by #{r['id']}"
            self.db.execute("UPDATE tickets SET state='granted', since=?, seen=? WHERE id=?", (now, now, r["id"]))
        self.db.executemany("INSERT INTO uses VALUES(?,?,?)", uses)
        return why

    def _fit(self, needs: list[Need], view: View, now: float, number: int) -> tuple[dict[int, list[str]], list[str]]:
        """What this request would get, and what is missing. The view is changed so that later tickets keep off both:
        off exactly the units it would get, and off everything that could fill a need that is still short."""
        got: dict[int, list[str]] = {}
        missing: list[str] = []
        ahead = f"wanted by #{number}, which is ahead"
        outside: set[int] = set()

        def port_free(port: int) -> bool:
            if ("port", str(port)) in view.units:
                return False
            if self.port_test(port):
                return True
            outside.add(port)
            return False

        chosen = assign_ports(needs, port_free)
        if chosen is not None:
            got.update({i: [str(p) for p in ports] for i, ports in chosen.items()})
        else:
            for need in (n for n in needs if n.pool.kind == "ports"):
                units = _units(need.pool)
                reasons = sorted({view.units["port", str(u)] for u in units if ("port", str(u)) in view.units})
                reasons += ["in use by a program outside beonhopyo"] if outside & set(units) else []
                if reasons:
                    missing.append(f"port {ports_text(need.pool.units)} is {' and '.join(reasons)}")
                for u in units:
                    view.units.setdefault(("port", str(u)), ahead)
        for i, need in enumerate(needs):
            p = need.pool
            if p.kind == "units":
                free = [u for u in p.units if (p.space, u) not in view.units]
                if len(free) >= need.n:
                    got[i] = free[: need.n]
                else:
                    reasons = sorted({view.units[p.space, u] for u in p.units if (p.space, u) in view.units})
                    missing.append(f"{need} is {' and '.join(reasons)}" + (f" ({len(free)} of {len(p.units)} free)" if len(p.units) > 1 else ""))
                    for u in free:
                        view.units[p.space, u] = ahead
            elif p.kind in ("size", "rate"):
                used = view.sums.get(p.space, 0) + (self._used(p, now) if p.kind == "rate" else 0)
                if p.space in view.closed:
                    missing.append(f"{need} is {view.closed[p.space]}")
                elif used + need.n <= p.cap:
                    view.sums[p.space] = view.sums.get(p.space, 0) + need.n
                else:
                    if p.kind == "size":
                        missing.append(f"{need} does not fit: {size_text(p.cap - used)} of {size_text(p.cap)} free")
                    else:
                        missing.append(f"{need} is over the limit: {used} of {p.cap} used in the last {p.per}s")
                    view.closed[p.space] = ahead
        # Keep what it would get for this ticket, whether it is granted now or later.
        for i, units in got.items():
            for u in units:
                view.units[needs[i].pool.space, u] = ahead
        return got, missing

    def _used(self, p: Pool, now: float) -> int:
        return self.db.execute("SELECT COALESCE(SUM(n), 0) FROM uses WHERE space=? AND at>?", (p.space, now - p.per)).fetchone()[0]

    def _claim(self, number: int, why: list[str]) -> Ticket:
        row = self._row(number)
        if row["state"] == "granted":
            until = None if row["seconds"] is None else self.clock() + row["seconds"]
            self.db.execute("UPDATE tickets SET state='held', until=? WHERE id=?", (until, number))
            row = self._row(number)
        return self._ticket(row, why)

    def _ticket(self, row: sqlite3.Row, why: list[str]) -> Ticket:
        needs = load_needs(row["needs"])
        env = {}
        if row["state"] != "waiting":
            got: dict[int, list[str]] = {}
            for h in self.db.execute("SELECT need, unit FROM held WHERE ticket=? AND unit IS NOT NULL ORDER BY rowid", (row["id"],)):
                got.setdefault(h["need"], []).append(h["unit"])
            env = {"BEONHOPYO_TICKET": str(row["id"]), **variables(needs, got)}
        return Ticket(row["id"], row["state"], row["who"], needs, env, row["until"], why)


def load_needs(text: str) -> list[Need]:
    return [Need(Pool.from_dict(d["pool"]), d["n"]) for d in json.loads(text)]


def _units(pool: Pool) -> list:
    return [p for lo, hi in pool.units for p in range(lo, hi + 1)] if pool.kind == "ports" else list(pool.units)


def variables(needs: list[Need], got: dict[int, list[str]]) -> dict[str, str]:
    """BEONHOPYO_PORT=3000. With several units also BEONHOPYO_PORT_1, _2 and so on, in the order of the needs."""
    lists: dict[str, list[str]] = {}
    for i, need in enumerate(needs):
        units = got.get(i) or [size_text(need.n) if need.pool.kind == "size" else str(need.n)]
        lists.setdefault(need.pool.env, []).extend(units)
    out = {}
    for name, units in lists.items():
        out[name] = ",".join(units)
        if len(units) > 1:
            out.update({f"{name}_{k}": u for k, u in enumerate(units, 1)})
    return out


def describe(p: Pool) -> str:
    if p.kind == "units":
        return f"{len(p.units)} named {', '.join(p.units)}" if p.units != tuple(str(i + 1) for i in range(len(p.units))) else f"count {len(p.units)}"
    if p.kind == "ports":
        return f"ports {ports_text(p.units)}"
    return size_text(p.cap) if p.kind == "size" else f"{p.cap} per {p.per}s"
