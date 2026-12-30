"""The real program in real processes: real ports, real kills."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

import pytest

from beonhopyo.cli import exit_code, launch, main
from beonhopyo.needs import Problem
from beonhopyo.ports import is_free

ME = [sys.executable, "-m", "beonhopyo"]
PY = [sys.executable, "-c"]
LONG = 120  # seconds. Only a program that hangs gets there, so a slow machine does not fail the tests


@pytest.fixture
def cli(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BEONHOPYO")}
    env |= {"BEONHOPYO_HOME": str(tmp_path / "state"), "PYTHONUTF8": "1"}

    def call(*args, start=False, **k):
        k = {"env": env, "cwd": tmp_path, "encoding": "utf-8", "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "stdin": subprocess.DEVNULL} | k
        p = subprocess.Popen([*ME, *map(str, args)], **k)
        if start:
            return p
        out, err = p.communicate(timeout=LONG)
        return p.returncode, out, err

    call.env = env
    return call


def until(check, seconds=LONG):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(0.03)
    raise AssertionError("it did not happen in time")


def tickets(cli):
    return json.loads(cli("status", "--json")[1])["tickets"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_run_passes_variables_and_exit_code(cli):
    port = free_port()
    show = "import os,sys; print(os.environ['BEONHOPYO_PORT'], os.environ['BEONHOPYO_TESTDB'], sys.argv[1]); sys.exit(7)"
    code, out, err = cli("run", "--need", "testdb", "--need", f"port:{port}", "--", *PY, show, "--need")
    assert (code, out.split(), err) == (7, [str(port), "1", "--need"], "")
    assert tickets(cli) == []


def test_errors(cli):
    assert cli("run", "--need", "x", "--", "no-such-program-here")[0] == 127
    assert "Write the command after" in cli("run", "--need", "x")[2]
    code, _, err = cli("wait", "9")
    assert code == 1 and "There is no ticket 9 any more" in err
    assert cli("take", "--need", "x", "--for", "soon")[0] == 2
    assert cli("take", "--need", "x", "--for", "0")[0] == 1
    assert cli("take", "--need", "x", "--", "ls")[0] == 2
    assert "is not a ticket or process number" in cli("give", "9" * 20)[2]
    assert "no running process 0" in cli("take", "--need", "x", "--pid", "0")[2]
    assert tickets(cli) == []


def test_ticket_of_a_process_ends_with_it(cli):
    with subprocess.Popen([*PY, "input()"], stdin=subprocess.PIPE) as owner:
        assert cli("take", "--need", "testdb", "--pid", owner.pid)[0] == 0
        assert cli("take", "--need", "testdb", "--timeout", "0")[0] == 75
        owner.kill()
    assert cli("wait", "2", "--timeout", "60")[1].startswith("Ticket 2 is yours")


def test_real_ports_are_tested(cli):
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::1"), (socket.AF_INET6, "::")):
        with socket.socket(family) as s:
            try:
                s.bind((host, 0))
            except OSError:
                continue
            s.listen()
            port = s.getsockname()[1]
            assert not is_free(port), host
            code, out, _ = cli("take", "--need", f"port:{port}", "--timeout", "0")
            assert code == 75 and f"port {port} is in use by a program outside beonhopyo" in out
        assert is_free(port)


def test_take_wait_give(cli):
    code, out, _ = cli("take", "--need", "testdb", "--as", "kim")
    out = out.replace("14m", "15m")  # after a second of delay
    assert (code, out.splitlines()) == (0, ["Ticket 1 is yours for 15m.", "BEONHOPYO_TICKET=1", "BEONHOPYO_TESTDB=1", "Give it back when done: beonhopyo give 1"])
    code, out, _ = cli("take", "--need", "testdb", "--as", "lee", "--timeout", "0")
    assert code == 75 and out.splitlines()[0] == "Ticket 2 is still waiting: testdb is held by #1."
    text = cli("status")[1]
    assert "#1 kim: testdb, for" in text and "#2 lee: testdb, for" in text and "testdb: 1 of 1 used" in text
    assert "belongs to kim" in cli("give", "1", "--as", "lee")[2]
    waiter = cli("wait", "2", "--json", start=True)
    time.sleep(0.4)
    assert cli("give", "1", "--as", "kim")[0] == 0
    answer = json.loads(waiter.communicate(timeout=LONG)[0])
    assert answer["state"] == "yours" and answer["variables"] == {"BEONHOPYO_TICKET": "2", "BEONHOPYO_TESTDB": "1"}
    assert cli("keep", "2", "--for", "2h")[1] == "Ticket 2 is yours for another 2h00m.\n"


def test_timeout_does_not_run_the_command(cli, tmp_path):
    cli("take", "--need", "testdb")
    code, _, err = cli("run", "--need", "testdb", "--timeout", "0.3", "--", *PY, "open('ran','w')")
    assert code == 75 and "the command was not run" in err and not (tmp_path / "ran").exists()
    assert len(tickets(cli)) == 1


SLEEP = "import os,time; open('child','w').write(str(os.getpid())); time.sleep(300)"


def started_child(tmp_path):
    f = tmp_path / "child"
    return int(until(lambda: f.exists() and f.read_text()))


def test_killed_child(cli, tmp_path):
    p = cli("run", "--need", "testdb", "--", *PY, SLEEP, start=True)
    os.kill(started_child(tmp_path), 9)
    assert p.wait(timeout=LONG) != 0
    assert tickets(cli) == []


def test_killed_wrapper_keeps_the_ticket_until_the_command_ends(cli, tmp_path):
    p = cli("run", "--need", "testdb", "--", *PY, SLEEP, start=True)
    child = started_child(tmp_path)
    until(lambda: noted_command(tmp_path))
    p.kill()
    p.wait()
    waiter = cli("run", "--need", "testdb", "--", *PY, "print('ran')", start=True)
    time.sleep(1)
    assert waiter.poll() is None, "the command still uses the database"
    os.kill(child, 9)
    assert waiter.communicate(timeout=LONG)[0].strip() == "ran"
    assert tickets(cli) == []


def test_killed_waiter_leaves_the_queue(cli):
    cli("take", "--need", "testdb")
    p = cli("run", "--need", "testdb", "--", *PY, "0", start=True)
    until(lambda: len(tickets(cli)) == 2)
    p.kill()
    p.wait()
    until(lambda: [t["ticket"] for t in tickets(cli)] == [1])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signal that can be passed on")
def test_stop_is_passed_on(cli, tmp_path):
    p = cli("run", "--need", "testdb", "--", *PY, SLEEP, start=True)
    child = started_child(tmp_path)
    p.terminate()
    assert p.wait(timeout=LONG) == 143
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
    assert tickets(cli) == []


@pytest.mark.skipif(sys.platform == "win32", reason="nohup is a POSIX habit")
def test_nohup_still_works(cli, tmp_path):
    args = ["beonhopyo", "run", "--need", "x", "--", *PY, SLEEP]
    code = f"import signal, runpy, sys; signal.signal(signal.SIGHUP, signal.SIG_IGN); sys.argv={args!r}; runpy.run_module('beonhopyo')"
    p = subprocess.Popen([*PY, code], env=cli.env, cwd=tmp_path)
    child = started_child(tmp_path)
    p.send_signal(1)
    os.kill(child, 1)
    time.sleep(0.4)
    assert p.poll() is None and len(tickets(cli)) == 1
    p.terminate()
    assert p.wait(timeout=LONG) == 143


def test_run_inside_run(cli):
    inner = [*ME, "run", "--need"]
    assert cli("run", "--need", "testdb", "--", *inner, "testdb", "--", *PY, "print('in')")[:2] == (0, "in\n")
    cli("take", "--need", "other")
    code, _, err = cli("run", "--need", "testdb", "--", *inner, "other", "--", *PY, "print('in')")
    assert code == 1 and "already runs under ticket" in err and "Not free now: other is held by #" in err


def test_take_inside_run_never_waits(cli):
    take = [*ME, "take", "--timeout", "0", "--need"]
    code, out, err = cli("run", "--need", "testdb", "--", *take, "testdb")
    assert (code, out) == (1, "") and "already runs under ticket 1, which holds all of this" in err and err.strip().endswith("BEONHOPYO_TESTDB=1")
    assert tickets(cli) == []  # it used to leave a waiting ticket behind, which blocked everybody for 5 minutes
    cli("take", "--need", "other")
    code, out, err = cli("run", "--need", "testdb", "--", *take, "other")
    assert (code, out) == (1, "") and "ask for everything in the outer request" in err and "Not free now: other is held by #2" in err
    code, out, _ = cli("run", "--need", "testdb", "--", *take, "third")
    assert code == 0 and "BEONHOPYO_THIRD=1" in out


def test_forgotten_dashes(cli):
    code, _, err = cli("run", "--need", "testdb", "npm", "test")
    assert code == 2 and "unrecognized arguments: npm test." in err and 'Write "--" before the command' in err


def test_removed_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BEONHOPYO_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(os, "getcwd", lambda: (_ for _ in ()).throw(FileNotFoundError(2, "gone")))
    assert main(["take", "--need", "testdb"]) == 1
    assert "The current folder does not exist any more" in capsys.readouterr().err


def test_state_folder_must_mean_the_same_everywhere(cli, tmp_path):
    code, _, err = cli("status", env=cli.env | {"BEONHOPYO_HOME": "state2"})
    assert code == 1 and "must be a full path" in err and not (tmp_path / "state2").exists()
    env = cli.env | {"BEONHOPYO_HOME": "~/state3", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    assert cli("status", env=env)[0] == 0
    assert (tmp_path / "state3" / "tickets.db").is_file() and not (tmp_path / "~").exists()


def test_order_of_arrival(cli, tmp_path):
    cli("take", "--need", "testdb")
    ps = []
    for i in range(6):
        ps.append(cli("run", "--need", "testdb", "--quiet", "--", *PY, f"open('order','a').write('{i}')", start=True))
        until(lambda n=i: len(tickets(cli)) == n + 2)
    cli("give", "1")
    for p in ps:
        assert p.wait(timeout=LONG) == 0
    assert (tmp_path / "order").read_text() == "012345"


WORK = """
import os, random, time
marks = [k[10:] + v for k, v in os.environ.items() if k in ("BEONHOPYO_GPU", "BEONHOPYO_TESTDB", "BEONHOPYO_PORT")]
for m in marks:
    os.close(os.open("in-" + m, os.O_CREAT | os.O_EXCL))  # fails if anybody else has the same thing now
time.sleep(random.random() / 20)
for m in marks:
    os.remove("in-" + m)
open("done-" + os.environ["BEONHOPYO_TICKET"], "x").close()
"""


HOLD = """
import os, time
open("holding-" + os.environ["BEONHOPYO_TICKET"], "x").close()
end = time.monotonic() + 300
while not os.path.exists("stop") and time.monotonic() < end:
    time.sleep(0.05)
"""


def test_many_processes_at_once(cli, tmp_path):
    """24 processes start together. Every third one is killed hard, wherever it is by then, and its command goes on for a while."""
    wants = (["gpu"], ["gpu", "testdb"], [f"port:{free_port()}", "gpu"])
    ps = []
    for i in range(24):
        args = [x for n in wants[i % 3] for x in ("--need", n)]
        ps.append(cli("run", "--quiet", "--pool", "gpu=2", *args, "--", *PY, WORK if i % 3 else HOLD, start=True, stdout=None, stderr=None))
    until(lambda: list(tmp_path.glob("holding-*")))
    for p in ps[::3]:
        p.kill()
        p.wait()
    (tmp_path / "stop").touch()
    assert [p.wait(timeout=LONG) for i, p in enumerate(ps) if i % 3] == [0] * 16
    assert len(list(tmp_path.glob("done-*"))) == 16
    assert not list(tmp_path.glob("in-*"))
    until(lambda: tickets(cli) == [])


def noted_command(tmp_path):
    """The process number of a running command, once its wrapper has written it down."""
    with closing(sqlite3.connect(tmp_path / "state" / "tickets.db", timeout=LONG)) as db:
        return db.execute("SELECT child FROM tickets WHERE child IS NOT NULL").fetchone()


def test_ticket_of_a_running_command_cannot_be_picked_up_by_hand(cli, tmp_path):
    """wait used to answer "Ticket 1 is yours" for the ticket of someone else's command."""
    p = cli("run", "--need", "testdb", "--", *PY, HOLD, start=True)
    until(lambda: list(tmp_path.glob("holding-*")))
    code, out, err = cli("wait", "1")
    assert (code, out) == (1, "") and "Ticket 1 belongs to a running command" in err
    (tmp_path / "stop").touch()
    assert p.wait(timeout=LONG) == 0


def test_wait_with_pid_also_counts_when_it_is_our_turn_already(cli):
    with subprocess.Popen([*PY, "input()"], stdin=subprocess.PIPE) as owner:
        cli("take", "--need", "testdb")
        assert cli("take", "--need", "testdb", "--timeout", "0")[0] == 75
        cli("give", "1")
        assert cli("wait", "2", "--pid", owner.pid)[0] == 0
        assert [t["ticket"] for t in tickets(cli)] == [2]
        owner.kill()
    assert tickets(cli) == []


def test_exit_code_survives_a_broken_state_file(cli, tmp_path):
    code, _, err = cli("run", "--need", "x", "--", *PY, "import sys, time; time.sleep(1); open('state/tickets.db','w').write('broken'*999); sys.exit(5)")
    assert code == 5 and "could not give ticket 1 back" in err


def test_run_three_deep_knows_the_outermost_ticket(cli):
    def run(need, *command):
        return [*ME, "run", "--need", need, "--", *command]

    assert cli(*run("testdb", *run("other", *run("testdb", *PY, "print('in')")))[3:])[:2] == (0, "in\n")


def test_exit_codes():
    assert [exit_code(c) for c in (0, 7, 255, -9, -15)] == [0, 7, 255, 137, 143]
    assert exit_code(0xC0000005) == -1073741819  # the same 32 bits


def test_batch_files_on_windows_get_quoted_arguments():
    npm = r"C:\Program Files\nodejs\npm.CMD"
    assert launch(npm, ["test", "a b", "a&b", "(x)|y\\", ""], True) == r'"C:\Program Files\nodejs\npm.CMD" test "a b" "a&b" "(x)|y\\" ""'
    assert launch("node.exe", ["a&b"], True) == ["node.exe", "a&b"] and launch("x.cmd", ["a&b"], False) == ["x.cmd", "a&b"]
    for bad in ('"&calc', "a\nb"):
        with pytest.raises(Problem, match="cannot be passed safely"):
            launch(npm, [bad], True)


@pytest.mark.skipif(sys.platform != "win32", reason="batch files")
def test_real_batch_file(cli, tmp_path):
    (tmp_path / "show.py").write_text("import json, sys; print(json.dumps(sys.argv[1:])); sys.exit(6)", encoding="utf-8")
    (tmp_path / "show.cmd").write_text(f'@"{sys.executable}" "%~dp0show.py" %*\n', encoding="utf-8")
    words = ["plain", "a b", "a&b", "(x)|y", "<z>"]
    code, out, _ = cli("run", "--need", "x", "--", tmp_path / "show.cmd", *words)
    assert (code, json.loads(out)) == (6, words)


@pytest.mark.skipif(sys.platform == "win32", reason="there every port may be bound")
def test_low_port_that_we_may_not_bind_is_not_called_busy(monkeypatch):
    class Refusing(socket.socket):
        def bind(self, address):
            raise PermissionError(13, "Permission denied")

    port = free_port()
    monkeypatch.setattr(socket, "socket", Refusing)
    assert is_free(port)
    monkeypatch.undo()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        monkeypatch.setattr(socket, "socket", Refusing)
        assert not is_free(s.getsockname()[1])
