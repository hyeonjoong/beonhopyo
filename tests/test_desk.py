"""The rules of the desk, with a clock and ports that the test controls. Every expected value is worked out by hand."""

import io
import os
import random
import subprocess
import sys

import pytest

from beonhopyo import desk as desk_module
from beonhopyo import proc
from beonhopyo.cli import status_text
from beonhopyo.desk import Desk
from beonhopyo.needs import Need, Pool, Problem, assign_ports, find_pools, parse_needs, parse_ports, pool_from_text

POOLS = {p.name: p for p in map(pool_from_text, ["sim=A,B,C", "memory=12GB", "api=60/min", "gpu=2", "web=port:3000-3002"])}


class World:
    def __init__(self, folder):
        self.now, self.busy = 1000.0, set()
        self.desk = Desk(folder, port_test=lambda p: p not in self.busy, clock=lambda: self.now)

    def ask(self, *needs, who="unnamed", seconds=900, **k):
        return self.desk.ask(parse_needs(list(needs), {**self.desk.known_pools(), **POOLS}), who, wrapped=False, seconds=seconds, **k)

    def mine(self, *tickets):
        return [self.desk.look(t.id).mine for t in tickets]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.desk.close()


def got(ticket, name):
    return ticket.env.get("BEONHOPYO_" + name)


def test_one_at_a_time_in_order(world):
    a, b, c = (world.ask("testdb") for _ in range(3))
    assert (a.id, b.id, c.id) == (1, 2, 3)
    assert world.mine(a, b, c) == [True, False, False]
    assert world.desk.look(3).why == ["testdb is held by #1"]
    world.desk.give(a.id)
    assert world.mine(b, c) == [True, False]
    world.desk.give(b.id)
    assert world.mine(c) == [True]


def test_all_needs_together_or_none(world):
    a = world.ask("testdb")
    b = world.ask("testdb", "gpu=2")
    assert b.why == ["testdb is held by #1"] and b.env == {}
    c = world.ask("gpu")
    assert not c.mine and c.why == ["gpu is wanted by #2, which is ahead (0 of 2 free)"]
    world.desk.give(a.id)
    b = world.desk.look(b.id)
    assert (got(b, "TESTDB"), got(b, "GPU"), got(b, "GPU_1"), got(b, "GPU_2"), got(b, "TICKET")) == ("1", "1,2", "1", "2", "2")


def test_large_request_is_not_starved_and_unrelated_ones_pass(world):
    a = world.ask("memory=4GB")
    big = world.ask("memory=10GB")
    small = world.ask("memory=1GB")
    other = world.ask("sim")
    assert big.why == ["memory=10GB does not fit: 8GB of 12GB free"]
    assert small.why == ["memory=1GB is wanted by #2, which is ahead"]
    assert world.mine(a, big, small, other) == [True, False, False, True]
    world.desk.give(a.id)
    assert world.mine(big, small) == [True, True]  # 10 + 1 = 11 of 12
    assert not world.ask("memory=2GB").mine


def test_a_waiting_ticket_keeps_only_what_it_needs(world):
    world.ask("testdb")
    waiting = world.ask("testdb", "sim", "memory=8GB", "api=50")
    ok = world.ask("sim=2", "memory=4GB", "api=10")
    assert ok.mine and got(ok, "SIM") == "B,C" and got(ok, "MEMORY") == "4GB"
    late = world.ask("sim")
    assert not late.mine
    world.desk.give(1)
    waiting = world.desk.look(waiting.id)
    assert waiting.mine and got(waiting, "SIM") == "A"


def test_rate_counts_every_use_in_the_window(world):
    a = world.ask("api=50")
    world.desk.give(a.id)  # giving back does not undo a call that was made
    world.now += 30
    b = world.ask("api=10")
    c = world.ask("api")
    assert b.mine and c.why == ["api is over the limit: 60 of 60 used in the last 60s"]
    world.now = 1059.9
    assert world.mine(c) == [False]
    world.now = 1060.0
    assert world.mine(c) == [True]
    assert "  api: 11 of 60 used in the last 60s" in status_text(world.desk.status())


def test_two_rate_tickets_granted_in_one_go_are_counted_once_each(world):
    lock = world.ask("testdb")
    b, c, d = world.ask("testdb", "api=25"), world.ask("api=25"), world.ask("api=11")
    assert world.mine(b, c, d) == [False, True, False]  # 25 kept for b, 25 used, 11 do not fit
    world.desk.give(lock.id)
    assert world.mine(b, d) == [True, False]
    e_pool = {p["pool"]: p["used"] for p in world.desk.status()["pools"]}
    assert e_pool["api"] == "50"


def test_ports(world):
    world.busy = {3000}
    a = world.ask("port:3000-3002")
    b = world.ask("web")
    c = world.ask("port:3000-3002")
    assert (got(a, "PORT"), got(b, "WEB")) == ("3001", "3002")
    assert c.why == ["port 3000-3002 is held by #1 and held by #2 and in use by a program outside beonhopyo"]
    world.busy = set()
    assert got(world.desk.look(c.id), "PORT") == "3000"


def test_overlapping_port_needs_are_solved(world):
    t = world.ask("port:3000-3001", "port:3000")
    assert t.mine and (got(t, "PORT"), got(t, "PORT_1"), got(t, "PORT_2")) == ("3001,3000", "3001", "3000")
    needs = [Need(Pool("port", "ports", parse_ports(x)), n) for x, n in (("1-3", 1), ("1-2", 1), ("1", 1))]
    assert assign_ports(needs, lambda p: True) == {0: [3], 1: [2], 2: [1]}
    assert assign_ports(needs, lambda p: p != 3) is None
    with pytest.raises(Problem, match="can never be granted together"):
        parse_needs(["port:3000", "port:3000"], {})


def test_time_limit_keep_and_patience(world):
    a = world.ask("testdb", seconds=100)
    b, c = world.ask("testdb"), world.ask("testdb")
    world.now += 99
    assert world.mine(b) == [False]
    assert world.desk.keep(a.id, 200).until == 1299.0
    world.now = 1298
    assert world.mine(b, c) == [False, False]
    world.now = 1299
    world.desk.status()  # hands the ticket to b, but b does not come
    with pytest.raises(Problem, match="There is no ticket 1 any more"):
        world.desk.look(a.id)
    world.now = 1500
    assert world.mine(c) == [False]
    world.now = 1600  # 301 s after the grant
    assert world.mine(c) == [True]
    with pytest.raises(Problem, match="no ticket 2"):
        world.desk.look(b.id)


def test_time_limit_starts_when_the_ticket_is_picked_up(world):
    a, b = world.ask("testdb"), world.ask("testdb", seconds=100)
    world.desk.give(a.id)
    world.now += 200
    assert world.desk.look(b.id).until == 1300.0


def test_same_agent_cannot_hold_and_wait(world):
    a = world.ask("testdb", who="kim")
    other = world.ask("gpu=2", who="lee")
    with pytest.raises(Problem, match=r"kim already holds ticket 1\..*Not free now: gpu is held by #2"):
        world.ask("gpu", who="kim")
    assert world.ask("sim", who="kim").mine  # free, so nobody waits
    w = world.ask("testdb", who="park")
    with pytest.raises(Problem, match="park is already waiting with ticket"):
        world.ask("sim", who="park")
    with pytest.raises(Problem, match="belongs to lee, not to kim"):
        world.desk.give(other.id, "kim")
    world.desk.give(a.id, "kim")
    assert world.mine(w) == [True]


def test_dead_holder_and_reused_pid(world):
    p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    a = world.ask("testdb", pid=p.pid)
    b = world.ask("testdb")
    assert a.mine and world.mine(b) == [False]
    p.kill()
    p.wait()
    assert world.mine(b) == [True]
    world.desk.give(b.id)
    # Our own pid with another start time stands for a number that was given to a new process.
    c = world.ask("testdb", pid=os.getpid())
    d = world.ask("testdb")
    assert world.mine(d) == [False]
    born = proc.identity(os.getpid())
    world.desk.db.execute("UPDATE tickets SET born=? WHERE id=?", (born[:-1] + str((int(born[-1]) + 1) % 10), c.id))
    assert world.mine(d) == [True]


def test_identity():
    me = proc.identity(os.getpid())
    assert me and me != proc.UNKNOWN and me == proc.identity(os.getpid())
    assert proc.alive(os.getpid(), me)
    assert not proc.alive(None, None) and proc.identity(0) is None
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as p:
        born = proc.identity(p.pid)
        assert born != me and proc.alive(p.pid, born)
        p.kill()
        p.wait()
    assert not proc.alive(p.pid, born)


@pytest.mark.skipif(sys.platform != "darwin", reason="how macOS answers about processes of other users")
def test_start_time_of_other_users_processes_on_macos():
    assert proc.identity(1) not in (None, proc.UNKNOWN)
    assert proc._mac_of_others(os.getpid()) == proc.identity(os.getpid())
    assert proc._mac_of_others(99_999_999) is None


def test_reading_linux_proc_stat(monkeypatch):
    """A made-up /proc, so that this is also checked elsewhere. By proc(5) the state is field 3 and the start time field 22."""
    files = {"/proc/sys/kernel/random/boot_id": "b-1\n"}
    for pid, name, state in ((7, "a) S (b", "S"), (8, "sh", "Z")):
        files[f"/proc/{pid}/stat"] = f"{pid} ({name}) {state} " + " ".join(str(i) for i in range(4, 53)) + "\n"

    def fake_open(path, **_):
        if path not in files:
            raise FileNotFoundError(path)
        return io.StringIO(files[path])

    monkeypatch.setattr(proc, "open", fake_open, raising=False)
    monkeypatch.setattr(proc.os, "readlink", lambda path: "pid:[42]")
    monkeypatch.setattr(proc.os.path, "exists", lambda path: True)
    monkeypatch.setattr(sys, "platform", "linux")
    proc._linux_place.cache_clear()
    try:
        assert [proc.identity(p) for p in (7, 8, 9)] == ["b-1/pid:[42]/22", None, None]
        assert proc.alive(7, "b-1/pid:[42]/22")
        assert not proc.alive(7, "b-1/pid:[42]/21") and not proc.alive(7, "b-0/pid:[42]/22")  # reused number, restarted machine
        assert proc.alive(9, "b-1/pid:[41]/22")  # another container
    finally:
        proc._linux_place.cache_clear()


def test_number_reused_by_a_process_we_may_not_look_at(monkeypatch):
    monkeypatch.setattr(proc, "identity", lambda pid: proc.UNKNOWN)
    monkeypatch.setattr(sys, "platform", "win32")
    assert not proc.alive(5, "133000000000000000")
    assert proc.alive(5, proc.UNKNOWN)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert proc.alive(5, "1700000000.000001")


def test_waiting_does_not_write_to_the_disk(world):
    world.ask("testdb")
    b = world.ask("testdb")
    before = world.desk.db.total_changes
    for _ in range(50):
        world.now += 0.1
        assert world.mine(b) == [False]
    assert world.desk.db.total_changes == before
    for _ in range(100):  # 1000 s, far more than the patience, but it keeps asking
        world.now += 10.5
        assert world.mine(b) == ([False] if world.now < 1900 else [True])


def test_a_name_means_one_pool(world, tmp_path):
    a = world.ask("gpu")
    with pytest.raises(Problem, match='Pool "gpu" is declared as count 3 here, but ticket 1 uses it as count 2'):
        world.desk.ask(parse_needs(["gpu"], {"gpu": pool_from_text("gpu=3")}), "x", wrapped=False)
    world.desk.give(a.id)
    assert world.desk.ask(parse_needs(["gpu=3"], {"gpu": pool_from_text("gpu=3")}), "x", wrapped=False).mine
    assert world.desk.known_pools()["gpu"].capacity() == 3


@pytest.mark.parametrize(
    "needs, message",
    [
        (["simm"], 'Did you mean "sim"'),
        (["sim=4"], "only 3 of it in total"),
        (["memory=13GB"], "only 12GB of it in total"),
        (["memory=4"], "Say how much"),
        (["memory"], "Say how much"),
        (["nope=2"], "is not declared"),
        (["sim=0"], "whole number of 1 or more"),
        (["sim="], 'nothing after the "="'),
        (["sim", "sim"], "Ask for each pool once"),
        (["port"], "Say which port"),
        (["port:0"], "not a port"),
        (["port:5-3"], "not a port"),
        (["port:70000"], "not a port"),
        (["a b"], "cannot be a name"),
        (["home"], "reserved name"),
        ([], "Say what you need"),
    ],
)
def test_bad_needs(needs, message):
    with pytest.raises(Problem, match=message):
        parse_needs(needs, POOLS)


@pytest.mark.parametrize("text", ["api=60/minutes", "api=60 per min", "m=12G", "m=1,000MB", "m=12,000", "gpu=2.5", "gpu=-1", "web=3000-3010"])
def test_an_amount_we_cannot_read_is_not_taken_as_a_name(text):
    with pytest.raises(Problem, match="is not an amount this tool knows"):
        pool_from_text(text)


def test_names_with_digits_still_work():
    assert pool_from_text("sim=iPhone 17,17 Pro").units == ("iPhone 17", "17 Pro")
    assert pool_from_text("slot=1,2,30").units == ("1", "2", "30")


def test_a_slash_needs_quotes_in_the_file(tmp_path):
    file = tmp_path / "beonhopyo.toml"
    file.write_text('[pool."shop/testdb"]\ncount = 2', encoding="utf-8")
    assert find_pools(tmp_path, tmp_path / "home")["shop/testdb"].capacity() == 2
    for name in ("shop/testdb", "shop.testdb"):
        file.write_text(f"[pool.{name}]\ncount = 2", encoding="utf-8")
        with pytest.raises(Problem) as e:
            find_pools(tmp_path, tmp_path / "home")
        assert str(e.value).endswith(f'Write [pool."{name}"].')
    with pytest.raises(Problem, match=r'or a \[pool\."shop/testdb"\] section'):
        parse_needs(["shop/testdb=2"], {})


def test_similar_names_of_single_things_are_separate(world):
    assert world.ask("app1/testdb").mine
    b = world.ask("app2/testdb")
    assert b.mine and got(b, "APP2_TESTDB") == "1"


def test_toml(tmp_path):
    home, project = tmp_path / "home", tmp_path / "p" / "sub"
    home.mkdir()
    project.mkdir(parents=True)
    (home / "beonhopyo.toml").write_text('[pool.gpu]\ncount = 2\n[pool.memory]\ntotal = "1.5GB"', encoding="utf-8")
    (tmp_path / "p" / "beonhopyo.toml").write_text('[pool.phone]\nnames = ["전화기 1", "b"]\n[pool.api]\nper_hour = 5', encoding="utf-8")
    pools = find_pools(project, home)
    assert {n: p.capacity() for n, p in pools.items()} == {"gpu": 2, "memory": 1536, "phone": 2, "api": 5}
    assert pools["phone"].units == ("전화기 1", "b") and pools["api"].per == 3600
    (tmp_path / "p" / "beonhopyo.toml").write_text("[pool.gpu]\ncount = 3", encoding="utf-8")
    with pytest.raises(Problem, match='"gpu" is declared differently'):
        find_pools(project, home)
    for bad, message in (("[pool.x]\ncount = 0", "whole number"), ("[pool.x]\nsize = 3", "exactly one of"), ("x = 1", "only .pool.NAME."), ("[[[", "Cannot read")):
        (tmp_path / "p" / "beonhopyo.toml").write_text(bad, encoding="utf-8")
        with pytest.raises(Problem, match=message):
            find_pools(project, home)


@pytest.mark.parametrize("seed", range(4))
def test_random_operations_never_grant_twice(tmp_path, seed, monkeypatch):
    """1000 random steps each. A model kept by the test, not the database, says what is out."""
    monkeypatch.setattr(desk_module, "PATIENCE", 10**9)
    rng = random.Random(seed)
    w = World(tmp_path)
    w.desk.db.execute("PRAGMA synchronous=OFF")
    w.desk.db.execute("PRAGMA journal_mode=MEMORY")
    waiting, held, uses, order = {}, {}, [], 0
    kinds = {"sim": 3, "gpu": 2, "testdb": 1}

    def check():
        nonlocal order
        for i in list(waiting):
            t = w.desk.look(i)
            if not t.mine:
                assert t.why
                continue
            held[i] = t
            for need in waiting.pop(i):
                if need.startswith("api"):
                    uses.append((w.now, int(need[4:])))
        units = [("port" if n in ("PORT", "WEB") else n, u) for t in held.values() for n in ("SIM", "GPU", "TESTDB", "PORT", "WEB") for u in (got(t, n) or "").split(",") if u]
        assert len(units) == len(set(units))
        assert sum(int((got(t, "MEMORY") or "0GB")[:-2]) for t in held.values()) <= 12
        assert sum(n for at, n in uses if at > w.now - 60) <= 60

    for _ in range(1000):
        w.now += rng.random() * 3
        if rng.random() < 0.5 and len(waiting) < 8:
            needs = [f"{k}={rng.randint(1, top)}" if top > 1 else k for k, top in kinds.items() if rng.random() < 0.3]
            needs += [f"memory={rng.randint(1, 12)}GB"] if rng.random() < 0.3 else []
            needs += [f"api={rng.randint(1, 30)}"] if rng.random() < 0.2 else []
            needs += [rng.choice(["port:3000-3001", "port:3001", "web"])] if rng.random() < 0.3 else []
            if needs:
                waiting[w.ask(*needs).id] = needs
        elif held:
            i = rng.choice(list(held))
            w.desk.give(i)
            del held[i]
        check()
    # Nothing is stuck: when holders finish, everybody gets a turn.
    for _ in range(200):
        for i in list(held):
            w.desk.give(i)
            del held[i]
        w.now += 61
        check()
        if not waiting and not held:
            break
    assert not waiting and not held
    w.desk.close()
