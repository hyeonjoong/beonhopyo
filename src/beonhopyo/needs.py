"""What can be shared (pools) and what one request asks for (needs), read from TOML and from the command line."""

from __future__ import annotations

import difflib
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

FILE = "beonhopyo.toml"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]*")
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(MB|GB|TB)", re.I)
RATE = re.compile(r"(\d+)\s*/\s*(s|sec|second|m|min|minute|h|hour|d|day)", re.I)
PER = {"s": 1, "m": 60, "h": 3600, "d": 86400}
MOST_UNITS = 10_000


class Problem(Exception):
    """Something the person or agent can fix. The text says how."""


@dataclass(frozen=True)
class Pool:
    """kind "units": things with names, each held by one ticket at a time. "ports": the same for port numbers.
    "size": an amount in MB that is split. "rate": n uses in any window of `per` seconds."""

    name: str
    kind: str
    units: tuple = ()  # names, or [low, high] port ranges
    cap: int = 0
    per: int = 0

    @property
    def space(self) -> str:
        """Ports are the same ports whatever a pool is called, so all port pools draw from one space."""
        return "port" if self.kind == "ports" else self.name

    @property
    def env(self) -> str:
        return "BEONHOPYO_" + re.sub(r"[^A-Z0-9]", "_", self.name.upper())

    def capacity(self) -> int:
        if self.kind == "units":
            return len(self.units)
        if self.kind == "ports":
            return len({p for lo, hi in self.units for p in range(lo, hi + 1)})
        return self.cap

    def show(self, n: int) -> str:
        return size_text(n) if self.kind == "size" else str(n)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["units"] = [list(u) if isinstance(u, tuple) else u for u in self.units]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Pool:
        return cls(**{**d, "units": tuple(tuple(u) if isinstance(u, list) else u for u in d["units"])})


@dataclass(frozen=True)
class Need:
    pool: Pool
    n: int

    def __str__(self) -> str:
        p = self.pool
        if p.name == "port":
            return "port " + ports_text(p.units) + (f" x{self.n}" if self.n > 1 else "")
        return p.name if self.n == 1 and p.kind != "size" else f"{p.name}={p.show(self.n)}"


def ports_text(ranges) -> str:
    return ",".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in ranges)


def size_text(mb: int) -> str:
    return f"{mb / 1024:g}GB" if mb >= 1024 else f"{mb}MB"


def parse_size(text: str) -> int | None:
    m = SIZE.fullmatch(text.strip())
    if not m:
        return None
    mb = float(m[1]) * {"MB": 1, "GB": 1024, "TB": 1024 * 1024}[m[2].upper()]
    if mb < 1:
        raise Problem(f"{text} is too small. The smallest size is 1MB.")
    return round(mb)


def parse_ports(text: str) -> tuple:
    out = []
    for part in str(text).split(","):
        m = re.fullmatch(r"\s*(\d{1,5})(?:\s*-\s*(\d{1,5}))?\s*", part)
        lo, hi = (int(m[1]), int(m[2] or m[1])) if m else (0, 0)
        if not 1 <= lo <= hi <= 65535:
            raise Problem(f'"{text}" is not a port or a range of ports. Write 3000 or 3000-3010.')
        out.append((lo, hi))
    return tuple(sorted(out))


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise Problem(f'"{name}" cannot be a name here. Use letters, digits, and . _ - / only, such as testdb or myapp/testdb.')
    if name.lower() in ("port", "ticket", "home", "outer"):
        raise Problem(f'"{name}" is a reserved name. Choose another one for the pool.')
    return name


def _count(name: str, n) -> Pool:
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MOST_UNITS:
        raise Problem(f'Pool "{name}": count must be a whole number from 1 to {MOST_UNITS}.')
    return Pool(name, "units", tuple(str(i) for i in range(1, n + 1)))


def _names(name: str, names) -> Pool:
    ok = isinstance(names, list) and names and all(isinstance(x, str) and x.strip() and not re.search(r"[,\x00-\x1f]", x) for x in names)
    if not ok:
        raise Problem(f'Pool "{name}": names must be a list of texts without commas, such as ["iPhone 17", "iPad"].')
    if len(set(names)) != len(names):
        raise Problem(f'Pool "{name}": the same name is listed twice.')
    return Pool(name, "units", tuple(names))


def _rate(name: str, n, per: int) -> Pool:
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise Problem(f'Pool "{name}": a rate must be a whole number of 1 or more.')
    return Pool(name, "rate", cap=n, per=per)


def pool_from_text(text: str) -> Pool:
    """--pool gpu=2, simulator=iPhone 17,iPad, memory=12GB, api=60/min, web=port:3000-3010"""
    name, eq, value = text.partition("=")
    name, value = check_name(name.strip()), value.strip()
    if not eq or not value:
        raise Problem(f'"{text}" does not say what is in the pool. Write gpu=2, memory=12GB, api=60/min or simulator=NAME,NAME.')
    if value.isdecimal():
        return _count(name, int(value))
    if value.startswith("port:"):
        return Pool(name, "ports", parse_ports(value[5:]))
    if (mb := parse_size(value)) is not None:
        return Pool(name, "size", cap=mb)
    if m := RATE.fullmatch(value):
        return _rate(name, int(m[1]), PER[m[2][0].lower()])
    if re.match(r"[+-]?\.?\d", value) and ("," not in value or re.match(r"\d{1,3}(,\d{3})+(?!\d|\s*,)", value)):
        # Taken as a name, 12G or 60/minutes would quietly become one thing that only one ticket can hold.
        raise Problem(
            f'"{value}" is not an amount this tool knows. Write 2, 12GB, 60/min or port:3000-3010, without commas in a number. '
            f"If it is a name, declare it as names in {FILE}."
        )
    return _names(name, [x.strip() for x in value.split(",")])


def pool_from_table(name: str, table) -> Pool:
    check_name(name)
    makers = {
        "count": lambda v: _count(name, v),
        "names": lambda v: _names(name, v),
        "ports": lambda v: Pool(name, "ports", parse_ports(v)),
        "total": lambda v: Pool(name, "size", cap=_need_size(name, v)),
        "per_second": lambda v: _rate(name, v, 1),
        "per_minute": lambda v: _rate(name, v, 60),
        "per_hour": lambda v: _rate(name, v, 3600),
        "per_day": lambda v: _rate(name, v, 86400),
    }
    if not isinstance(table, dict) or len(table) != 1 or next(iter(table)) not in makers:
        raise Problem(f'Pool "{name}" needs exactly one of: {", ".join(makers)}.')
    key, value = next(iter(table.items()))
    return makers[key](value)


def _need_size(name: str, v) -> int:
    mb = parse_size(v) if isinstance(v, str) else None
    if mb is None:
        raise Problem(f'Pool "{name}": total must be a size such as "12GB" or "800MB". For things you count, use count.')
    return mb


def section(name: str) -> str:
    """The heading of a pool in the TOML file. Only plain names may stand there without quotes."""
    return f"[pool.{name}]" if re.fullmatch(r"[A-Za-z0-9_-]+", name) else f'[pool."{name}"]'


def read_file(path: Path) -> dict[str, Pool]:
    try:
        text = path.read_text(encoding="utf-8-sig")
        if m := re.search(r"^[ \t]*\[pool\.([A-Za-z0-9_-]+[/.][A-Za-z0-9_./-]*)\]", text, re.M):
            raise Problem(f"{path}: a name with a slash or a dot needs quotes there. Write {section(m[1])}.")
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise Problem(f"Cannot read {path}: {e}") from e
    pools = data.pop("pool", {})
    if data or not isinstance(pools, dict):
        raise Problem(f"{path}: only [pool.NAME] sections are known here" + (f", not {', '.join(data)}." if data else "."))
    return {name: pool_from_table(name, t) for name, t in pools.items()}


def find_pools(start: Path, home: Path, config: Path | None = None) -> dict[str, Pool]:
    """Pools of the whole machine (in the state folder) and of the project (nearest file from here upwards)."""
    files = [home / FILE]
    if config:
        if not config.is_file():
            raise Problem(f"There is no file {config}.")
        files.append(config)
    else:
        files += [f for d in (start, *start.parents) if (f := d / FILE).is_file()][:1]
    pools: dict[str, Pool] = {}
    for f in files:
        if f.is_file():
            for name, pool in read_file(f).items():
                if pools.get(name, pool) != pool:
                    raise Problem(f'Pool "{name}" is declared differently in {files[0]} and {f}. Keep one of them.')
                pools[name] = pool
    return pools


def parse_need(text: str, pools: dict[str, Pool]) -> Need:
    """testdb, simulator=2, memory=4GB, api=5, port:3000, port:3000-3010, port:3000-3010=2"""
    name, eq, amount = (x.strip() for x in text.partition("="))
    if eq and not amount:
        raise Problem(f'"{text}" has nothing after the "=".')
    if name.startswith("port:"):
        pool = Pool("port", "ports", parse_ports(name[5:]))
    elif name == "port":
        raise Problem("Say which port: port:3000 or port:3000-3010.")
    elif check_name(name) in pools:
        pool = pools[name]
    else:
        # A new name for a thing that exists once is fine, however similar: app1/testdb and app2/testdb.
        close = difflib.get_close_matches(name, [n for n, p in pools.items() if p != _count(n, 1)], 1, 0.75)
        if close:
            raise Problem(
                f'There is no pool "{name}". Did you mean "{close[0]}"? '
                f'If "{name}" is something else that exists once, declare it: --pool "{name}=1", or {section(name)} with count = 1 in {FILE}.'
            )
        if eq:
            raise Problem(f'Pool "{name}" is not declared, so how much there is is unknown. Add --pool "{name}=..." or a {section(name)} section in {FILE}.')
        pool = _count(name, 1)
    if pool.kind == "size":
        n = parse_size(amount) if eq else None
        if n is None:
            raise Problem(f'Say how much of "{name}" you need, such as {name}=4GB.')
    elif not eq:
        n = 1
    elif not amount.isdecimal() or int(amount) < 1:
        raise Problem(f'"{amount}" is not a number of "{name}". Use a whole number of 1 or more.')
    else:
        n = int(amount)
    if n > pool.capacity():
        raise Problem(f'"{text}" can never be granted: there is only {pool.show(pool.capacity())} of it in total.')
    return Need(pool, n)


def parse_needs(texts: list[str], pools: dict[str, Pool]) -> list[Need]:
    if not texts:
        raise Problem("Say what you need, such as --need testdb or --need port:3000-3010.")
    needs = [parse_need(t, pools) for t in texts]
    envs: dict[str, str] = {}
    for need in needs:
        p = need.pool
        if p.name != "port" and p.env in envs:
            raise Problem(f'"{envs[p.env]}" and "{p.name}" would both be {p.env}. ' + "Ask for each pool once, with NAME=AMOUNT for several.")
        envs[p.env] = p.name
    if assign_ports(needs, lambda port: True) is None:
        raise Problem("These port needs can never be granted together: they ask for more ports than their ranges contain.")
    return needs


def assign_ports(needs: list[Need], free) -> dict[int, list[int]] | None:
    """Choose ports for all port needs of one request, as {index of need: ports}, or None if it cannot be done.

    Ranges may overlap (3000 and 3000-3010), so taking the lowest free port for each in turn could fail for no reason.
    This finds an assignment whenever there is one, by moving earlier choices out of the way."""
    slots = [i for i, need in enumerate(needs) if need.pool.kind == "ports" for _ in range(need.n)]
    owner: dict[int, int] = {}  # port: slot
    known: dict[int, bool] = {}

    def usable(port: int) -> bool:
        if port not in known:
            known[port] = free(port)
        return known[port]

    def place(slot: int, tried: set[int]) -> bool:
        ports = [p for lo, hi in needs[slots[slot]].pool.units for p in range(lo, hi + 1)]
        for port in ports:
            if port not in owner and port not in tried and usable(port):
                owner[port] = slot
                return True
        for port in ports:
            if port in owner and port not in tried:
                tried.add(port)
                if place(owner[port], tried):
                    owner[port] = slot
                    return True
        return False

    for slot in range(len(slots)):
        if not place(slot, set()):
            return None
    out: dict[int, list[int]] = {}
    for port, slot in sorted(owner.items()):
        out.setdefault(slots[slot], []).append(port)
    return out
