"""The thread view (H): each OS's reader on fixed input, nothing read while it is off, the rows under
their process (flat and tree), the process operations on a thread row, Y saving H."""
import os
import struct
import sys
import threading

import pytest

from py_htop import i18n
from py_htop.app import App
from py_htop.collect import rates
from py_htop.collect.fake import FakeCollector
from py_htop.model import Proc, Snapshot, SystemInfo, Thread
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, ScriptedInput
from py_htop.ui import listing, settings

_NET_DEV = (b"Inter-|   Receive\n face |bytes\n  lo: 1000 1 0 0 0 0 0 0 1000 1 0 0 0 0 0 0\n"
            b"eth0: 3000 1 0 0 0 0 0 0 1000 1 0 0 0 0 0 0\n")


@pytest.fixture(autouse=True)
def _english():
    i18n.set_lang("en")
    yield
    i18n.set_lang("en")


# -- Linux: /proc/<pid>/task/<tid>/stat ---------------------------------------------------------
def _fake_proc(tmp_path, monkeypatch):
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
    return linux, root


def _stat(pid, name, state="S", utime=0, stime=0, prio=20, nthreads=1):
    rest = [state, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, utime, stime, 0, 0, prio, 0, nthreads, 0, 500,
            4096, 25]
    return f"{pid} ({name}) ".encode() + " ".join(map(str, rest)).encode() + b" 0\n"


def _add(root, pid, nthreads, tasks=()):
    d = root / str(pid)
    d.mkdir(exist_ok=True)
    (d / "stat").write_bytes(_stat(pid, f"p{pid}", nthreads=nthreads))
    (d / "status").write_bytes(b"Uid:\t1000\t1000\t1000\t1000\n")
    (d / "cmdline").write_bytes(b"p\0")
    for tid, name, state, ut, st, prio in tasks:
        t = d / "task" / str(tid)
        t.mkdir(parents=True, exist_ok=True)
        (t / "stat").write_bytes(_stat(tid, name, state, ut, st, prio, nthreads))


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux collector needs pwd")
def test_linux_threads_from_task_stat_and_none_while_off(tmp_path, monkeypatch):
    linux, root = _fake_proc(tmp_path, monkeypatch)
    _add(root, 10, 3, [(10, "main", "S", 100, 50, 20), (11, "we) (ird", "R", 7, 3, 19),
                       (12, "io", "D", 0, 0, 25)])
    _add(root, 11, 1, [(11, "solo", "S", 1, 1, 20)])     # one thread: the process row is it
    _add(root, 12, 2)                                    # its task directory is not there
    col = linux.LinuxCollector(extras_thread=False, budget_ms=1000.0, proc=str(root))
    reads = []
    real = os.listdir

    def spy(path="."):
        reads.append(os.fsdecode(path))
        return real(path)
    monkeypatch.setattr(linux.os, "listdir", spy)
    p = {q.pid: q for q in col.collect().procs}
    assert all(q.thread_list is None for q in p.values())            # off: nothing read at all
    assert not [r for r in reads if "/task" in r]
    col.want_threads = True
    p = {q.pid: q for q in col.collect().procs}
    hz = os.sysconf("SC_CLK_TCK")
    assert [(t.tid, t.state, t.priority, t.name) for t in p[10].thread_list] == [
        (10, "S", 20, "main"), (11, "R", 19, "we) (ird"), (12, "D", 25, "io")]
    assert p[10].thread_list[0].cpu_time == pytest.approx(150 / hz)
    assert p[11].thread_list is None and p[12].thread_list is None   # one thread; no task dir
    col.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux collector needs pwd")
def test_linux_a_task_dir_we_may_not_list_is_no_rows_and_no_error(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root lists anything")
    linux, root = _fake_proc(tmp_path, monkeypatch)
    _add(root, 10, 2, [(10, "a", "S", 1, 1, 20), (11, "b", "S", 1, 1, 20)])
    (root / "10" / "task").chmod(0)
    col = linux.LinuxCollector(extras_thread=False, budget_ms=1000.0, proc=str(root))
    col.want_threads = True
    try:
        assert {q.pid: q for q in col.collect().procs}[10].thread_list is None
    finally:
        (root / "10" / "task").chmod(0o755)
        col.close()


def test_own_collector_threads_only_when_asked():
    from py_htop.collect import default_collector
    col = default_collector()
    stop = threading.Event()
    extra = [threading.Thread(target=stop.wait) for _ in range(2)]
    for t in extra:
        t.start()
    try:
        me = {p.pid: p for p in col.collect().procs}[os.getpid()]
        assert me.thread_list is None
        col.want_threads = True
        col.extras.wait_idle(10.0)
        me = {p.pid: p for p in col.collect().procs}[os.getpid()]
        assert me.threads >= 3
        if me.thread_list is not None:        # macOS/Windows own processes: always readable
            assert len(me.thread_list) >= 2 and len({t.tid for t in me.thread_list}) == len(me.thread_list)
            assert all(t.cpu_time >= 0 for t in me.thread_list)
        else:
            assert sys.platform not in ("linux", "win32")
    finally:
        stop.set()
        for t in extra:
            t.join()
        col.close()


def test_psutil_fallback_threads():
    from py_htop.collect.psutil_collector import PsutilCollector
    col = PsutilCollector()
    stop = threading.Event()
    extra = [threading.Thread(target=stop.wait) for _ in range(2)]
    for t in extra:
        t.start()
    try:
        assert {p.pid: p for p in col.collect().procs}[os.getpid()].thread_list is None
        col.want_threads = True
        me = {p.pid: p for p in col.collect().procs}[os.getpid()]
        assert me.thread_list and len(me.thread_list) >= 3
        assert all(t.state == "?" and t.name == "" for t in me.thread_list)
    finally:
        stop.set()
        for t in extra:
            t.join()
        col.close()


# -- Windows: SYSTEM_THREAD_INFORMATION in the process table ------------------------------------
def _spi_thread(kernel, user, tid, prio, state, wait):
    # KernelTime, UserTime, CreateTime, WaitTime+pad, StartAddress, UniqueProcess, UniqueThread,
    # Priority, BasePriority, ContextSwitches, ThreadState, WaitReason, pad
    return struct.pack("<qqqIxxxxQQQiiIIIxxxx", kernel, user, 0, 0, 0, 4, tid, prio, 8, 0, state,
                       wait)


def test_windows_thread_records():
    from py_htop.collect.windows import _THREAD_SIZE, read_threads, wait_word
    recs = [_spi_thread(10_000_000, 5_000_000, 904, 9, 2, 0),        # running
            _spi_thread(0, 0, 900, 8, 5, 6),                         # waiting, UserRequest
            _spi_thread(0, 0, 908, 8, 5, 5),                         # waiting, Suspended
            _spi_thread(0, 0, 912, 8, 1, 0),                         # ready
            _spi_thread(0, 0, 916, 8, 4, 0),                         # terminated
            _spi_thread(0, 0, 920, 8, 5, 999)]                       # a reason we do not know
    assert all(len(r) == _THREAD_SIZE for r in recs)
    pad = b"\xAA" * 256                                              # the process record before it
    mv = memoryview(pad + b"".join(recs)).cast("B")
    got = read_threads(mv, 256, len(recs))
    assert [(t.tid, t.state, t.wait) for t in got] == [
        (900, "S", "W:UserReq"), (904, "R", ""), (908, "T", "W:Suspended"), (912, "R", ""),
        (916, "Z", ""), (920, "S", "W:#999")]
    run = {t.tid: t for t in got}[904]
    assert run.cpu_time == pytest.approx(1.5) and run.priority == 9 and run.name == ""
    assert wait_word(13) == "W:UserReq" and wait_word(12) == "W:Suspended"


# -- macOS: struct proc_threadinfo --------------------------------------------------------------
def test_macos_thread_info_decode():
    from py_htop.collect.macos import THREADINFO_SIZE, decode_thread
    raw = struct.pack("<QQiiiiiiii64s", 3000, 1000, 5, 1, 3, 0, 0, 31, 31, 63, b"com.apple.main\0junk")
    assert len(raw) == THREADINFO_SIZE
    th = decode_thread(77, raw, 1e-6)                               # a tick of one microsecond
    assert (th.tid, th.state, th.priority, th.name) == (77, "S", 31, "com.apple.main")
    assert th.cpu_time == pytest.approx(0.004)
    assert decode_thread(1, struct.pack("<QQiiiiiiii64s", 0, 0, 0, 0, 1, 0, 0, 20, 0, 0, b""), 1.0).state == "R"


# -- the rates ----------------------------------------------------------------------------------
def test_thread_cpu_pct_by_tid_new_threads_start_at_zero():
    def snap(at, ths):
        p = Proc(5, 1, "x", start_time=9.0, threads=len(ths), cpu_time=sum(t[1] for t in ths),
                 thread_list=[Thread(tid, "S", ct) for tid, ct in ths])
        return Snapshot([p], SystemInfo(), at)
    a, b = snap(1.0, [(5, 1.0), (6, 2.0)]), snap(3.0, [(5, 2.0), (6, 2.0), (7, 9.0)])
    rates(a, b)
    assert [t.cpu_pct for t in b.procs[0].thread_list] == [50.0, 0.0, 0.0]
    c = Snapshot([Proc(5, 1, "x", start_time=9.0, thread_list=[Thread(5, "S", 1.0)])], SystemInfo(), 4.0)
    d = Snapshot([Proc(5, 1, "x", start_time=9.0, thread_list=None)], SystemInfo(), 5.0)
    rates(c, d)                                                      # not read now: nothing to fill
    assert d.procs[0].thread_list is None


# -- the view -----------------------------------------------------------------------------------
def make(n=40, size=(100, 30), ops=None):
    inp = ScriptedInput(size=size)
    app = App(FakeCollector(n=n), ops or FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    return app, inp


def press(app, inp, *keys):
    inp.push(*[Key(k) for k in keys])
    app.step()


def text(app):
    return "\n".join(app.screen.text())


def test_h_reads_threads_only_while_it_is_on():
    app, inp = make()
    assert app.collector.want_threads is False
    assert all(p.thread_list is None for p in app.snap.procs)
    press(app, inp, "H")
    assert app.state.threads and app.collector.want_threads is True
    assert any(p.thread_list for p in app.snap.procs)       # read at once, not at the next refresh
    press(app, inp, "H")
    app._collect()
    assert app.collector.want_threads is False
    assert all(p.thread_list is None for p in app.snap.procs)
    assert not any(isinstance(r, listing.ThreadRow) for r in app.visible)


def test_flat_thread_rows_sit_right_under_their_process():
    app, inp = make()
    press(app, inp, "N", "H")
    rows = app.visible
    i = next(k for k, r in enumerate(rows) if getattr(r, "pid", 0) == 3 and not isinstance(r, listing.ThreadRow))
    assert rows[i].pid == 3
    under = rows[i + 1:i + 4]
    assert all(isinstance(r, listing.ThreadRow) and r.pid == 3 for r in under)
    assert [r.thread.tid for r in under] == [300, 301, 302]
    assert not isinstance(rows[i + 4], listing.ThreadRow)
    shown = app.screen.text()
    line = next(l for l in shown if l.lstrip().startswith("301 "))
    assert line.split()[:4] == ["301", "21", "S", "0.0"] and "worker-1" in line
    assert "W:UserReq" in next(l for l in shown if l.lstrip().startswith("302 "))


def test_tree_thread_rows_are_indented_under_their_process_and_folded_with_it():
    app, inp = make()
    press(app, inp, "t", "H")
    rows = app.visible
    i = next(k for k, r in enumerate(rows) if not isinstance(r, listing.ThreadRow) and r.pid == 3)
    t0 = rows[i + 1]
    assert isinstance(t0, listing.ThreadRow) and t0.prefix.startswith("│")   # process 3 has children
    assert not isinstance(rows[i + 4], listing.ThreadRow)
    # fold the process: its threads and its children go
    press(app, inp, *["down"] * i, "-")
    assert not any(isinstance(r, listing.ThreadRow) and r.pid == 3 for r in app.visible)


def test_operations_on_a_thread_row_act_on_its_process_and_the_footer_says_so():
    ops = FakeOps()
    app, inp = make(ops=ops)
    press(app, inp, "N", "H")
    i = next(k for k, r in enumerate(app.visible) if isinstance(r, listing.ThreadRow) and r.pid == 3)
    press(app, inp, *["down"] * i)
    assert isinstance(app.visible[app.state.selected], listing.ThreadRow)
    assert i18n.t("foot.thread_proc", pid=3) in text(app)
    press(app, inp, "f7")
    press(app, inp, "k", "down", "enter")
    press(app, inp, "a")
    press(app, inp, "enter")
    assert [(e[0], e[1]) for e in ops.log] == [("nice", 3), ("send", 3), ("affinity", 3)]
    assert all(e[1] != 300 for e in ops.log)                # never the thread id
    assert app.state_dict()["selected_pid"] == 3


def test_a_process_whose_threads_are_not_readable_says_so():
    app, inp = make()
    press(app, inp, "N", "H")
    i = next(k for k, r in enumerate(app.visible) if getattr(r, "pid", 0) == 18)   # fake i=17: refused
    press(app, inp, *["down"] * i)
    assert app.visible[app.state.selected].thread_list is None
    assert i18n.t("foot.thread_na") in text(app)


def test_h_on_the_io_tab_points_to_the_processes_tab_and_io_is_unchanged():
    app, inp = make()
    press(app, inp, "tab", "H")
    assert not app.state.threads and app.state.message == i18n.t("msg.threads_tab")
    press(app, inp, "tab")
    assert app.state.tab == "conns"
    press(app, inp, "H")                                     # the Network (sockets) tab: its keys note
    assert not app.state.threads and app.state.message == i18n.t("msg.not_here_conns")
    press(app, inp, "tab")
    assert app.state.tab == "network"
    press(app, inp, "H")                                     # the Adapters tab: its keys note, as before
    assert not app.state.threads and app.state.message == i18n.t("msg.not_here")
    press(app, inp, "tab", "H")                              # back on the Processes tab
    assert app.state.threads
    before = [r.pid for r in app.visible]
    press(app, inp, "tab")                                   # the I/O tab: no thread rows, no reading
    assert app.state.tab == "io" and not any(isinstance(r, listing.ThreadRow) for r in app.visible)
    app._collect()
    assert app.collector.want_threads is False
    press(app, inp, "tab", "tab", "tab")                     # sockets, adapters, then processes again
    assert app.state.tab == "processes" and any(p.thread_list for p in app.snap.procs)
    assert before


def test_search_skips_thread_rows_and_help_lists_h():
    app, inp = make()
    press(app, inp, "N", "H", "/")
    for ch in "worker-1":
        press(app, inp, ch)
    assert not isinstance(app.visible[app.state.selected], listing.ThreadRow)
    press(app, inp, "esc", "f1")
    assert "show or hide user threads" in text(app)


def test_y_saves_h_and_the_settings_bring_it_back(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_HTOP_CONFIG", str(tmp_path / "cfg" / "settings.toml"))
    app, inp = make()
    press(app, inp, "H", "Y")
    assert settings.load()["threads"] is True
    again, _ = make()
    again.load_settings()
    assert again.state.threads is True
    press(app, inp, "H", "Y")
    assert settings.load()["threads"] is False


def test_h_pressed_twice_leaves_the_list_as_it_was():
    app, inp = make()
    press(app, inp, "H", "H")
    assert not app.state.threads and len(app.visible) == len(app.snap.procs)
    assert not any(isinstance(r, listing.ThreadRow) for r in app.visible)
    assert i18n.t("foot.thread_proc", pid=3) not in text(app)


def test_the_pid_column_widens_for_a_long_thread_id_and_never_cuts_it():
    from py_htop.ui.columns import pid_width
    p = Proc(5, 1, "x", threads=2, thread_list=[Thread(8519606944, "S", 0.0), Thread(7, "S", 0.0)])
    assert pid_width([p]) < 10 and pid_width([p], threads=True) == 10
    app, inp = make()
    for q in app.snap.procs:
        if q.thread_list:
            q.thread_list[0].tid = 8519606944
    press(app, inp, "H")                       # the next collection brings its own (short) ids
    app.snap.procs[2].thread_list = [Thread(8519606944, "S", 0.0, 20, "t")]
    app.state.paused = True
    press(app, inp, "N")
    assert app.pid_cells >= 10 and "8519606944" in text(app)
