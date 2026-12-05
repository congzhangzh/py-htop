"""The app and its UI, headless: the screen as text, the keys and the mouse, the menus, every
refusal in the footer, the tree, the loop that never spins."""
import io
import re

import pytest

from py_htop import i18n
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.model import Proc, Snapshot, SystemInfo
from py_htop.ops import FakeOps, Reason, Result
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, Mouse, Resize, ScriptedInput
from py_htop.term.text import width
from py_htop.ui import columns, listing


@pytest.fixture(autouse=True)
def _english():
    i18n.set_lang("en")
    yield
    i18n.set_lang("en")


def make(n=50, size=(100, 30), ops=None, collector=None):
    inp = ScriptedInput(size=size)
    app = App(collector or FakeCollector(n=n), ops or FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    return app, inp


def press(app, inp, *keys):
    inp.push(*[Key(k) if isinstance(k, str) else k for k in keys])
    app.step()


def text(app):
    return "\n".join(app.screen.text())


class OneShot:
    """A collector with fixed processes, for exact checks."""
    name = "oneshot"

    def __init__(self, procs, system=None):
        self.procs, self.system = procs, system or SystemInfo(cpu_pct=[10.0, 20.0],
                                                               mem_total=8 << 30)

    def collect(self):
        return Snapshot([Proc(**vars_(p)) for p in self.procs], self.system, 1.0, 0.1, self.name)

    def close(self):
        pass


def vars_(p):
    return {f: getattr(p, f) for f in p.__slots__}


# -- the screen ------------------------------------------------------------------------------
def test_header_meters_and_list_columns():
    app, _ = make()
    rows = app.screen.text()
    assert rows[0].lstrip().startswith("0[") and "4[" in rows[0]    # two columns of cores
    body = text(app)
    for word in ("Mem[", "Swp[", "Tasks: 50", "Load average: 0.42", "Uptime: 1 day"):
        assert word in body
    head = rows[app.layout["head_y"]]
    for col in ("PID", "USER", "PRI", "NI", "VIRT", "RES", "S", "CPU%", "MEM%", "TIME+", "Command"):
        assert col in head
    fbar = rows[app.layout["fkeys_y"]]
    assert "F1Help" in fbar and "F10Quit" in fbar


def test_every_row_is_exactly_the_screen_wide_with_cjk_and_emoji():
    app, _ = make(n=60)
    for r in app.screen.text():
        assert width(r) == app.screen.cols


def test_no_load_average_where_the_os_has_none():
    sysi = SystemInfo(cpu_pct=[5.0], mem_total=1 << 30, load=None, uptime=59)
    app, _ = make(collector=OneShot([Proc(1, 0, "init", user="root")], sysi))
    assert "Load average" not in text(app) and "Uptime: 00:00:59" in text(app)


def test_pending_user_and_command_and_denied_numbers():
    procs = [Proc(1, 0, "init", user=None, cmdline=None, rss=5 << 20),
             Proc(2, 1, "secret", user="other", cmdline="/x", rss=7 << 20, denied=True)]
    app, inp = make(collector=OneShot(procs))
    press(app, inp, "N")
    y = app.layout["list_y"]
    r1, r2 = app.screen.text()[y], app.screen.text()[y + 1]
    assert "…" in r1 and "init" in r1                      # pending user and command line
    assert r2.split()[4:6] == ["-", "-"] and "/x" in r2    # VIRT RES refused: "-", not 0


def test_formats_as_htop():
    assert columns.mem(5 << 20) == "5120" and columns.mem(200 << 20) == "200M"
    assert columns.mem(int(12.3 * (1 << 30))) == "12.3G"
    assert columns.time_plus(61.5) == "1:01.50" and columns.time_plus(3 * 3600 + 5) == "3h00:05"
    assert columns.time_plus(150 * 3600) == "150h"
    assert columns.pct(12.34) == "12.3" and columns.pct(250.0) == "250"
    assert columns.short_user("NT AUTHORITY\\SYSTEM") == "SYSTEM" and columns.short_user(None) == ""
    from py_htop.ui.view import human
    assert human(0) == "0K" and human(5.71 * (1 << 30)) == "5.71G"


# -- keys ------------------------------------------------------------------------------------
def test_move_tag_and_untag():
    app, inp = make()
    press(app, inp, "N", "down", "down", "space", "space")
    assert app.state.tagged == {3, 4} and app.state_dict()["selected_pid"] == 5
    press(app, inp, "end")
    assert app.state_dict()["selected_pid"] == 50
    press(app, inp, "home", "U")
    assert app.state_dict()["selected_pid"] == 1 and not app.state.tagged


def test_the_bar_stays_on_its_row_and_follows_only_on_f():
    app, inp = make()
    press(app, inp, "N", "down", "down")
    assert app.state_dict()["selected_pid"] == 3
    press(app, inp, "I")                                   # htop: a re-sort keeps the row
    assert app.state_dict()["selected_pid"] == 48 and app.state.selected == 2
    press(app, inp, "P", "home", "down")                   # by CPU: the bar stays on row 1
    row = app.state.selected
    for _ in range(3):
        app.step()                                         # new snapshots, the list moves
        assert app.state.selected == row
    pid = app.state_dict()["selected_pid"]
    press(app, inp, "F")                                   # F: follow that process
    for _ in range(5):
        app.step()
        assert app.state_dict()["selected_pid"] == pid
    press(app, inp, "down")                                # moving ends the follow
    assert app.state.follow is None


def test_menu_acts_on_the_targets_it_opened_with():
    ops = FakeOps()
    app, inp = make(ops=ops)
    press(app, inp, "P", "home", "k")                       # opened on the top row's process
    pid = app.menu_targets[0]
    for _ in range(4):
        app.step()                                         # the list re-sorts meanwhile
    press(app, inp, "enter")
    assert ops.log[-1][:2] == ("send", pid)


def test_unbound_ctrl_keys_do_nothing():
    app, inp = make()
    press(app, inp, "N", Key("space", ctrl=True), Key("q", ctrl=True), Key("n", ctrl=True))
    assert not app.state.tagged and not app.state.quit and app.state.selected == 1


def test_sort_keys():
    app, inp = make()
    press(app, inp, "M")
    rss = [p.rss for p in app.visible]
    assert rss == sorted(rss, reverse=True)
    press(app, inp, "T")
    t = [p.cpu_time for p in app.visible]
    assert t == sorted(t, reverse=True)


def test_sort_menu():
    app, inp = make()
    press(app, inp, "f6")
    assert app.state.mode == "sort" and "Sort by" in text(app)
    press(app, inp, "home", "down", "enter")                # USER
    assert app.state.sort == "user" and app.state.mode == "list"


def test_search_jumps_and_f3_finds_the_next():
    app, inp = make()
    press(app, inp, "N", "f3", *"nginx")
    assert app.visible[app.state.selected].name == "nginx"
    first = app.state_dict()["selected_pid"]
    press(app, inp, "f3")
    assert app.state_dict()["selected_pid"] > first
    press(app, inp, "enter")
    assert app.state.mode == "list"
    press(app, inp, "f3", *"zzz")
    assert "No process matches" in app.state.message


def test_filter_and_escape_clears_it():
    app, inp = make()
    press(app, inp, "f4", *"bash")
    assert app.visible and all("bash" in p.name for p in app.visible)
    press(app, inp, "enter")
    assert app.state.filter == "bash" and "[filter: bash]" in app.screen.text()[app.layout["fkeys_y"]]
    press(app, inp, "f4", "esc")
    assert app.state.filter == "" and len(app.visible) == 50


def test_user_menu():
    app, inp = make()
    press(app, inp, "u")
    assert app.menu_items[0] is None and "bob" in app.menu_items
    i = app.menu_items.index("bob")
    press(app, inp, *["down"] * i, "enter")
    assert {p.user for p in app.visible} == {"bob"}


def test_tree_prefixes_and_fold():
    procs = [Proc(1, 0, "init", user="r", cmdline="init"), Proc(2, 1, "a", user="r", cmdline="a"),
             Proc(3, 1, "b", user="r", cmdline="b"), Proc(4, 2, "c", user="r", cmdline="c")]
    vis, pre = listing.visible(procs, "pid", False, tree=True)
    assert [p.pid for p in vis] == [1, 2, 4, 3]
    assert pre == {1: "", 2: "├─ ", 4: "│  └─ ", 3: "└─ "}
    vis, pre = listing.visible(procs, "pid", False, tree=True, folded={2})
    assert [p.pid for p in vis] == [1, 2, 3] and pre[2] == "├+ "
    # a ppid cycle is still shown
    cyc = [Proc(5, 6, "x"), Proc(6, 5, "y")]
    assert {p.pid for p in listing.visible(cyc, "pid", False, tree=True)[0]} == {5, 6}


def test_tree_keys():
    app, inp = make()
    press(app, inp, "t", "N")
    assert app.state.tree and "├─" in text(app)
    n = len(app.visible)
    press(app, inp, "home", "-")
    assert len(app.visible) == 1
    press(app, inp, "+")
    assert len(app.visible) == n


# -- operations: every refusal shows -----------------------------------------------------------
def test_signal_menu_sends_to_the_tagged_and_reports_refusals():
    ops = FakeOps()
    app, inp = make(ops=ops)
    press(app, inp, "N", *["down"] * 5, "space", "space")  # tag 6 and 7 (7 is refused)
    press(app, inp, "k")
    assert app.state.mode == "signal" and "Send signal" in text(app)
    press(app, inp, "down", "enter")                       # KILL
    assert [e[:3] for e in ops.log] == [("send", 6, 9), ("send", 7, 9)]
    assert app.state.message == (i18n.t(Reason.OTHER_USER) + " "
                                 + i18n.t("ops.n_refused", n=1, total=2))
    assert app.state.message in app.screen.text()[app.layout["fkeys_y"]]


def test_end_tree_goes_through_ops_end_tree():
    class WinOps(FakeOps):
        def signals(self):
            from py_htop.ops import Signal
            return [Signal("win.end", 0), Signal("win.end_tree", -1)]
    ops = WinOps()
    app, inp = make(ops=ops)
    press(app, inp, "N", "f9", "down", "enter")
    assert ops.log == [("end_tree", 1, None)]


def test_nice_is_relative_to_the_current_value():
    ops = FakeOps()
    app, inp = make(ops=ops)
    press(app, inp, "N", "f7", "f8")
    nice = app.visible[0].nice                             # pid 1's nice is -2
    assert ops.log == [("nice", 1, nice - 1), ("nice", 1, nice + 1)]


def test_nice_on_a_vanished_process_says_so():
    app, inp = make()
    press(app, inp, "N", "space")
    app.snap.procs = [p for p in app.snap.procs if p.pid != 1]
    app.visible = [p for p in app.visible if p.pid != 1]
    inp.push(Key("f8"))
    for ev in inp.read(0):
        app.handle(ev)
    assert app.state.message == i18n.t(Reason.GONE)


def test_affinity_menu():
    ops = FakeOps()
    app, inp = make(ops=ops)
    press(app, inp, "N", "a")
    assert app.state.mode == "affinity" and app.affinity[:4] == [True] * 4
    press(app, inp, "space", "enter")                       # drop CPU 0
    assert ops.log[-1] == ("affinity", 1, (1, 2, 3))


def test_affinity_refused_reading_is_reported():
    class NoAff(FakeOps):
        def get_affinity(self, pid):
            return Result(pid, False, Reason.UNSUPPORTED)
    app, inp = make(ops=NoAff())
    press(app, inp, "a")
    assert app.state.mode == "list" and app.state.message == i18n.t(Reason.UNSUPPORTED)


# -- mouse -------------------------------------------------------------------------------------
def test_click_selects_a_row_and_a_header_sorts():
    app, inp = make()
    press(app, inp, "N")
    y = app.layout["list_y"]
    press(app, inp, Mouse(10, y + 4, "press"))
    assert app.state_dict()["selected_pid"] == 5
    x = next(x0 for x0, _, k in app.layout["cols"] if k == "mem")
    press(app, inp, Mouse(x + 1, app.layout["head_y"], "press"))
    assert app.state.sort == "mem" and app.state.reverse
    press(app, inp, Mouse(x + 1, app.layout["head_y"], "press"))
    assert app.state.sort == "mem" and not app.state.reverse


def test_wheel_and_the_fkey_bar():
    app, inp = make()
    press(app, inp, "N", Mouse(5, 15, "wheel_down"))
    assert app.state.selected == 3
    x = next(x0 for x0, _, k in app.layout["fkeys"] if k == "f5")
    press(app, inp, Mouse(x, app.layout["fkeys_y"], "press"))
    assert app.state.tree


def test_click_in_a_menu_chooses():
    app, inp = make()
    press(app, inp, "f6")
    mx, my, mw, first = app.layout["menu"]
    press(app, inp, Mouse(2, my + 0, "press"))             # the first entry: PID
    assert app.state.sort == "pid" and app.state.mode == "list"


# -- help, overlay, resize, the loop ----------------------------------------------------------
def test_help_and_overlay_and_quit():
    app, inp = make()
    press(app, inp, "f1")
    assert "keys and mouse" in text(app)
    press(app, inp, "x")
    assert app.state.mode == "list"
    press(app, inp, "f12")
    assert "own cpu" in text(app)
    press(app, inp, "D", "q")
    assert not app.state.overlay and app.state.quit


def test_resize():
    app, inp = make()
    press(app, inp, Resize(60, 15))
    assert len(app.screen.text()) == 15 and all(width(r) == 60 for r in app.screen.text())


def test_tiny_screens_never_crash():
    for size in ((1, 1), (10, 3), (20, 7), (40, 10)):
        app, inp = make(size=size)
        press(app, inp, "f6", "esc", "f9", "esc", "f1", "x", "f3", "a", "esc")


def test_step_draws_only_when_something_changed():
    inp = ScriptedInput(size=(80, 24))
    app = App(FakeCollector(n=10), FakeOps(), inp, None, PLAIN, interval=60.0)
    assert app.step() is True                              # the first frame
    assert app.step() is False                             # nothing new: no frame
    inp.push(Key("down"))
    assert app.step() is True


def test_run_waits_on_input_and_restores_the_terminal():
    class Blocking(ScriptedInput):
        def __init__(self):
            super().__init__(size=(80, 24))
            self.timeouts = []

        def read(self, timeout):
            self.timeouts.append(timeout)
            if len(self.timeouts) == 3:
                return [Key("q")]
            return []

    class Rec:
        def __init__(self):
            self.calls = []

        def start(self):
            self.calls.append("start")

        def present(self, screen):
            self.calls.append("present")
            return 0

        def stop(self):
            self.calls.append("stop")

    inp, ren = Blocking(), Rec()
    app = App(FakeCollector(n=10), FakeOps(), inp, ren, PLAIN, interval=5.0)
    app.run()
    assert ren.calls[0] == "start" and ren.calls[-1] == "stop"
    assert all(t > 4.0 for t in inp.timeouts[1:])           # waits for the next collection


def test_run_restores_the_terminal_on_a_crash():
    class Boom(ScriptedInput):
        def read(self, timeout):
            raise KeyboardInterrupt

    stops = []

    class Rec:
        def start(self): pass
        def present(self, s): return 0
        def stop(self): stops.append(1)

    app = App(FakeCollector(n=5), FakeOps(), Boom(size=(80, 24)), Rec(), PLAIN)
    with pytest.raises(KeyboardInterrupt):
        app.run()
    assert stops == [1]


def test_screen_flag_with_debug(capsys):
    from py_htop import main
    assert main(["--screen", "100x30", "--fake", "--debug"]) == 0
    assert "own cpu" in capsys.readouterr().out


def test_interactive_needs_a_terminal(capsys, monkeypatch):
    from py_htop import main
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["--fake"]) == 2
    assert "py-htop:" in capsys.readouterr().err


def test_keys_from_outside_the_input_draw_a_frame():
    inp = ScriptedInput(size=(80, 24))
    app = App(FakeCollector(n=10), FakeOps(), inp, None, PLAIN, interval=60.0)
    app.step()
    frames = app.timings.frames
    app.handle(Key("down"))                                # as the IPC does
    assert app.step() is True and app.timings.frames == frames + 1


def test_run_polls_the_ipc_server_and_stops_on_its_q():
    class Server:
        def __init__(self, app):
            self.app, self.polls = app, 0

        def poll(self):
            self.polls += 1
            if self.polls == 5:
                self.app.handle(Key("q"))
            return 0

    class Slow(ScriptedInput):
        def read(self, timeout):
            assert timeout <= 0.1                          # requests are answered within 0.1 s
            return []

    app = App(FakeCollector(n=10), FakeOps(), Slow(size=(80, 24)), None, PLAIN, interval=5.0)
    srv = Server(app)
    app.run(srv)
    assert app.state.quit and srv.polls == 6               # and once more for the last answer


@pytest.mark.parametrize("cores", [1, 4, 8, 28, 64, 128, 256])
@pytest.mark.parametrize("size", [(100, 14), (80, 24), (60, 10), (120, 40), (200, 50)])
def test_meters_fit_any_core_count_and_size(cores, size):
    sysi = SystemInfo(cpu_pct=[(i * 7) % 100 + 0.5 for i in range(cores)], mem_total=16 << 30,
                      mem_used=4 << 30, load=(1.0, 2.0, 3.0), uptime=99)
    app, _ = make(size=size, collector=OneShot([Proc(1, 0, "init", user="r")], sysi))
    rows = app.screen.text()
    assert all(width(r) == size[0] for r in rows)
    assert app.layout["head_y"] <= size[1] // 2 + 2                # the list keeps its room
    assert app.layout["list_rows"] >= 2 and rows[app.layout["fkeys_y"]].startswith("F1")   # the tab bar takes a row
    meters = "\n".join(rows[:app.layout["head_y"]])
    assert "Mem[" in meters and "Uptime" in meters
    for line in rows[:app.layout["head_y"]]:                      # no number cut in a bar
        assert not re.search(r"\[\|*\d{1,3}\]", line), line


@pytest.mark.parametrize("argv", [
    [], ["--fake"], ["--screen"], ["--screen", "80x20"], ["--screen=90x10", "--fake"],
    ["--screen", "--fake"], ["--lang", "zh", "-d", "10"], ["-d5", "--debug"], ["--delay=7"],
    ["--collector", "psutil", "--ipc"], ["--version"], ["--once", "--lang=fr"],
])
def test_the_fast_parser_agrees_with_argparse(argv):
    from py_htop import _argparse, _fast
    fast = _fast(argv)
    assert fast is not None and vars(fast) == vars(_argparse().parse_args(argv))


@pytest.mark.parametrize("argv", [["-h"], ["--nope"], ["-d", "x"], ["--lang"], ["--fake=1"]])
def test_the_rest_goes_to_argparse(argv):
    from py_htop import _fast
    assert _fast(argv) is None


def test_screen_to_a_gbk_pipe_never_fails():
    import subprocess
    import sys
    env = dict(__import__("os").environ, PYTHONIOENCODING="gbk", PYTHONUTF8="0")
    r = subprocess.run([sys.executable, "-m", "py_htop", "--screen", "100x30", "--fake"],
                       capture_output=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "🐍".encode("utf-8") in r.stdout                  # UTF-8, whatever the code page


def test_pid_column_never_cuts_a_pid():
    from py_htop.ui import columns
    procs = [Proc(4194303, 1, "big", user="u", cmdline="big"),       # Linux's largest
             Proc(123456789, 1, "win", user="u", cmdline="win"),     # Windows pids can be wider
             Proc(1, 0, "init", user="r", cmdline="init")]
    app, inp = make(collector=OneShot(procs))
    press(app, inp, "N")
    y = app.layout["list_y"]
    rows = app.screen.text()
    assert rows[y].split()[0] == "1"
    assert rows[y + 1].split()[0] == "4194303" and rows[y + 2].split()[0] == "123456789"
    head = rows[app.layout["head_y"]]
    assert head.index("USER") == rows[y + 2].index("u ") == rows[y].index("r ")   # aligned
    assert columns.pid_width([]) >= columns.os_pid_digits() >= 5


def test_pid_width_follows_pid_max(monkeypatch):
    from py_htop.ui import columns
    monkeypatch.setattr(columns, "_os_pid_digits", None)
    import sys
    if sys.platform.startswith("linux"):
        with open("/proc/sys/kernel/pid_max", encoding="utf-8") as f:
            assert columns.os_pid_digits() == len(str(int(f.read()) - 1))


# -- horizontal scroll (htop's Panel scrollH: the whole row and the header, nothing pinned) ---
LONG = "/usr/bin/python3 -m worker " + " ".join(f"--opt{i}=v{i}" for i in range(40))


def _scroll_app(size=(80, 20), cmd=LONG):
    procs = [Proc(1, 0, "init", user="root", cmdline="init"),
             Proc(2, 1, "worker", user="root", cmdline=cmd)]
    return make(collector=OneShot(procs), size=size)


def _rows(app):
    y = app.layout["list_y"]
    return app.screen.text()[y:y + len(app.visible)]


def _line_at(app, pid):
    return _rows(app)[[p.pid for p in app.visible].index(pid)]


def test_left_right_scroll_the_whole_row_and_header_by_5(monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    app, inp = _scroll_app()
    before = _line_at(app, 2)
    head0 = app.screen.text()[app.layout["head_y"]]
    full = before.rstrip()
    press(app, inp, "right")
    assert app.state.hscroll == 5
    assert _line_at(app, 2).startswith(full[5:])                 # the PID column went too
    assert app.screen.text()[app.layout["head_y"]].startswith(head0[5:].rstrip())
    press(app, inp, Key("f", ctrl=True))                          # Emacs right, as htop
    assert app.state.hscroll == 10
    press(app, inp, "left", "left", "left")                       # never below 0
    assert app.state.hscroll == 0
    assert _line_at(app, 2) == before
    press(app, inp, "right", Key("b", ctrl=True))                 # Emacs left
    assert app.state.hscroll == 0


def test_linux_console_scrolls_20(monkeypatch):
    monkeypatch.setenv("TERM", "linux")
    app, inp = _scroll_app()
    press(app, inp, "right")
    assert app.state.hscroll == 20


def test_ctrl_e_shows_the_selected_rows_end_and_ctrl_a_goes_back(monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    app, inp = _scroll_app()
    app.state.selected = [p.pid for p in app.visible].index(2)
    press(app, inp, Key("e", ctrl=True))
    line = _line_at(app, 2)
    assert line.endswith(LONG[-20:]) and app.state.mode == "list"   # not the affinity menu
    assert app.state.hscroll == app.layout["cmd_x"] + width(LONG) - app.screen.cols > 0
    press(app, inp, Key("a", ctrl=True))
    assert app.state.hscroll == 0 and app.state.mode == "list"
    press(app, inp, "$")
    assert _line_at(app, 2).endswith(LONG[-20:])
    press(app, inp, "^")
    assert app.state.hscroll == 0
    app.state.selected = [p.pid for p in app.visible].index(1)   # a short row: nothing to show
    press(app, inp, "$")
    assert app.state.hscroll == 0


def test_right_has_no_end_as_htop():
    app, inp = _scroll_app(size=(60, 20), cmd="short")
    press(app, inp, *["right"] * 40)
    assert app.state.hscroll == 200
    assert all(r.strip() == "" for r in _rows(app))
    assert app.state_dict()["hscroll"] == 200                     # the IPC's state shows it


def test_a_header_click_sorts_by_the_column_under_the_mouse_when_scrolled():
    app, inp = _scroll_app(size=(80, 20))
    press(app, inp, *["right"] * 6)                               # 30 cells: PID.. off screen
    spans = app.layout["cols"]
    assert spans[0][0] == 0 and all(x0 < x1 for x0, x1, _ in spans)
    x0, x1, key = next(s for s in spans if s[2] == "time")
    press(app, inp, Mouse(x0 + 1, app.layout["head_y"], "press"))
    assert app.state.sort == "time"


def test_a_wide_character_cut_by_the_left_edge_is_a_space_and_nothing_shifts():
    cmd = "进程" * 60
    app, inp = _scroll_app(size=(70, 20), cmd=cmd)
    full = _line_at(app, 2)
    start = full.index("进")
    app.state.hscroll = start + 1                                 # inside the first 进
    press(app, inp, Key("x", ctrl=True))                          # an unbound key: just redraw
    line = _line_at(app, 2)
    assert width(line) == app.screen.cols
    assert line.startswith(" 程进程")


def test_ctrl_e_follows_a_move_in_the_same_read():
    app, inp = _scroll_app()
    i = [p.pid for p in app.visible].index(2)
    app.state.selected = 1 - i                                    # on init, the short row
    app.step()
    press(app, inp, "down" if i == 1 else "up", Key("e", ctrl=True))   # one read, two keys
    assert _line_at(app, 2).endswith(LONG[-20:])


def test_scrolling_back_to_0_draws_exactly_the_unscrolled_screen():
    app, inp = _scroll_app()
    first = app.screen.text()
    press(app, inp, "right", "right", "$", "^")
    assert app.screen.text() == first


def test_network_meter_drawn_and_not_drawn():
    from py_htop.ui.view import rate
    assert rate(0) == "0 B/s" and rate(1.23 * 1048576) == "1.23 MiB/s"
    assert rate(45.6 * 1024) == "45.6 KiB/s"
    sysi = SystemInfo(cpu_pct=[5.0], mem_total=1 << 30, uptime=59, net_ok=True,
                      net_rx_rate=1.23 * 1048576, net_tx_rate=45.6 * 1024)
    app, _ = make(collector=OneShot([Proc(1, 0, "init", user="root")], sysi))
    assert "Network: rx: 1.23 MiB/s  tx: 45.6 KiB/s" in text(app)
    sysi = SystemInfo(cpu_pct=[5.0], mem_total=1 << 30, uptime=59)
    app, _ = make(collector=OneShot([Proc(1, 0, "init", user="root")], sysi))
    assert "Network:" not in text(app)


# -- the GPU meters and the GPU% column -------------------------------------------------------
def _gpu_app(gpus, size, procs=None, st_columns=None):
    from py_htop.model import Gpu  # noqa: F401
    sysi = SystemInfo(cpu_pct=[10.0, 20.0, 30.0, 40.0], mem_total=8 << 30, mem_used=1 << 30,
                      uptime=59, gpus=gpus)
    app, inp = make(size=size, collector=OneShot(
        procs or [Proc(1, 0, "init", user="root"), Proc(2, 1, "x", user="me")], sysi))
    return app, inp


def _gpus():
    from py_htop.model import Gpu
    return [Gpu("NVIDIA GeForce RTX 5070", "nvidia", 23.5, int(1.2 * (1 << 30)), 8 << 30),
            Gpu("AMD Radeon(TM) 610M Graphics", "amd", None, None, None)]


def test_gpu_names_are_shortened():
    from py_htop.ui.view import short_gpu
    assert short_gpu("NVIDIA GeForce RTX 5070", "nvidia") == "NVIDIA RTX 5070"
    assert short_gpu("AMD Radeon(TM) 610M Graphics", "amd") == "AMD 610M"
    assert short_gpu("Intel(R) HD Graphics 500", "intel") == "Intel HD 500"
    assert short_gpu("Apple M5", "apple") == "Apple M5"
    assert short_gpu("Quadro P400", "nvidia") == "NVIDIA Quadro P400"
    assert short_gpu("Mystery", "other") == "Mystery"


def test_gpu_meters_wide_in_columns_three_and_four():
    app, _ = _gpu_app(_gpus(), (200, 40))
    rows = app.screen.text()
    assert rows[0].index("NVIDIA RTX 5070") >= 100                        # the title, column 3
    assert rows[1].index("GPU0[") >= 100 and "23.5%" in rows[1]
    assert rows[2].index("VRAM[") >= 100 and "1.20G/8.00G" in rows[2]
    c4 = rows[0].index("AMD 610M")
    assert c4 > rows[1].index("GPU0[") + 40                                # its own column 4
    assert rows[1].index("GPU1[") == c4 and "N/A" in rows[1][c4:]          # unknown use
    assert "NVIDIA" not in rows[1] and "AMD" not in rows[1]                # no name on the bar rows
    assert not any("VRAM" in r[c4:] for r in rows[:6])                     # no memory known: no row
    assert rows[0].lstrip().startswith("0[") and "Mem[" in text(app)        # CPU keeps the left
    assert all(width(r) == 200 for r in rows)


def test_gpu_meters_narrow_under_the_cpu_bars():
    app, _ = _gpu_app(_gpus(), (100, 40))
    rows = app.screen.text()
    swp = next(i for i, r in enumerate(rows) if r.startswith("Swp["))
    assert "NVIDIA RTX 5070[" in rows[swp + 1] and "23.5%" in rows[swp + 1]   # one line, name as label
    assert "AMD 610M[" in rows[swp + 2] and "N/A" in rows[swp + 2]
    assert "VRAM" not in "".join(rows[swp + 1:swp + 3]) and "Uptime" in text(app)
    assert "GPU1[" not in rows[0]


def test_no_gpu_header_is_what_it_was():
    for size in ((200, 40), (100, 40)):
        app, _ = _gpu_app([], size)
        body = text(app)
        assert "GPU" not in body and "VRAM" not in body
        assert app.layout["tab_y"] == 5 and app.layout["head_y"] == 6   # the header as before, then the tab bar


def test_gpu_column_shown_only_when_there_are_gpus_and_a_gpu_pct():
    both = [Proc(1, 0, "init", user="root", gpu_pct=12.34), Proc(2, 1, "x", user="me")]
    app, _ = _gpu_app(_gpus(), (100, 30), both)
    body = app.screen.text()
    head = body[app.layout["head_y"]]
    assert "GPU%" in head
    col = head.index("GPU%")
    y = app.layout["list_y"]
    cells = {r.split()[0]: r[col:col + 4] for r in body[y:] if r.strip()}
    assert cells["1"] == "12.3" and cells["2"].strip() == "-"            # None: a dash, not a 0
    none = [Proc(1, 0, "init", user="root"), Proc(2, 1, "x", user="me")]
    app, _ = _gpu_app(_gpus(), (100, 30), none)                          # macOS: no per-process data
    assert "GPU%" not in app.screen.text()[app.layout["head_y"]]
    app, _ = _gpu_app([], (100, 30), both)                               # no GPU on the box
    assert "GPU%" not in app.screen.text()[app.layout["head_y"]]


def test_gpu_column_listed_in_settings_is_always_drawn_and_saved():
    from py_htop.ui import settings
    app, _ = _gpu_app([], (100, 30))
    assert settings.apply(app, {"columns": ["pid", "gpu", "command"]}) == []
    assert "GPU%" not in app.screen.text()[app.layout["head_y"]]        # drawn at the next frame
    app.step()
    assert "GPU%" in app.screen.text()[app.layout["head_y"]]
    rows = app.screen.text()[app.layout["list_y"]:app.layout["list_y"] + app.layout["list_rows"]]
    assert any(r.split()[1:2] == ["-"] for r in rows if r.strip())    # PID, then GPU% "-" (unknown)
    app.state.columns = ()
    assert "gpu" not in [c.key for c in app_shown(app)]


def app_shown(app):
    from py_htop.ui.view import shown
    return shown(app.state, app.snap)


def test_sort_by_gpu_puts_unknown_last():
    cell = columns.BY_KEY["gpu"]
    assert cell.cell(Proc(1, 0, "a", gpu_pct=None), 0) == "-"
    assert cell.cell(Proc(1, 0, "a", gpu_pct=7.5), 0) == "7.5"
    ps = [Proc(1, 0, "a", gpu_pct=None), Proc(2, 0, "b", gpu_pct=5.0), Proc(3, 0, "c", gpu_pct=0.0)]
    ps.sort(key=lambda p: cell.sort(p, 0), reverse=True)
    assert [p.pid for p in ps] == [2, 3, 1]
    assert cell.numeric
