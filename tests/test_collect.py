"""The collectors: this OS's own one against what we know of ourselves, the extras helper, and the
parsers on fixed input (so each OS's parsing is tested on every OS)."""
import getpass
import shutil
import os
import struct
import sys
import threading
import time

import pytest

from py_htop.collect import default_collector, own_name, rates
from py_htop.collect._extras import Extras
from py_htop.collect.macos import parse_procargs
from py_htop.collect.windows import class_of_base, nice_of_base
from py_htop.model import Proc, Snapshot, SystemInfo


@pytest.fixture(scope="module")
def own():
    col = default_collector()
    yield col
    col.close()


def test_default_is_this_os_own(own):
    assert own.name == own_name()


def test_own_collector_finds_us(own):
    snap = own.collect()
    own.extras.wait_idle(10.0)
    snap = own.collect()
    me = {p.pid: p for p in snap.procs}[os.getpid()]
    assert me.ppid == os.getppid()
    assert me.rss > 1 << 20 and me.threads >= 1 and not me.denied
    assert abs(me.start_time - _psutil_start()) < 2.0
    assert me.user is not None and me.user.lower() == getpass.getuser().lower()
    assert me.cmdline and ("pytest" in me.cmdline or "python" in me.cmdline.lower())
    assert all(p.cpu_pct == 0.0 for p in snap.procs)     # rates() fills it, not a collector
    assert len({p.pid for p in snap.procs}) == len(snap.procs)
    s = snap.system
    assert s.mem_total > s.mem_used > 0 and s.cpu_pct and s.tasks == len(snap.procs)
    assert s.uptime > 0 and s.threads >= s.tasks
    assert (s.load is None) == (sys.platform == "win32")
    assert all(0.0 <= c <= 100.0 for c in s.cpu_pct)
    # a bar per logical CPU (20261205.2 showed 1 of 32 on Windows): the OS's own count
    assert len(s.cpu_pct) == os.cpu_count(), (len(s.cpu_pct), os.cpu_count())


def _psutil_start() -> float:
    import psutil
    return psutil.Process().create_time()


def test_own_collector_cpu_moves(own):
    a = own.collect()
    end = time.perf_counter() + 0.3
    while time.perf_counter() < end:
        pass
    b = own.collect()
    rates(a, b)
    me = {p.pid: p for p in b.procs}[os.getpid()]
    assert me.cpu_pct > 5.0, me   # a shared CI runner may lend us little of a core: CPU moves


def test_own_collector_meets_the_budget(own):
    """Generous: CI runners are slow and shared; the bench gate checks the real numbers."""
    own.collect()
    t = time.perf_counter()
    snap = own.collect()
    ms = (time.perf_counter() - t) * 1000
    assert ms < 100 + 0.2 * len(snap.procs), ms


# -- the extras helper --------------------------------------------------------------------
def test_extras_inline_then_thread():
    seen = []

    def lookup(pid, key, hint):
        seen.append((pid, threading.current_thread().name))
        return (f"u{pid}", f"cmd {hint}")

    ex = Extras(lookup, budget_ms=0.0, idle_exit=0.2, first_budget_ms=0.0)   # all to the thread
    d = ex.deadline()
    assert ex.get(1, (1, 0), "a", d) is None and ex.get(2, (2, 0), "b", d) is None
    assert ex.get(1, (1, 0), "a", d) is None  # queued once
    ex.seen([(1, 0), (2, 0)])
    assert ex.wait_idle(5.0)
    assert ex.get(1, (1, 0), "a", ex.deadline()) == ("u1", "cmd a")
    assert ex.background == 2 and ex.inline == 0
    assert all(name == "py-htop-extras" for _, name in seen)
    t0 = time.monotonic()
    while ex._thread is not None and time.monotonic() - t0 < 5.0:   # idle: the thread ends
        time.sleep(0.05)
    assert ex._thread is None
    assert ex.get(5, (5, 0), "e", ex.deadline()) is None             # and comes back for work
    ex.seen([(5, 0)])
    assert ex.wait_idle(5.0) and ex.get(5, (5, 0), "e", ex.deadline()) == ("u5", "cmd e")
    ex.close()
    assert ex._thread is None


def test_extras_inline_budget_and_refusal_and_prune():
    def lookup(pid, key, hint):
        if pid == 3:
            raise PermissionError("not yours")
        return ("u", "c")

    ex = Extras(lookup, budget_ms=1000.0, thread=False, prune_every=1)
    d = ex.deadline()
    assert ex.get(1, (1, 0), None, d) == ("u", "c")
    assert ex.get(3, (3, 0), None, d) == ("?", "")    # a lookup that raises is a refusal
    assert ex.inline == 2
    ex.seen([(1, 0)])                                  # 3 is gone: pruned
    assert (3, 0) not in ex._done and (1, 0) in ex._done


def test_extras_without_thread_drains_at_seen():
    ex = Extras(lambda pid, key, hint: ("u", "c"), budget_ms=0.0, thread=False, first_budget_ms=0)
    assert ex.get(1, (1, 0), None, ex.deadline()) is None
    ex.seen([(1, 0)])
    assert ex.get(1, (1, 0), None, ex.deadline()) == ("u", "c")


# -- the parsers, on fixed input ----------------------------------------------------------
def test_windows_nice_of_base():
    assert [nice_of_base(b) for b in (4, 6, 8, 10, 13, 24)] == [19, 10, 0, -5, -10, -20]
    assert [class_of_base(b) for b in (4, 8, 9, 13, 15)] == [0x40, 0x20, 0x8000, 0x80, 0x100]


def test_macos_procargs():
    raw = struct.pack("<i", 3) + b"/bin/zsh\0\0\0\0" + b"-zsh\0-c\0echo hi\0HOME=/x\0"
    assert parse_procargs(raw) == "-zsh -c echo hi"
    assert parse_procargs(struct.pack("<i", 0) + b"/x\0\0") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="os.pread")
def test_linux_on_a_fake_proc(tmp_path, monkeypatch):
    from py_htop.collect import linux
    monkeypatch.setattr(linux, "available", lambda: True)
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("cpu  10 0 10 80 0 0 0 0 0 0\ncpu0 10 0 10 80 0 0 0 0 0 0\n"
                               "cpu1 0 0 0 100 0 0 0 0 0 0\nbtime 1700000000\nprocs_running 2\n",
                               encoding="utf-8")
    (root / "meminfo").write_text("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\n"
                                  "SwapTotal: 50 kB\nSwapFree: 20 kB\n", encoding="utf-8")
    (root / "loadavg").write_text("0.50 0.40 0.30 1/100 42\n", encoding="utf-8")
    (root / "uptime").write_text("1234.5 999.0\n", encoding="utf-8")
    (root / "net").mkdir()
    (root / "net" / "dev").write_bytes(_NET_DEV)
    (root / "self").mkdir()

    def proc(pid, name, state="S", ppid=1, utime=100, start=500, uid=1000, cmd=b"a\0b c\0"):
        d = root / str(pid)
        d.mkdir(exist_ok=True)
        rest = [state, ppid, 0, 0, 0, 0, 0, 0, 0, 0, 0, utime, 50, 0, 0, 20, -5, 3, 0, start,
                4096000, 250]
        (d / "stat").write_bytes(f"{pid} ({name}) ".encode() + " ".join(map(str, rest)).encode()
                                 + b" 0 0\n")
        (d / "status").write_bytes(b"Name:\tx\nUid:\t%d\t%d\t%d\t%d\n" % (uid, uid, uid, uid))
        (d / "cmdline").write_bytes(cmd)

    proc(1, "init", cmd=b"")                     # a kernel-thread-like: no command line
    proc(42, "we) (ird name", state="R", ppid=1)  # a name with ") (" inside
    col = linux.LinuxCollector(extras_thread=False, budget_ms=1000.0, proc=str(root))
    snap = col.collect()
    p = {q.pid: q for q in snap.procs}
    assert set(p) == {1, 42}
    w = p[42]
    assert (w.name, w.state, w.ppid, w.nice, w.priority, w.threads) == ("we) (ird name", "R", 1,
                                                                        -5, 20, 3)
    hz = os.sysconf("SC_CLK_TCK")
    assert w.cpu_time == pytest.approx(150 / hz) and w.start_time == pytest.approx(
        1700000000 + 500 / hz)
    assert w.rss == 250 * os.sysconf("SC_PAGE_SIZE") and w.vms == 4096000
    assert w.cmdline == "a b c" and p[1].cmdline == ""     # "" once looked up, never None
    s = snap.system
    assert s.cpu_pct == [20.0, 0.0] and s.load == (0.5, 0.4, 0.3) and s.running == 1  # 42 is R
    assert (s.mem_total, s.mem_used, s.swap_total, s.swap_used) == (1024000, 614400, 51200,
                                                                    30720)
    assert s.uptime == 1234.5 and s.threads == 6
    assert (s.net_rx, s.net_tx, s.net_ok) == (3000, 1000, True)
    # the next refresh: 42 used CPU (its line changed), 1 did not (its parsed line is reused)
    proc(42, "we) (ird name", state="R", ppid=1, utime=300)
    snap2 = col.collect()
    assert {q.pid: q for q in snap2.procs}[42].cpu_time == pytest.approx(350 / hz)
    # 42 ends; the pid comes back as a new process: a new start time, a new lookup
    shutil.rmtree(root / "42")                   # as /proc: the directory goes
    snap3 = col.collect()
    assert {q.pid for q in snap3.procs} == {1}
    proc(42, "new", start=900, cmd=b"new\0")
    snap4 = col.collect()
    n = {q.pid: q for q in snap4.procs}[42]
    assert (n.name, n.cmdline) == ("new", "new")
    col.close()


def test_rates_fill_cpu_pct():
    a = Snapshot([Proc(1, 0, "x", cpu_time=1.0, start_time=5.0)], SystemInfo(), 10.0)
    b = Snapshot([Proc(1, 0, "x", cpu_time=1.5, start_time=5.0),
                  Proc(2, 0, "y", cpu_time=9.0, start_time=6.0)], SystemInfo(), 11.0)
    rates(a, b)
    assert b.procs[0].cpu_pct == pytest.approx(50.0) and b.procs[1].cpu_pct == 0.0


def test_extras_first_refresh_has_a_bigger_budget():
    """The rule, on a clock of the test's own: each lookup costs 4 ms of it (a cold one, past
    the 3 ms of a usual refresh). No wall time: a shared CI runner can't make it flaky."""
    now = [0.0]

    def lookup(pid, key, hint):
        now[0] += 0.004
        return ("u", "c")

    ex = Extras(lookup, budget_ms=3.0, thread=False, first_budget_ms=25.0, clock=lambda: now[0])
    d = ex.deadline()
    got = [ex.get(i, (i, 0), None, d) for i in range(8)]
    # the first refresh: 25 ms fit 7 lookups (started at 0, 4, ... 24 ms), the 8th waits
    assert got[:7] == [("u", "c")] * 7 and got[7] is None
    ex.seen([(i, 0) for i in range(8)])               # without a thread: the 8th drains here
    d = ex.deadline()
    got = [ex.get(i, (i, 0), None, d) for i in range(10, 14)]
    # later refreshes: 3 ms fit one lookup (at 0 ms), the rest wait
    assert got[0] == ("u", "c") and got[1:] == [None, None, None]
    assert ex.inline == 8


def test_bench_check_keeps_no_user_or_command_line_text():
    """bench/collect_speed.py's result is committed as a baseline: a mismatch must not carry the
    user name or the command line (it once carried a Windows laptop's app paths)."""
    import importlib.util
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / "bench" / "collect_speed.py"
    spec = importlib.util.spec_from_file_location("collect_speed_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    start = _psutil_start()
    me = os.getpid()
    own = Snapshot([Proc(me, os.getppid(), "x", user="SECRET-USER-a1",
                         cmdline="C:\\Program Files\\SECRET-VENDOR\\app.exe --token SECRET-b2",
                         start_time=start)], SystemInfo(), 0.0)
    ref = Snapshot([Proc(me, os.getppid(), "x", user="OTHER\\SECRET-USER-c3", start_time=start)],
                   SystemInfo(), 0.0)
    res = mod.check(own, ref)
    text = json.dumps(res, ensure_ascii=False)
    assert res["both"] == 1 and res["user"] == 0 and res["cmdline"] == 0
    assert {e["field"] for e in res["examples"]} == {"user", "cmdline"}
    assert "SECRET" not in text and getpass.getuser() not in text, text
    assert all(set(e) == {"pid", "field", "own_len", "psutil_len"} for e in res["examples"])


_NET_DEV = (b"Inter-|   Receive                            |  Transmit\n"
            b" face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets"
            b" errs drop fifo colls carrier compressed\n"
            b"    lo: 5000 50 0 0 0 0 0 0 5000 50 0 0 0 0 0 0\n"
            b"  eth0: 1000 10 0 0 0 0 0 0 400 4 0 0 0 0 0 0\n"
            b"wlan0:2000 20 0 0 0 0 0 0 600 6 0 0 0 0 0 0\n")


def test_proc_net_dev_sums_all_but_loopback():
    from py_htop.collect._net import parse_proc_net_dev
    assert parse_proc_net_dev(_NET_DEV) == (3000, 1000)
    assert parse_proc_net_dev(b"") is None and parse_proc_net_dev(b"junk\nmore: x y\n") is None


def test_network_rates_from_two_snapshots():
    from py_htop.model import Snapshot, SystemInfo
    a = Snapshot([], SystemInfo(net_rx=1000, net_tx=500, net_ok=True), 10.0)
    b = Snapshot([], SystemInfo(net_rx=3000, net_tx=400, net_ok=True), 12.0)
    rates(a, b)
    assert b.system.net_rx_rate == 1000.0 and b.system.net_tx_rate == 0.0   # a counter that fell
    c = Snapshot([], SystemInfo(), 14.0)
    rates(b, c)
    assert c.system.net_rx_rate == 0.0                                       # no data: no rate


def test_network_counters_are_read_at_most_once_a_second_and_rated_by_read_time():
    """psutil's counters cost ~2.4 ms on Windows: read at most once per second; the rate divides by
    the time between reads, and a refresh that got the same read keeps the last rate (never 0)."""
    from py_htop.collect import _net, rates
    from py_htop.model import Snapshot, SystemInfo
    clock, reads = [100.0], []
    def read():
        reads.append(clock[0])
        return (int(clock[0] * 1000), int(clock[0] * 10))
    _net._last = None
    try:
        got = [_net.psutil_totals_cached(read, lambda: clock[0])]
        for step in (0.15, 0.15, 0.9):                      # 100.15 (cached), 100.3 (cached), 101.2 (read)
            clock[0] += step
            got.append(_net.psutil_totals_cached(read, lambda: clock[0]))
    finally:
        _net._last = None
    assert len(reads) == 2 and reads[0] == 100.0 and abs(reads[1] - 101.2) < 1e-9
    snaps = []
    for i, ((rx, tx), at) in enumerate(got):
        s = SystemInfo(net_rx=rx, net_tx=tx, net_ok=True, net_at=at)
        snaps.append(Snapshot(procs=[], system=s, taken=100.0 + (0.15, 0.3, 1.2)[i - 1] if i else 100.0))
    for a, b in zip(snaps, snaps[1:]):
        rates(a, b)
    assert snaps[1].system.net_rx_rate == 0.0            # nothing measured yet: the same read
    assert abs(snaps[3].system.net_rx_rate - 1000.0) < 1e-6   # 1200 bytes over the 1.2 s between reads
    assert abs(snaps[3].system.net_tx_rate - 10.0) < 1e-6


# -- per-process I/O and the network interfaces (the I/O and Network tabs) ---------------------------
def test_proc_net_dev_per_interface_keeps_loopback():
    from py_htop.collect._net import make_nics, parse_proc_net_dev_pernic
    d = parse_proc_net_dev_pernic(_NET_DEV)
    assert d == {"lo": (5000, 5000), "eth0": (1000, 400), "wlan0": (2000, 600)}
    assert parse_proc_net_dev_pernic(b"junk") is None
    nics = make_nics(d, {"eth0": (["192.0.2.7", "fe80::1"], True, 1000)})
    assert [n.name for n in nics] == ["eth0", "lo", "wlan0"]
    e = nics[0]
    assert (e.addrs, e.up, e.speed_mbps, e.rx, e.tx) == (["192.0.2.7", "fe80::1"], True, 1000, 1000, 400)
    assert nics[2].addrs == [] and nics[2].up is None and nics[2].speed_mbps is None
    assert make_nics(None, None) == [] and [n.name for n in make_nics(None, {"x": ([], True, None)})] == ["x"]


def test_nic_rates_by_name_and_a_counter_going_down():
    from py_htop.model import Nic
    a = Snapshot([], SystemInfo(nics=[Nic("eth0", rx=1000, tx=100), Nic("wlan0", rx=50, tx=50)]), 10.0)
    b = Snapshot([], SystemInfo(nics=[Nic("eth0", rx=3000, tx=50), Nic("new0", rx=9, tx=9)]), 12.0)
    rates(a, b)
    e, n = b.system.nics
    assert (e.rx_rate, e.tx_rate) == (1000.0, 0.0)       # 2000 B in 2 s; tx fell: 0, never negative
    assert (n.rx_rate, n.tx_rate) == (0.0, 0.0)          # no earlier reading: 0
    # counters read once (same net_at): the rates of the last refresh stay
    c = Snapshot([], SystemInfo(nics=[Nic("eth0", rx=3000, tx=50)], net_at=5.0), 13.0)
    a2 = Snapshot([], SystemInfo(nics=[Nic("eth0", rx=1, tx=1, rx_rate=77.0)], net_at=5.0), 11.0)
    rates(a2, c)
    assert c.system.nics[0].rx_rate == 77.0


def test_io_rates_per_process_and_unknown_stays_unknown():
    a = Snapshot([Proc(1, 0, "x", start_time=5.0, io_read=1000, io_write=0),
                  Proc(2, 0, "y", start_time=6.0, io_why="denied"),
                  Proc(3, 0, "z", start_time=7.0, io_read=500, io_write=500)], SystemInfo(), 10.0)
    b = Snapshot([Proc(1, 0, "x", start_time=5.0, io_read=5000, io_write=100),
                  Proc(2, 0, "y", start_time=6.0, io_why="denied"),
                  Proc(3, 0, "z", start_time=7.0, io_read=100, io_write=900),   # read counter fell
                  Proc(4, 0, "n", start_time=8.0, io_read=1, io_write=1)], SystemInfo(), 12.0)
    rates(a, b)
    p = {q.pid: q for q in b.procs}
    assert (p[1].io_read_rate, p[1].io_write_rate) == (2000.0, 50.0)
    assert (p[2].io_read_rate, p[2].io_write_rate) == (None, None) and p[2].io_read is None
    assert (p[3].io_read_rate, p[3].io_write_rate) == (0.0, 200.0)
    assert p[4].io_read_rate is None                     # new: no earlier reading


@pytest.mark.skipif(sys.platform == "win32", reason="os.pread")
def test_linux_io_from_proc_pid_io(tmp_path, monkeypatch):
    from py_htop.collect import linux
    monkeypatch.setattr(linux, "available", lambda: True)
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("cpu  1 0 1 8 0 0 0 0 0 0\nbtime 1700000000\n", encoding="utf-8")
    (root / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 400 kB\n", encoding="utf-8")
    (root / "loadavg").write_text("0.5 0.4 0.3 1/100 42\n", encoding="utf-8")
    (root / "uptime").write_text("1234.5 999.0\n", encoding="utf-8")
    (root / "net").mkdir()
    (root / "net" / "dev").write_bytes(_NET_DEV)

    def proc(pid, start=500, io=None, mode=0o644, utime=1):
        d = root / str(pid)
        d.mkdir(exist_ok=True)
        rest = ["S", 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, utime, 1, 0, 0, 20, 0, 1, 0, start, 4096, 25]
        (d / "stat").write_bytes(f"{pid} (p{pid}) ".encode() + " ".join(map(str, rest)).encode() + b" 0\n")
        (d / "status").write_bytes(b"Uid:\t1000\t1000\t1000\t1000\n")
        (d / "cmdline").write_bytes(b"p\0")
        if io is not None:
            f = d / "io"
            if f.exists():
                f.chmod(0o644)
            f.write_bytes(b"rchar: 99\nwchar: 98\nsyscr: 1\nsyscw: 2\nread_bytes: %d\nwrite_bytes: %d\n"
                          b"cancelled_write_bytes: 7\n" % io)
            f.chmod(mode)

    proc(10, io=(4096, 8192))
    proc(11)                                  # no io file: a kernel without I/O accounting
    proc(12, io=(1, 2), mode=0)               # another user's: the open is refused
    col = linux.LinuxCollector(extras_thread=False, budget_ms=1000.0, proc=str(root))
    p = {q.pid: q for q in col.collect().procs}
    assert (p[10].io_read, p[10].io_write, p[10].io_why) == (4096, 8192, "")   # not cancelled_write_bytes
    assert (p[11].io_read, p[11].io_write, p[11].io_why) == (None, None, "n/a")
    if os.geteuid() != 0:                     # root opens anything
        assert (p[12].io_read, p[12].io_write, p[12].io_why) == (None, None, "denied")
    proc(10, io=(5000, 8192), utime=2)        # it ran (its stat line changed): read again, from the held file
    p = {q.pid: q for q in col.collect().procs}
    assert (p[10].io_read, p[10].io_write) == (5000, 8192)
    proc(10, io=(6000, 9000), utime=2)        # asleep (the same stat line): its I/O is read every 4th refresh
    seen = [{q.pid: q for q in col.collect().procs}[10].io_read for _ in range(4)]
    assert seen[-1] == 6000 and set(seen) <= {5000, 6000} and seen.count(6000) >= 1
    assert 5000 in seen or seen[0] == 6000    # it may be this refresh's turn: either way it caught up
    # the process ends and its pid returns as a new one (another start time): its own numbers
    shutil.rmtree(root / "10")
    assert 10 not in {q.pid for q in col.collect().procs}
    proc(10, start=900, io=(7, 8))
    p = {q.pid: q for q in col.collect().procs}
    assert (p[10].io_read, p[10].io_write) == (7, 8)
    assert col._iofds[b"10"][1][1] == 900     # the held file is the new process's
    col.close()
    assert not col._iofds


def test_own_collector_gives_io_and_nics(own):
    snap = own.collect()
    own.extras.wait_idle(10.0)
    snap = own.collect()
    me = {p.pid: p for p in snap.procs}[os.getpid()]
    if own.name == "macos" or me.io_read is None:
        assert me.io_why in ("n/a", "denied")
    else:
        assert me.io_read >= 0 and me.io_write >= 0 and me.io_why == ""
    assert snap.system.nics, "this machine has at least a loopback"
    assert all(n.name and n.rx >= 0 and n.tx >= 0 for n in snap.system.nics)
