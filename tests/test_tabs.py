"""The Processes / I/O / Network tabs: the bar, Tab and the mouse, the saved tab, the I/O columns
and their "-" and reason, the sort, the Network rows, the keys that do not apply, the header."""
import pytest

from py_htop import i18n
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.model import Nic, Proc, Snapshot, SystemInfo
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, Mouse, ScriptedInput
from py_htop.term.text import width
from py_htop.ui import columns


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("PY_HTOP_CONFIG", str(tmp_path / "cfg" / "settings.toml"))
    i18n.set_lang("en")
    yield
    i18n.set_lang("en")


class One:
    name = "one"

    def __init__(self, procs, nics=()):
        self.procs, self.nics = procs, list(nics)

    def collect(self):
        s = SystemInfo(cpu_pct=[10.0, 20.0], mem_total=8 << 30, nics=self.nics)
        return Snapshot(list(self.procs), s, 1.0, 0.1, self.name)

    def close(self):
        pass


def make(collector=None, size=(120, 40)):
    inp = ScriptedInput(size=size)
    app = App(collector or FakeCollector(n=50), FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    return app, inp


def press(app, inp, *keys):
    inp.push(*[Key(k) if isinstance(k, str) else k for k in keys])
    app.step()


def rows(app):
    return app.screen.text()


def click_tab(app, inp, tab):
    x0, _, _ = next(s for s in app.layout["tabs"] if s[2] == tab)
    press(app, inp, Mouse(x0 + 1, app.layout["tab_y"], "press"))


def test_the_bar_and_tab_cycles():
    app, inp = make()
    assert rows(app)[app.layout["tab_y"]].split() == ["Processes", "I/O", "Network", "Adapters"]
    assert app.layout["head_y"] == app.layout["tab_y"] + 1 and app.state_dict()["tab"] == "processes"
    seen = []
    for _ in range(5):
        press(app, inp, "tab")
        seen.append(app.state.tab)
    assert seen == ["io", "conns", "network", "processes", "io"]
    press(app, inp, Key("tab", shift=True))
    assert app.state.tab == "processes"


def test_a_click_opens_a_tab():
    app, inp = make()
    click_tab(app, inp, "network")
    assert app.state.tab == "network" and "Interface" in rows(app)[app.layout["head_y"]]
    click_tab(app, inp, "io")
    assert app.state.tab == "io"
    click_tab(app, inp, "processes")
    assert "Command" in rows(app)[app.layout["head_y"]] and "CPU%" in rows(app)[app.layout["head_y"]]


def test_y_saves_the_tab_and_the_next_start_reads_it():
    app, inp = make()
    press(app, inp, "tab", "Y")
    assert "tab = \"io\"" in open(__import__("py_htop.ui.settings", fromlist=["x"]).path(), encoding="utf-8").read()
    again, _ = make()
    assert again.state.tab == "processes"           # a new App starts on Processes ...
    again.load_settings()                           # ... and the settings file moves it
    assert again.state.tab == "io"
    again.load_settings({"tab": "conns"})
    assert again.state.tab == "conns"
    again.load_settings({"tab": "nope"})
    assert "tab" in again.state.message


def test_io_columns_dash_reason_and_sort():
    procs = [Proc(1, 0, "a", user="me", io_read=2048, io_write=0, io_read_rate=3e6, io_write_rate=0.0),
             Proc(2, 0, "b", user="root", io_why="denied"),
             Proc(3, 0, "c", user="me", io_why="n/a"),
             Proc(4, 0, "d", user="me", io_read=5 << 30, io_write=1 << 20, io_read_rate=10.0,
                  io_write_rate=2048.0)]
    app, inp = make(One(procs))
    press(app, inp, "tab")
    head = rows(app)[app.layout["head_y"]]
    for col in ("PID", "USER", "READ/s", "WRITE/s", "READ", "WRITE", "Command"):
        assert col in head
    body = {int(r.split()[0]): r for r in rows(app) if r.split()[:1] and r.split()[0].isdigit()}
    assert "2.86M/s" in body[1] and "2.00K" in body[1]
    assert "5.00G" in body[4] and "10B/s" in body[4] and "2.00K/s" in body[4]
    assert "-" in body[2].split() and "—" not in body[2]       # ASCII dash, one cell
    # the default sort is read/s, high to low; unknown ("-") last
    assert list(body) == [1, 4, 2, 3] or list(body) == [1, 4, 3, 2]
    assert app.visible[0].pid == 1 and app.visible[1].pid == 4
    press(app, inp, "end")
    assert app.visible[app.state.selected].pid in (2, 3)
    assert "another user's process: needs root" in rows(app)[app.layout["fkeys_y"]] or \
        "not given by this OS" in rows(app)[app.layout["fkeys_y"]]
    app.state.selected = [p.pid for p in app.visible].index(2)
    app.step()
    assert "another user's process: needs root" in rows(app)[app.layout["fkeys_y"]]
    app.state.selected = [p.pid for p in app.visible].index(3)
    app.step()
    assert "not given by this OS" in rows(app)[app.layout["fkeys_y"]]
    # a click on a header sorts by it; the Processes tab keeps its own sort
    x0, x1, key = next(c for c in app.layout["cols"] if c[2] == "rtotal")
    press(app, inp, Mouse(x0, app.layout["head_y"], "press"))
    assert app.state.io_sort == "rtotal" and app.visible[0].pid == 4
    assert app.state.sort == "cpu"
    press(app, inp, "tab", "tab", "tab")
    assert app.state.tab == "processes" and app.state.sort == "cpu"


def test_io_sort_menu_and_the_process_keys_work_here():
    app, inp = make()
    press(app, inp, "tab", "f6")
    assert app.state.mode == "sort" and "READ/s" in "\n".join(rows(app))
    press(app, inp, "down", "enter")
    assert app.state.io_sort == "wrate"
    press(app, inp, "/")           # search
    assert app.state.mode == "search"
    press(app, inp, "esc", "f4")
    assert app.state.mode == "filter"
    press(app, inp, "esc", "t")
    assert app.state.tree
    press(app, inp, "P")
    assert "Not on" in app.state.message or app.state.message


def test_network_rows():
    nics = [Nic("lo", ["127.0.0.1", "::1"], True, 1 << 20, 2048, 1500.0, 0.0, None),
            Nic("eth0", ["192.0.2.10"], True, 5 << 30, 1 << 30, 2e6, 1e5, 1000),
            Nic("wlan0", [], False, 0, 0, 0.0, 0.0, None),
            Nic("tun0", ["2001:db8:aaaa:bbbb:cccc:dddd:eeee:ffff", "a", "b"], None, 1, 1)]
    app, inp = make(One([Proc(1, 0, "a", user="x")], nics))
    press(app, inp, "tab", "tab", "tab")
    r = rows(app)
    y = app.layout["head_y"]
    for col in ("Interface", "Address", "State", "RX/s", "TX/s", "RX", "TX", "Speed"):
        assert col in r[y]
    lo, eth, wlan, tun = r[y + 1:y + 5]
    assert lo.split()[:5] == ["lo", "127.0.0.1", "+1", "up", "1.46K/s"]
    assert "1000Mb/s" in eth and "up" in eth.split() and "1.91M/s" in eth and "5.00G" in eth
    assert "down" in wlan.split() and "0B/s" in wlan
    assert "?" in tun.split() and "+2" in tun and "…" not in tun
    assert all(width(x) == 120 for x in r)
    assert "F10Quit" in r[app.layout["fkeys_y"]] and "F9" not in r[app.layout["fkeys_y"]]


def test_network_selection_is_its_own_and_process_keys_are_ignored():
    app, inp = make()
    press(app, inp, "down", "down")
    sel = app.state.selected
    press(app, inp, "tab", "tab", "tab")
    assert app.state_dict()["selected_nic"] == "lo" and app.state_dict()["selected_pid"] is None
    press(app, inp, "down")
    assert app.state_dict()["selected_nic"] == "eth0"
    press(app, inp, "end")
    assert app.state_dict()["selected_nic"] == "wlan0"
    press(app, inp, Mouse(2, app.layout["list_y"], "press"))
    assert app.state_dict()["selected_nic"] == "lo"
    for k in ("space", "f9", "k", "f7", "f6", "f4", "t", "a", "u", "P", "I"):
        press(app, inp, k)
        assert "Not on the Adapters tab" in rows(app)[app.layout["fkeys_y"]], k
        assert app.state.mode == "list" and not app.state.tagged and not app.state.tree
    press(app, inp, "tab")
    assert app.state.selected == sel and app.state.tab == "processes"


def test_global_keys_and_the_header_are_the_same_on_every_tab():
    app, inp = make(One([Proc(i, 0, "p", user="u") for i in range(1, 20)]))
    heads = []
    for _ in range(4):
        heads.append(rows(app)[:app.layout["tab_y"]])
        press(app, inp, "tab")
    assert heads[0] == heads[1] == heads[2] == heads[3] and len(heads[0]) >= 4
    press(app, inp, "tab", "tab", "tab", "f1")             # help from the Adapters tab
    assert app.state.mode == "help" and "Tab" in "\n".join(rows(app))
    press(app, inp, "x")
    press(app, inp, "Z")
    assert app.state.paused


@pytest.mark.parametrize("lang", ["zh", "ja", "fr"])
def test_the_tab_bar_in_every_language(lang):
    i18n.set_lang(lang)
    app, inp = make()
    bar = rows(app)[app.layout["tab_y"]]
    assert i18n.t("tab.network") in bar and i18n.t("tab.conns") in bar and all(width(r) == 120 for r in rows(app))


def test_fake_fills_the_io_and_the_nics():
    a, b = FakeCollector(n=30).collect(), FakeCollector(n=30)
    b.collect()
    c = b.collect()
    assert [n.name for n in a.system.nics] == ["lo", "eth0", "wlan0"]
    assert [n.up for n in a.system.nics] == [True, True, False]
    assert sum(p.io_read is None for p in a.procs) == 1 and a.procs[17].io_why == "denied"
    assert all(q.io_read > p.io_read for p, q in zip(a.procs, c.procs) if p.io_read is not None)
    assert columns.size(None) == "-" and columns.size(1536) == "1.50K"


@pytest.mark.parametrize("cols", [100, 120, 150, 200])
def test_io_tab_bottom_bar_never_jumps_as_the_selection_moves(cols):
    """The selected row's I/O reason comes and goes as the selection moves (a denied process, then a
    readable one): the bottom bar keeps its lines, so the list never gains or loses a row under the cursor."""
    procs = [Proc(1, 0, "mine", user="me", io_read=100, io_write=10, io_read_rate=1.0, io_write_rate=1.0),
             Proc(2, 0, "theirs", user="root", io_why="denied"),
             Proc(3, 0, "mine2", user="me", io_read=50, io_write=5, io_read_rate=0.5, io_write_rate=0.5)]
    app, inp = make(One(procs), size=(cols, 30))
    press(app, inp, "tab")
    assert app.state.tab == "io"
    seen = set()
    for _ in range(4):
        seen.add(app.layout["list_rows"])
        press(app, inp, "down")
    for _ in range(4):
        seen.add(app.layout["list_rows"])
        press(app, inp, "up")
    assert len(seen) == 1, seen
