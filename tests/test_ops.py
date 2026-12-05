"""The real process operations, on every OS. Every operation that changes something acts only
on a process this test started (a child `python -c` that sleeps); the refusal paths on
other processes are checked through the pure classification, without acting on them."""
import errno
import os
import subprocess
import sys
import time

import psutil
import pytest

from py_htop.ops import (WIN_CLASS_NICE, FakeOps, Reason, Result, Signal, default_ops,
                         win_class_for)

WIN = sys.platform == "win32"
SLEEPER = "import time\nwhile True: time.sleep(0.2)"
PARENT = ("import subprocess, sys, time\n"
          "c = subprocess.Popen([sys.executable, '-c', 'import time\\nwhile True: time.sleep(0.2)'])\n"
          "print(c.pid, flush=True)\n"
          "while True: time.sleep(0.2)")


@pytest.fixture
def child():
    """A child of ours that sleeps; ended afterwards whatever the test did."""
    procs = []

    def start(code: str = SLEEPER, **kw) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", code], **kw)
        procs.append(p)
        return p
    yield start
    for p in procs:
        if p.poll() is None:
            try:
                psutil.Process(p.pid).resume()
            except psutil.Error:
                pass
            p.kill()
        p.wait(timeout=10)


def wait_status(pid: int, want: set[str], timeout: float = 5.0) -> str:
    end = time.monotonic() + timeout
    st = ""
    while time.monotonic() < end:
        try:
            st = psutil.Process(pid).status()
        except psutil.NoSuchProcess:
            return "gone"
        if st in want:
            return st
        time.sleep(0.02)
    return st


def gone_pid() -> int:
    """A pid that names no process: one of our children, ended and reaped."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=30)
    return p.pid


def test_default_ops_is_the_real_one():
    ops = default_ops()
    assert type(ops).__name__ == ("WindowsOps" if WIN else "PosixOps")
    assert isinstance(default_ops(fake=True), FakeOps)
    first = ops.signals()[0]
    assert first.key == ("win.end" if WIN else "sig.term")


def test_win_class_steps():
    normal, above, below = 0x20, 0x8000, 0x4000
    assert win_class_for(0) == normal and win_class_for(-20) == 0x100 and win_class_for(19) == 0x40
    assert win_class_for(-1, normal) == above      # F7 from NORMAL: one class up
    assert win_class_for(1, normal) == below       # F8 from NORMAL: one class down
    assert win_class_for(-6, above) == 0x80        # ABOVE (-5) - 1 -> HIGH
    assert win_class_for(-4, above) == normal      # nearest is NORMAL already
    assert win_class_for(20, 0x40) == 0x40         # IDLE is the end of the scale
    for cls, nice in WIN_CLASS_NICE.items():
        assert win_class_for(nice, cls) == cls     # asking for what it has changes nothing


def test_end_a_child(child):
    ops = default_ops()
    p = child()
    r = ops.send(p.pid, ops.signals()[0])
    assert r == Result(p.pid, True)
    assert p.wait(timeout=10) != 0


def test_gone(child):
    ops = default_ops()
    pid = gone_pid()
    for r in (ops.send(pid, ops.signals()[0]), ops.suspend(pid), ops.set_nice(pid, 5)):
        assert not r.ok and r.reason == Reason.GONE, r


def test_never_a_group_or_everyone(monkeypatch):
    """pid 0 and -1 mean 'my group' and 'everyone' to kill(2): refused before the kernel."""
    calls = []
    monkeypatch.setattr(os, "kill", lambda *a: calls.append(a))
    ops = default_ops()
    for pid in (0, -1, -5):
        assert ops.send(pid, ops.signals()[0]).reason == Reason.PROTECTED
        assert ops.end_tree(pid)[0].reason == Reason.PROTECTED
    assert not calls


def test_not_itself():
    ops = default_ops()
    assert ops.suspend(os.getpid()).reason == Reason.PROTECTED


def test_suspend_resume(child):
    ops = default_ops()
    p = child()
    time.sleep(0.3)
    assert ops.suspend(p.pid).ok
    assert wait_status(p.pid, {psutil.STATUS_STOPPED}) == psutil.STATUS_STOPPED
    assert ops.resume(p.pid).ok
    assert wait_status(p.pid, {psutil.STATUS_SLEEPING, psutil.STATUS_RUNNING}) != \
        psutil.STATUS_STOPPED


def test_nice_lower_priority(child):
    ops = default_ops()
    p = child()
    assert ops.set_nice(p.pid, 5).ok
    got = psutil.Process(p.pid).nice()
    if WIN:
        assert got == 0x4000                         # BELOW_NORMAL
    else:
        assert got == 5


@pytest.mark.skipif(not WIN and os.geteuid() == 0, reason="root may raise priority")
def test_nice_raise_needs_admin_on_posix(child):
    ops = default_ops()
    p = child()
    assert ops.set_nice(p.pid, 10).ok
    r = ops.set_nice(p.pid, 0 if not WIN else -20)
    if WIN:
        # HIGH needs nothing on Windows; REALTIME needs the privilege, which an admin has
        assert r.ok or r.reason == Reason.NEEDS_ADMIN, r
    else:
        # Linux lets a user lower nice down to 20 - RLIMIT_NICE (the default limit 0: never)
        import resource
        if hasattr(resource, "RLIMIT_NICE"):
            soft = resource.getrlimit(resource.RLIMIT_NICE)[0]
            if soft == resource.RLIM_INFINITY or 20 - soft <= 0:
                pytest.skip(f"RLIMIT_NICE {soft} lets us raise priority")
        assert not r.ok and r.reason == Reason.NEEDS_ADMIN, r
        assert "setpriority" in r.detail


def test_end_tree_children_first(child):
    ops = default_ops()
    p = child(PARENT, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    kid = int(p.stdout.readline())
    res = ops.end_tree(p.pid)
    assert all(r.ok for r in res), res
    pids = [r.pid for r in res]
    assert pids.index(kid) < pids.index(p.pid)
    p.wait(timeout=10)
    assert wait_status(kid, {"gone", psutil.STATUS_ZOMBIE}) in ("gone", psutil.STATUS_ZOMBIE)


def test_affinity(child):
    ops = default_ops()
    p = child()
    got = ops.get_affinity(p.pid)
    if sys.platform == "darwin":
        assert isinstance(got, Result) and got.reason == Reason.UNSUPPORTED
        assert ops.set_affinity(p.pid, [0]).reason == Reason.UNSUPPORTED
        return
    assert isinstance(got, list) and got, got
    assert ops.set_affinity(p.pid, [got[0]]).ok
    assert ops.get_affinity(p.pid) == [got[0]]
    assert ops.set_affinity(p.pid, []).reason == Reason.FAILED


@pytest.mark.skipif(WIN, reason="POSIX errno classification")
def test_posix_refusal_split(monkeypatch):
    """EPERM is split by the process's owner; read-only: nothing is sent to pid 1."""
    from py_htop import ops_posix
    eperm = PermissionError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(os, "geteuid", lambda: 4242)
    monkeypatch.setattr(ops_posix, "_owner_uid", lambda pid: 0)
    assert ops_posix.refusal(1, eperm, "kill(15)").reason == Reason.OTHER_USER
    monkeypatch.setattr(ops_posix, "_owner_uid", lambda pid: 4242)
    assert ops_posix.refusal(1, eperm, "kill(15)").reason == Reason.NEEDS_ADMIN
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert ops_posix.refusal(1, eperm, "kill(15)").reason == Reason.PROTECTED
    esrch = ProcessLookupError(errno.ESRCH, "No such process")
    r = ops_posix.refusal(1, esrch, "kill(15)")
    assert r.reason == Reason.GONE and "ESRCH" in r.detail


@pytest.mark.skipif(not WIN, reason="Windows' access-denied split")
def test_windows_denied_split():
    """Reads only: classify the System process and ourselves, never act on them."""
    from py_htop import ops_windows as ow
    assert ow.why_denied(4, "x").reason == Reason.PROTECTED
    _, elevated = ow.me()
    want = Reason.PROTECTED if elevated else Reason.NEEDS_ADMIN
    assert ow.why_denied(os.getpid(), "x").reason == want
    assert ow.WindowsOps().send(4, Signal("win.end", 0)).reason == Reason.PROTECTED


@pytest.mark.skipif(not WIN, reason="Windows' access-denied split")
def test_windows_system_processes_are_another_users():
    """Reads only: SYSTEM's processes classify as another user's (or protected), through the
    token or, where the token is closed, the WTS process list; never acted on."""
    from py_htop import ops_windows as ow
    assert ow._owner_is_me_wts(os.getpid()) is True
    system = []
    for p in psutil.process_iter(["pid", "username"]):
        if (p.info["username"] or "").upper().endswith("\\SYSTEM") and p.pid not in (0, 4):
            system.append(p.pid)
    assert system
    got = {pid: ow.why_denied(pid, "x").reason for pid in system[:12]}
    assert set(got.values()) <= {Reason.OTHER_USER, Reason.PROTECTED, Reason.GONE}, got
    assert Reason.OTHER_USER in got.values(), got
    assert ow._owner_is_me_wts(system[0]) in (False, None)
