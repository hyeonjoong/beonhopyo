from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .desk import UNNAMED, Desk, Ticket, home
from .needs import Need, Problem, find_pools, parse_needs, pool_from_text
from .proc import identity

NOT_YET = 75  # exit code for "still waiting", the usual code for "try again later"
NEEDS_HELP = "testdb, simulator=2, memory=4GB, api=5, port:3000 or port:3000-3010. Repeat it for several things, which are granted together"


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    command = None
    if "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1 :]
    ap = parser()
    a, extra = ap.parse_known_args(argv)
    if extra:
        hint = ' Write "--" before the command, such as: beonhopyo run --need testdb -- npm test' if a.cmd == "run" and command is None else ""
        ap.error(f"unrecognized arguments: {' '.join(extra)}.{hint}")
    a.command = command
    if command is not None and a.cmd != "run":
        print(f'Error: "--" and a command only belong to "beonhopyo run", not to "{a.cmd}".', file=sys.stderr)
        return 2
    try:
        return {"run": run, "take": take, "wait": wait, "give": give, "keep": keep, "status": status, "serve": serve}[a.cmd](a)
    except Problem as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except sqlite3.Error as e:
        print(f"Error: the state file {home() / 'tickets.db'} cannot be used: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="beonhopyo", description="Numbered tickets for things that parallel agents on one machine must share.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text, **k):
        return sub.add_parser(name, help=text, description=text, **k)

    def asking(p):
        p.add_argument("--need", action="append", default=[], metavar="WHAT", help=NEEDS_HELP)
        p.add_argument("--pool", action="append", default=[], metavar="NAME=WHAT", help="declare a pool here: gpu=2, memory=12GB, api=60/min, sim=NAME,NAME")
        p.add_argument("--config", type=Path, metavar="FILE", help="read pools from this file instead of the nearest beonhopyo.toml")

    p = cmd("run", "wait for a turn, run a command, give everything back", usage="beonhopyo run --need WHAT [--need WHAT ...] [options] -- COMMAND ...")
    asking(p)
    p.add_argument("--timeout", type=seconds, metavar="TIME", help="give up after this long, such as 90s or 10m (exit code 75, the command is not run)")
    p.add_argument("--quiet", action="store_true", help="say nothing while waiting")
    p = cmd("take", "take a ticket by hand, for work that is not one command")
    asking(p)
    p.add_argument("--as", dest="who", type=label, default=UNNAMED, metavar="NAME", help="your name, shown to others")
    p.add_argument("--for", dest="hold", type=seconds, default=900, metavar="TIME", help="how long you may hold it (default 15m)")
    p.add_argument("--pid", type=number, help="also take it back when this process ends")
    p.add_argument("--timeout", type=seconds, default=90, metavar="TIME", help="stop waiting after this long but keep the place (default 90s, exit code 75)")
    p.add_argument("--json", action="store_true")
    p = cmd("wait", "go on waiting with a ticket from take")
    p.add_argument("ticket", type=number)
    p.add_argument("--timeout", type=seconds, default=90, metavar="TIME", help="default 90s")
    p.add_argument("--pid", type=number, help="as in take. Say it again here if you said it there")
    p.add_argument("--json", action="store_true")
    p = cmd("give", "give a ticket back, or leave the queue")
    p.add_argument("ticket", type=number)
    p.add_argument("--as", dest="who", type=label, metavar="NAME", help="your name, to be safe from giving back someone else's ticket")
    p.add_argument("--force", action="store_true", help="also take it from a running command or from someone else")
    p = cmd("keep", "ask for more time with a ticket from take")
    p.add_argument("ticket", type=number)
    p.add_argument("--for", dest="hold", type=seconds, default=900, metavar="TIME", help="counted from now (default 15m)")
    p = cmd("status", "show who holds what and who waits for what")
    p.add_argument("--json", action="store_true")
    cmd("serve", "offer the desk to agents over MCP")
    return ap


def number(text: str) -> int:
    if not text.isdecimal() or int(text) >= 2**31:
        raise argparse.ArgumentTypeError(f'"{text}" is not a ticket or process number.')
    return int(text)


def seconds(text: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|m|h)?", text.strip())
    if not m:
        raise argparse.ArgumentTypeError(f'"{text}" is not a time. Write 90s, 10m or 2h.')
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2] or "s"]


def label(text: str) -> str:
    clean = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())[:60]
    if not clean:
        raise argparse.ArgumentTypeError("a name cannot be empty")
    return clean


def time_text(s: float) -> str:
    s = round(s)
    return f"{s}s" if s < 100 else f"{s // 60}m" if s < 6000 else f"{s // 3600}h{s % 3600 // 60:02}m"


def needs_of(a, desk: Desk) -> list[Need]:
    try:
        folder = Path.cwd()
    except FileNotFoundError as e:  # a worktree that was removed while an agent was in it
        raise Problem("The current folder does not exist any more. Go to another one first.") from e
    here = find_pools(folder, desk.folder, a.config)
    here.update({p.name: p for p in map(pool_from_text, a.pool)})
    return parse_needs(a.need, {**desk.known_pools(), **here})


def say(text: str) -> None:
    print(f"beonhopyo: {text}", file=sys.stderr, flush=True)


def under(desk: Desk, needs: list[Need]) -> tuple[str | None, dict[str, str] | None, list[str], str | None]:
    """The tickets this process already runs under: our own and, for a run inside a run inside a run, those around it.
    Returns the number and variables of one that covers these needs, or else the numbers of all and why we must not wait."""
    around = [t for t in (os.environ.get("BEONHOPYO_TICKET", "") + "," + os.environ.get("BEONHOPYO_OUTER", "")).split(",") if t.isdecimal()]
    held = []
    for outer in around:
        try:
            covered = desk.inside(int(outer), needs)
        except LookupError:
            continue  # left over from a ticket that has ended
        if covered is not None:
            return outer, covered, [], None
        held.append(outer)
    if not held:
        return None, None, [], None
    why = f"This already runs under ticket {held[0]}. Waiting for more while holding something can block everybody, so ask for everything in the outer request."
    return None, None, held, why


def ask_by_hand(desk: Desk, needs: list[Need], who: str, hold: float) -> Ticket:
    """For take and its MCP twin. Under a ticket that covers the needs already, a second one would wait for the first forever."""
    outer, covered, _, nested = under(desk, needs)
    if covered is not None:
        values = ", ".join(f"{k}={v}" for k, v in covered.items())
        raise Problem(f"This already runs under ticket {outer}, which holds all of this until its command ends. Just use it: {values}")
    return desk.ask(needs, who, wrapped=False, pid=os.getpid(), seconds=hold, now_or_never=nested)


# run


def run(a) -> int:
    if not a.command:
        raise Problem('Write the command after "--", such as: beonhopyo run --need testdb -- npm test')
    program = shutil.which(a.command[0])
    if program is None:
        say(f'there is no program "{a.command[0]}"')
        return 127
    with Desk() as desk:
        needs = needs_of(a, desk)
        _, covered, held, nested = under(desk, needs)
        if covered is not None:
            return Child(program, a.command, covered).finish()

        def stop(signum, _frame):
            raise SystemExit(128 + signum)

        for s in stop_signals():
            on(s, stop)
        ticket = desk.ask(needs, short(a.command), wrapped=True, pid=os.getpid(), now_or_never=nested)
        try:
            if not ticket.mine:
                ticket = desk.wait(ticket.id, a.timeout, None if a.quiet else Teller())
            if not ticket.mine:
                say(f"not our turn after {time_text(a.timeout)}, so the command was not run. {'; '.join(ticket.why)}")
                return NOT_YET
            child = Child(program, a.command, {**ticket.env, "BEONHOPYO_OUTER": ",".join(held)})
            try:
                desk.started(ticket.id, child.process.pid)
            except sqlite3.Error as e:  # the command runs and we hold its ticket, so carry on
                say(f"could not note the process number of the command: {e}")
            return child.finish()
        finally:
            try:
                desk.give(ticket.id, own=True)
            except Problem:
                pass  # someone took it away with --force
            except sqlite3.Error as e:  # not a reason to hide how the command ended
                say(f"could not give ticket {ticket.id} back: {e}. It is taken back at the next request, because this process ends now.")


def stop_signals() -> list[int]:
    return [getattr(signal, n) for n in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)]


def on(signum: int, handler) -> None:
    """Handle a signal, unless we were started to ignore it, as nohup and "&" do. Then the command ignores it too."""
    if signal.getsignal(signum) != signal.SIG_IGN:
        signal.signal(signum, handler)


def short(command: list[str]) -> str:
    """Program and subcommand only. Later arguments may hold a password, and everybody can see the status."""
    words = [Path(command[0]).name]
    if len(command) > 1 and re.fullmatch(r"[A-Za-z][\w:.-]{0,30}", command[1]):
        words.append(command[1])
    return label(" ".join(words))


class Child:
    """The command. Signals sent to the wrapper are passed on, so that stopping one stops the other."""

    def __init__(self, program: str, command: list[str], env: dict[str, str]):
        self.process: subprocess.Popen | None = None
        self.early: int | None = None
        for s in stop_signals():
            on(s, self.forward)
        # Ctrl-C in a terminal reaches the command by itself. Elsewhere it has to be passed on.
        on(signal.SIGINT, (lambda *_: None) if sys.stdin and sys.stdin.isatty() else self.forward)
        try:
            self.process = subprocess.Popen(launch(program, command[1:]), env={**os.environ, **env})
        except OSError as e:
            raise Problem(f"Cannot start {command[0]}: {e}") from e
        if self.early is not None:
            self.forward(self.early, None)

    def forward(self, signum, _frame) -> None:
        if self.process is None:
            self.early = signum
        elif sys.platform == "win32":
            self.process.terminate()
        else:
            self.process.send_signal(signum)

    def finish(self) -> int:
        return exit_code(self.process.wait())


def exit_code(code: int) -> int:
    if code < 0:
        return 128 - code  # ended by a signal, as shells say it
    # Windows reports a crash as a large number such as 0xC0000005, which sys.exit only takes as the same bits with a sign.
    return code - 2**32 if code >= 2**31 else code


def launch(program: str, rest: list[str], windows: bool = sys.platform == "win32") -> list[str] | str:
    """What to give to Popen. On Windows, npm and many others are batch files. Those are read by cmd.exe, which would take
    an unquoted & or | in an argument as the start of another command."""
    if not windows or not program.lower().endswith((".cmd", ".bat")):
        return [program, *rest]
    words = []
    for word in [program, *rest]:
        quoted = subprocess.list2cmdline([word])
        special = re.search(r"[&|<>^()]", word)
        if "\n" in word or (special and '"' in word):
            raise Problem(f"{word!r} cannot be passed safely to {Path(program).name}, which is a batch file. Put the command into a script of its own.")
        if special:
            if not quoted.startswith('"'):
                quoted = '"' + word + "\\" * (len(word) - len(word.rstrip("\\"))) + '"'
        words.append(quoted)
    return " ".join(words)


class Teller:
    """Says why we wait: at once, when the reason changes, and otherwise once a minute."""

    def __init__(self) -> None:
        self.start = self.last = time.monotonic()
        self.text = ""

    def __call__(self, t: Ticket) -> None:
        text, now = "; ".join(t.why), time.monotonic()
        if text and ((text != self.text and (not self.text or now - self.last > 5)) or now - self.last > 60):
            say(f"ticket {t.id} waits ({time_text(now - self.start)}): {text}")
            self.text, self.last = text, now


# take, wait, give, keep


def take(a) -> int:
    check_pid(a.pid)
    with Desk() as desk:
        needs = needs_of(a, desk)
        ticket = ask_by_hand(desk, needs, a.who, a.hold)
        return hold(desk, ticket.id, a)


def wait(a) -> int:
    check_pid(a.pid)
    with Desk() as desk:
        desk.by_hand(a.ticket)
        ticket = desk.look(a.ticket)
        if ticket.mine:
            if a.pid is not None:
                desk.attach(a.ticket, a.pid)
            return tell(ticket, a.json)
        desk.attach(a.ticket, os.getpid())
        return hold(desk, a.ticket, a)


def check_pid(pid: int | None) -> None:
    if pid is not None and identity(pid) is None:
        raise Problem(f"There is no running process {pid}.")


def hold(desk: Desk, number: int, a) -> int:
    """Wait as long as allowed. While this process waits the ticket is its own, afterwards that of --pid or of nobody."""
    ticket = desk.wait(number, a.timeout)
    desk.attach(number, a.pid)
    return tell(ticket, a.json)


def tell(t: Ticket, as_json: bool) -> int:
    if as_json:
        print(json.dumps(as_dict(t)))
    elif t.mine:
        left = "" if t.until is None else f" for {time_text(t.until - time.time())}"
        print(f"Ticket {t.id} is yours{left}.")
        for k, v in t.env.items():
            print(f"{k}={v}")
        print(f"Give it back when done: beonhopyo give {t.id}")
    else:
        print(f"Ticket {t.id} is still waiting: {'; '.join(t.why)}.")
        print(f"It keeps its place for 5 minutes. Go on with: beonhopyo wait {t.id}")
    return 0 if t.mine else NOT_YET


def as_dict(t: Ticket) -> dict:
    if t.mine:
        left = None if t.until is None else round(t.until - time.time())
        return {"ticket": t.id, "state": "yours", "seconds_left": left, "variables": t.env}
    return {"ticket": t.id, "state": "waiting", "waiting_for": t.why}


def give(a) -> int:
    with Desk() as desk:
        desk.give(a.ticket, a.who, a.force)
    print(f"Ticket {a.ticket} is given back.")
    return 0


def keep(a) -> int:
    with Desk() as desk:
        desk.keep(a.ticket, a.hold)
    print(f"Ticket {a.ticket} is yours for another {time_text(a.hold)}.")
    return 0


# status


def status(a) -> int:
    with Desk() as desk:
        s = desk.status()
    print(json.dumps(s, indent=2) if a.json else status_text(s))
    return 0


def status_text(s: dict) -> str:
    out = []
    for state, title in (("held", "Held"), ("waiting", "Waiting, in this order")):
        rows = [t for t in s["tickets"] if t["state"] == state]
        out.append(title if rows else f"{title.split(',')[0]}: nothing")
        for t in rows:
            line = f"  #{t['ticket']} {t['who']}: {', '.join(t['needs'])}, for {time_text(t['seconds'])}"
            if t["seconds_left"] is not None:
                line += f", {time_text(t['seconds_left'])} left"
            out.append(line)
            if state == "held":
                out += [f"      {k}={v}" for k, v in t["got"].items() if not re.search(r"_\d+$", k) or k.rpartition("_")[0] not in t["got"]]
            else:
                out += [f"      {w}" for w in t["waiting_for"]]
    if s["pools"]:
        out.append("Pools")
        out += [f"  {p['pool']}: {p['used']} of {p['total']} used" + (f" in the last {p['per_seconds']}s" if p["per_seconds"] else "") for p in s["pools"]]
    return "\n".join(out)


def serve(_a) -> int:
    from .mcp_server import build

    build().run()
    return 0
