"""Our own keys as buttons on the bottom line(s), and the GPU cards' title lines."""
import pytest

from py_htop import i18n
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.model import Gpu, Proc, Snapshot, SystemInfo
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, Mouse, ScriptedInput
from py_htop.term.text import width
from py_htop.ui import view


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("PY_HTOP_CONFIG", str(tmp_path / "cfg" / "settings.toml"))
    i18n.set_lang("en")
    yield
    i18n.set_lang("en")


class One:
    name = "one"

    def __init__(self, gpus=()):
        self.gpus = list(gpus)

    def collect(self):
        s = SystemInfo(cpu_pct=[10.0, 20.0, 30.0, 40.0], mem_total=8 << 30, mem_used=1 << 30,
                       uptime=59, gpus=self.gpus)
        return Snapshot([Proc(i, 0, "p", user="u") for i in range(1, 30)], s, 1.0, 0.1, self.name)

    def close(self):
        pass


def make(size, gpus=()):
    inp = ScriptedInput(size=size)
    app = App(One(gpus), FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    return app, inp


def click(app, inp, label):
    x0, _, y, _ = next(b for b in app.layout["kbtn"] if app.screen.text()[b[2]][b[0]:].startswith(label))
    inp.push(Mouse(x0, y, "press"))
    app.step()


# -- the buttons -----------------------------------------------------------------------------
def test_wide_screen_one_line_f_keys_then_only_our_four_buttons():
    app, _ = make((200, 40))
    last = app.screen.text()[-1]
    assert app.layout["fkeys_y"] == 39
    assert last.index("F10Quit") < last.index("ZPause") < last.index("wSave Info") < last.index("YSave View") < last.index("DStats")
    for gone in ("Tab", "Shot", "Snap", "Debug"):
        assert gone not in last
    assert [b[3] for b in app.layout["kbtn"]] == ["Z", "w", "Y", "D", "H"]


def test_narrow_screen_puts_them_on_a_second_line_and_the_list_loses_a_row():
    app, _ = make((80, 40))
    rows = app.screen.text()
    assert app.layout["fkeys_y"] == 38 and "F10Quit" in rows[38] and "ZPause" not in rows[38]
    assert rows[39].startswith("ZPause") and "DStats" in rows[39]
    assert app.layout["list_y"] + app.layout["list_rows"] == 38           # the list ends above both
    assert all(width(r) == 80 for r in rows)


def test_a_screen_too_narrow_for_all_drops_whole_buttons_from_the_end():
    app, _ = make((25, 40))
    last = app.screen.text()[-1]
    assert last.startswith("ZPause") and "wSave Info" in last and "DStats" not in last
    assert len(app.layout["kbtn"]) == 2
    for x0, x1, y, _ in app.layout["kbtn"]:
        assert x1 <= 20 and app.screen.text()[y][x0:x1].strip()


def test_a_click_on_a_button_is_the_key(tmp_path):
    app, inp = make((200, 40))
    app.shots_dir = str(tmp_path)
    click(app, inp, "ZPause")
    assert app.state.paused
    assert "ZResume" in app.screen.text()[-1] and "ZPause" not in app.screen.text()[-1]
    click(app, inp, "ZResume")
    assert not app.state.paused
    click(app, inp, "DStats")
    assert app.state.overlay
    click(app, inp, "wSave Info")
    assert "Saved:" in app.state.message and len(list(tmp_path.iterdir())) == 1
    inp.push(Key("esc")); app.step()              # a message hides the bar until the next key
    click(app, inp, "YSave View")
    assert "Saved the view" in app.state.message
    app2, inp2 = make((80, 40))                  # the second line works the same
    click(app2, inp2, "ZPause")
    assert app2.state.paused and "ZResume" in app2.screen.text()[-1]


def test_a_click_on_the_f_keys_still_works_on_two_lines():
    app, inp = make((80, 40))
    x0, _, send = next(s for s in app.layout["fkeys"] if s[2] == "f1")
    inp.push(Mouse(x0, app.layout["fkeys_y"], "press"))
    app.step()
    assert app.state.mode == "help"
    body = "\n".join(app.screen.text())
    assert "stats overlay" in body and "debug" not in body.lower() and "Save Info:" in body and "Save View:" in body


def test_the_labels_in_every_language():
    for lang in ("zh", "ja", "fr"):
        i18n.set_lang(lang)
        app, _ = make((200, 40))
        assert all(width(r) == 200 for r in app.screen.text())
        assert i18n.t("key.pause") in app.screen.text()[-1] and i18n.t("key.stats") in app.screen.text()[-1]


# -- the GPU titles --------------------------------------------------------------------------
def _gpus(n):
    pool = [Gpu("NVIDIA GeForce RTX 5070", "nvidia", 23.5, 1 << 30, 8 << 30),
            Gpu("AMD Radeon(TM) 610M Graphics", "amd", 5.0, None, None),
            Gpu("Apple M5", "apple", 50.0, None, None)]
    return pool[:n]


@pytest.mark.parametrize("n", [1, 2, 3])
def test_wide_layout_titles_above_the_bars(n):
    app, _ = make((200, 40), _gpus(n))
    rows = app.screen.text()
    names = ["NVIDIA RTX 5070", "AMD 610M", "Apple M5"][:n]
    for name in names:
        y = next(i for i, r in enumerate(rows) if name in r[100:])
        assert "GPU" not in rows[y] or name in rows[y]
        col = rows[y].index(name)
        assert rows[y + 1][col:].startswith("GPU")                          # the bar right under it
        assert all(name not in r for r in rows[y + 1:y + 3])                # no name on a bar row
    assert all(width(r) == 200 for r in rows)


def test_a_long_name_is_cut_with_three_dots_in_a_narrow_column():
    long = Gpu("NVIDIA GeForce RTX 5070 Ti Super Extra Long Name", "nvidia", 1.0, None, None)
    app, _ = make((160, 40), [long])
    rows = app.screen.text()
    title = next(r for r in rows[:4] if "..." in r)
    assert "…" not in title and all(width(r) == 160 for r in rows)
    assert view.cut("x" * 40, 10) == "x" * 7 + "..." and view.cut("abc", 10) == "abc"
    assert width(view.cut("聪聪聪聪聪聪聪聪", 9)) <= 9


def test_narrow_layout_is_one_line_per_gpu_with_the_name_as_label():
    app, _ = make((100, 40), _gpus(3))
    rows = app.screen.text()
    swp = next(i for i, r in enumerate(rows) if r.startswith("Swp["))
    assert "NVIDIA RTX 5070[" in rows[swp + 1]
    assert "AMD 610M[" in rows[swp + 2] and "Apple M5[" in rows[swp + 3]


@pytest.mark.parametrize("size", [(200, 40), (80, 40)])
def test_the_threads_button_after_stats_toggles_h(size):
    app, inp = make(size)
    rows = app.screen.text()
    line = next(r for r in rows[-2:] if "DStats" in r)
    assert line.index("DStats") < line.index("HThreads")
    assert not app.state.threads
    click(app, inp, "HThreads")
    assert app.state.threads
    click(app, inp, "HThreads")
    assert not app.state.threads
