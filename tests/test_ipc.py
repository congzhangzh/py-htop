"""The debug IPC channel and py-htop-ctl, on every OS: a fake App served in this process (the
loop on this thread, the client on another), and a headless py-htop in a child process driven
by py-htop-ctl as the mesh drives one over ssh."""
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from py_htop import ctl, ipc
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.ipc.proto import parse_key
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, ScriptedInput

WIN = sys.platform == "win32"


@pytest.fixture
def chan_dir(monkeypatch, tmp_path):
    """POSIX: the channels go to a folder of the test's own (short: macOS caps a socket's path
    at 104 bytes), never the user's real one."""
    if WIN:
        yield None
        return
    base = str(tmp_path)
    if len(base) > 60:
        base = tempfile.mkdtemp(prefix="pht-", dir="/tmp")
    monkeypatch.setenv("XDG_RUNTIME_DIR", base)
    yield os.path.join(base, "py-htop")


def make_app(cols=100, rows=30):
    return App(FakeCollector(n=50), FakeOps(), ScriptedInput(size=(cols, rows)), None, PLAIN,
               interval=0.0)


def drive(app, server, client_fn, limit=20.0):
    """Run client_fn on a thread while this thread runs the app's loop; return its result."""
    box = {}

    def run():
        try:
            box["v"] = client_fn()
        except BaseException as e:                     # re-raised on the test's thread
            box["e"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    end = time.monotonic() + limit
    while t.is_alive() and time.monotonic() < end:
        server.poll()
        app.step()
        time.sleep(0.005)
    t.join(1)
    if "e" in box:
        raise box["e"]
    assert "v" in box, "the client did not finish"
    return box["v"]


def test_parse_key():
    assert parse_key("down") == Key("down")
    assert parse_key("C-d") == Key("d", ctrl=True)
    assert parse_key("C-M-x") == Key("x", ctrl=True, alt=True)
    assert parse_key("S-tab") == Key("tab", shift=True)
    assert parse_key("-") == Key("-") and parse_key("C-") == Key("C-")
    assert parse_key(" ") == Key("space")
    assert parse_key({"key": "q", "alt": True}) == Key("q", alt=True)
    for bad in ("", None, {"ctrl": True}, 5):
        with pytest.raises(ValueError):
            parse_key(bad)


def test_serve_answers_and_keys(chan_dir):
    app = make_app()
    with ipc.serve(app) as server:
        def client():
            with ipc.Client(server.address) as c:
                hello = c.request({"cmd": "hello"})
                assert c.request({"cmd": "keys", "keys": ["N"]}) == {"ok": True, "n": 1}
                st = c.request({"cmd": "state"})
                assert c.request({"cmd": "keys", "keys": ["down"] * 6})["n"] == 6
                st2 = c.request({"cmd": "state"})
                scr = c.request({"cmd": "screen"})
                tim = c.request({"cmd": "timings"})
                return hello, st, st2, scr, tim
        hello, st, st2, scr, tim = drive(app, server, client)
    assert hello["pid"] == os.getpid() and (hello["cols"], hello["rows"]) == (100, 30)
    assert st["sort"] == "pid" and st["reverse"] is False
    assert st2["selected_pid"] == 7                   # read after write: the frame after keys
    assert len(scr["rows"]) == 30 and any("PID" in r for r in scr["rows"])
    assert tim["frames"] >= 2 and tim["collector"]


def send_raw(c, data: bytes) -> dict:
    import json
    c.c.sendall(data)
    while b"\n" not in c.buf:
        c.buf += c.c.recv(65536)
    line, c.buf = c.buf.split(b"\n", 1)
    return json.loads(line)


def test_errors_never_stop_the_app(chan_dir):
    app = make_app()
    with ipc.serve(app) as server:
        def client():
            with ipc.Client(server.address) as c:
                return (send_raw(c, b"not json\n"), send_raw(c, b"[1, 2]\n"),
                        c.request({"cmd": "nope"}),
                        c.request({"cmd": "keys", "keys": ["down", {"bad": 1}]}),
                        c.request({"cmd": "keys", "keys": "q"}), c.request({"cmd": "resize"}),
                        c.request({"cmd": "state"}))
        *errs, st = drive(app, server, client)
    for e in errs:
        assert set(e) == {"error"}, e
    assert st["selected"] == 0 and not st["quit"]       # nothing handled when one key is bad


def test_resize(chan_dir):
    app = make_app()
    with ipc.serve(app) as server:
        def client():
            with ipc.Client(server.address) as c:
                assert c.request({"cmd": "resize", "cols": 80, "rows": 12}) == {"ok": True}
                return c.request({"cmd": "screen"})
        scr = drive(app, server, client)
    assert len(scr["rows"]) == 12


def test_no_answer_when_not_polled(chan_dir, monkeypatch):
    monkeypatch.setattr(ipc, "ANSWER_WAIT", 0.3)
    app = make_app()
    with ipc.serve(app) as server:
        with ipc.Client(server.address, timeout=5) as c:
            got = c.request({"cmd": "state"})           # nobody calls poll()
            hello = c.request({"cmd": "hello"})         # answered without the app's thread
            tim = c.request({"cmd": "timings"})
    assert "did not answer" in got["error"]
    assert hello["pid"] == os.getpid() and hello["frames"] == 0 and tim["frames"] == 0


def test_poll_is_cheap_when_idle(chan_dir):
    app = make_app()
    with ipc.serve(app) as server:
        t0 = time.perf_counter()
        for _ in range(10000):
            server.poll()
        per = (time.perf_counter() - t0) / 10000
    assert per < 50e-6, f"{per * 1e6:.1f} µs a poll"


@pytest.mark.skipif(WIN, reason="the Unix socket's modes")
def test_socket_is_owner_only_and_removed(chan_dir):
    app = make_app()
    server = ipc.serve(app)
    try:
        assert stat.S_IMODE(os.stat(chan_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(server.address).st_mode) == 0o600
        assert server.address == os.path.join(chan_dir, f"{os.getpid()}.sock")
        assert [c.pid for c in ipc.channels()] == [os.getpid()]
    finally:
        server.close()
    assert not os.path.exists(server.address)
    assert ipc.channels() == []


@pytest.mark.skipif(WIN, reason="the Unix socket's folder")
def test_stale_sockets_are_skipped_and_cleaned(chan_dir):
    import socket
    os.makedirs(chan_dir, mode=0o700, exist_ok=True)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    stale = os.path.join(chan_dir, f"{dead.pid}.sock")
    s = socket.socket(socket.AF_UNIX)
    s.bind(stale)
    s.close()
    assert ipc.channels() == []                         # its process has ended
    with ipc.serve(make_app()):
        assert not os.path.exists(stale)


@pytest.mark.skipif(not WIN, reason="the named pipe's DACL")
def test_pipe_is_owner_only():
    from py_htop.ipc import _win
    with ipc.serve(make_app()) as server:
        assert server.address == f"\\\\.\\pipe\\py-htop-{_win.my_sid()}-{os.getpid()}"
        # only our own pid: another py-htop of this user may be running (a teammate's)
        assert os.getpid() in [c.pid for c in ipc.channels()]
        with pytest.raises(OSError):                     # the name is taken: no second server
            _win.PipeListener(server.address)
    assert os.getpid() not in [c.pid for c in ipc.channels()]


def test_ctl_drives_a_headless_py_htop(chan_dir, capsys):
    """The mesh's way: a headless py-htop in its own process, py-htop-ctl against it."""
    env = dict(os.environ)
    p = subprocess.Popen([sys.executable, "-m", "py_htop.ipc", "--headless", "90x20", "--fake",
                          "--seconds", "60"], stdout=subprocess.PIPE, text=True, encoding="utf-8",
                         env=env)
    try:
        line = p.stdout.readline()
        assert line.startswith("py-htop ipc "), line
        pid = line.split()[2]                          # not p.pid: a venv launcher on Windows
        assert ctl.main(["--pid", pid, "hello"]) == 0
        assert '"rows": 20' in capsys.readouterr().out
        assert ctl.main(["--pid", pid, "keys", "N", "down", "down"]) == 0
        assert ctl.main(["--pid", pid, "state"]) == 0
        assert '"selected_pid": 3' in capsys.readouterr().out
        assert ctl.main(["--pid", pid, "screen"]) == 0
        rows = capsys.readouterr().out.splitlines()
        assert len(rows) == 20 and any("PID" in r for r in rows)
        assert ctl.main(["--pid", pid, "keys", "q"]) == 0
        assert p.wait(timeout=10) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert ctl.main(["--pid", pid, "screen"]) == 2
    assert "no py-htop --ipc running" in capsys.readouterr().err


def test_select_by_pid_then_keys_in_one_step(chan_dir):
    """select + keys in one poll: F9 (the signal menu) and Enter reach exactly that pid."""
    app = make_app()
    ops = app.ops
    with ipc.serve(app) as server:
        def client():
            with ipc.Client(server.address) as c:
                c.request({"cmd": "keys", "keys": ["N"]})
                miss = c.request({"cmd": "keys", "select": 999999, "keys": ["f9"]})
                bad = c.request({"cmd": "keys", "select": "12", "keys": []})
                menu = c.request({"cmd": "keys", "select": 12, "keys": ["f9"]})
                open_st = c.request({"cmd": "state"})
                ok = c.request({"cmd": "keys", "keys": ["enter"]})
                return miss, bad, menu, open_st, ok, c.request({"cmd": "state"})
        miss, bad, menu, open_st, ok, st = drive(app, server, client)
    assert "error" in miss and "error" in bad and menu == ok == {"ok": True, "n": 1}
    assert open_st["mode"] == "signal" and open_st["menu_targets"] == [12]
    assert st["mode"] == "list" and st["menu_targets"] == []
    assert st["selected_pid"] == 12 and st["tagged"] == []
    assert [e for e in ops.log if e[0] == "send"] == [("send", 12, 15)]   # hit 12 only


def test_close_leaves_no_thread(chan_dir):
    before = set(threading.enumerate())
    app = make_app()
    with ipc.serve(app) as server:
        def client():
            with ipc.Client(server.address) as c:
                return c.request({"cmd": "state"})
        drive(app, server, client)
    left = [t.name for t in set(threading.enumerate()) - before if t.is_alive()]
    assert not left, left


def test_hello_pays_no_version_lookup_before_the_first_frame(monkeypatch):
    """hello is how a start is timed over the IPC: before frame 1 it must not import
    importlib.metadata (~60 ms); afterwards the version is looked up once and kept."""
    import py_htop
    from py_htop.ipc.proto import Answerer
    calls = []
    monkeypatch.setattr(py_htop, "version", lambda: calls.append(1) or "py-htop 9.9")
    app = make_app()
    a = Answerer(app)
    assert a.answer({"cmd": "hello"})["version"] is None and not calls
    app.step()
    assert a.answer({"cmd": "hello"})["version"] == "py-htop 9.9"
    assert a.answer({"cmd": "hello"})["version"] == "py-htop 9.9" and len(calls) == 1


def test_hello_counts_the_cpus():
    from py_htop.ipc.proto import Answerer
    app = make_app()
    a = Answerer(app)
    assert a.answer({"cmd": "hello"})["cpus"] is None          # no snapshot yet
    app.step()
    assert a.answer({"cmd": "hello"})["cpus"] == len(app.snap.system.cpu_pct) > 0


def test_mesh_check_reads_the_cpu_meters():
    """release/mesh_check.py's meter parser against the view's two forms, drawn by the app."""
    import importlib.util
    import pathlib
    from dataclasses import replace
    path = pathlib.Path(__file__).resolve().parent.parent / "release" / "mesh_check.py"
    spec = importlib.util.spec_from_file_location("mesh_check", path)
    mc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mc)
    for n, size in ((4, (120, 40)), (32, (120, 40)), (256, (100, 30)), (1, (80, 24))):
        col = FakeCollector(n=40)
        real = col.collect

        def collect(real=real, n=n):
            snap = real()
            return replace(snap, system=replace(snap.system, cpu_pct=[12.5] * n))
        col.collect = collect
        app = App(col, FakeOps(), ScriptedInput(size=size), None, PLAIN, interval=0.0)
        app.step()
        assert mc.meter_cores(app.screen.text()) == list(range(n)), (n, app.screen.text()[:8])
    assert mc.meter_cores(["  0[||  3.0%   1[|  2.0%", "Mem[|| 1G/2G]", " PID USER Command"]) == [0, 1]


def test_mesh_check_does_not_read_a_gpu_name_ending_in_digits_as_a_core():
    """A narrow screen labels a GPU row by its card name: "NVIDIA RTX 5070[" is not core 5070 (20261205.10's
    first Windows mesh run counted 33 meters on a 32-core laptop)."""
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parent.parent / "release" / "mesh_check.py"
    spec = importlib.util.spec_from_file_location("mesh_check", path)
    mesh_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mesh_check)
    rows = ["  0[|| 6.5%]  1[| 3.0%]", "NVIDIA RTX 5070[|||   20.4%]", "AMD 610M[|  3.0%]", "  0-1[||]"]
    assert mesh_check.meter_cores(rows) == [0, 0, 1, 1]
