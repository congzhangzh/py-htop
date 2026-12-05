"""Pause (Z), screenshot (w), snapshot (W) and the saved settings (Y), headless, files in tmp dirs."""
import csv
import json
import os
import re
import threading
import time

import pytest

from py_htop import i18n, ipc
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.ipc.proto import Answerer
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, ScriptedInput
from py_htop.ui import settings

SGR = re.compile(r"\x1b\[[0-9;]*m")


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    i18n.set_lang("en")
    monkeypatch.setenv("PY_HTOP_CONFIG", str(tmp_path / "cfg" / "settings.toml"))
    yield
    i18n.set_lang("en")


class Counting(FakeCollector):
    collected = 0

    def collect(self):
        self.collected += 1
        return super().collect()


def make(tmp_path, n=40, size=(100, 30), collector=None):
    inp = ScriptedInput(size=size)
    app = App(collector or FakeCollector(n=n), FakeOps(), inp, None, PLAIN, interval=0.0)
    app.shots_dir = str(tmp_path / "shots")
    app.step()
    return app, inp


def press(app, inp, *keys):
    inp.push(*[Key(k) for k in keys])
    app.step()


def test_pause_freezes_the_list_and_the_meters_but_not_the_keys(tmp_path):
    col = Counting(n=40)
    app, inp = make(tmp_path, collector=col)
    before = app.screen.text()
    assert "PAUSED" not in "\n".join(before)
    press(app, inp, "Z")
    seen = col.collected
    snap = app.snap
    for _ in range(5):
        app.step()
    assert col.collected == seen and app.snap is snap
    assert app.state.paused and "PAUSED" in "\n".join(app.screen.text())
    press(app, inp, "N")                                       # sort still works, on the frozen list
    assert app.state.sort == "pid" and app.snap is snap
    assert [p.pid for p in app.visible] == sorted(p.pid for p in snap.procs)[:len(app.visible)]
    press(app, inp, "Z")
    assert col.collected == seen + 1 and not app.state.paused
    assert "PAUSED" not in "\n".join(app.screen.text())


def test_a_paused_run_loop_does_not_spin():
    waits = []

    class Spy(ScriptedInput):
        def read(self, timeout):
            waits.append(timeout)
            if len(waits) == 3:
                app.handle(Key("q"))
            return []

    app = App(FakeCollector(n=5), FakeOps(), Spy(size=(80, 24)), None, PLAIN, interval=0.01)
    app.state.paused = True
    app.snap = FakeCollector(n=5).collect()
    app.timings.frames = 1
    app.run()
    assert waits and all(w >= 0.5 for w in waits)


def test_save_makes_one_dated_folder_with_four_files_and_never_overwrites(tmp_path):
    app, inp = make(tmp_path)
    ans = Answerer(app)
    one = ans.answer({"cmd": "save"})["paths"]
    two = ans.answer({"cmd": "screenshot"})["paths"]               # the old name: the same action
    assert [os.path.basename(p) for p in one] == ["screen.txt", "screen.ans", "processes.json",
                                                   "processes.csv"]
    assert len({os.path.dirname(p) for p in one}) == 1 and os.path.dirname(one[0]) != os.path.dirname(two[0])
    assert re.search(r"py-htop-\d{8}-\d{6}(-\d+)?$", os.path.dirname(one[0]) + "")
    assert sorted(os.listdir(os.path.dirname(one[0]))) == sorted(os.path.basename(p) for p in one)
    txt = open(one[0], encoding="utf-8", newline="").read()
    colored = open(one[1], encoding="utf-8", newline="").read()
    assert txt.splitlines() == [r.rstrip() for r in app.screen.text()]
    assert "\x1b[" in colored and "38;2;" in colored           # the colours are there
    assert [SGR.sub("", l).rstrip() for l in colored.splitlines()] == txt.splitlines()
    press(app, inp, "w")                                       # the key: footer shows the folder
    assert "Saved:" in app.state.message and app.state.message.count("py-htop-") == 1
    assert "Saved:" in app.screen.text()[app.layout["fkeys_y"]]


def test_snapshot_is_the_whole_table_every_field_and_the_frozen_one_when_paused(tmp_path):
    col = Counting(n=60)
    app, inp = make(tmp_path, collector=col)
    press(app, inp, "f4", "b", "a", "s", "h", "enter")                        # a filter narrows the LIST only
    press(app, inp, "Z")
    frozen = {p.pid for p in app.snap.procs}
    assert len(app.visible) < len(frozen)
    for _ in range(3):
        app.step()
    press(app, inp, "W")                                       # W does what w does
    base = os.path.join(app.state.message.split("Saved: ")[1], "processes")
    doc = json.load(open(base + ".json", encoding="utf-8"))
    assert doc["paused"] is True and {r["pid"] for r in doc["processes"]} == frozen
    assert doc["system"]["mem_total"] > 0 and len(doc["system"]["cpu_pct"]) > 0
    with open(base + ".csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(frozen)
    assert {"pid", "ppid", "name", "user", "rss", "vms", "cpu_pct", "cmdline", "mem_pct"} <= set(rows[0])
    assert {int(r["pid"]) for r in rows} == frozen
    again = Answerer(app).answer({"cmd": "snapshot"})["paths"][0]     # the same second gets -2, ...
    assert again != base + ".json" and os.path.exists(base + ".json")  # a new folder, the old one kept


def test_a_shots_dir_that_cannot_be_made_says_so_in_the_footer(tmp_path):
    app, inp = make(tmp_path)
    (tmp_path / "file").write_text("x", encoding="utf-8")
    app.shots_dir = str(tmp_path / "file" / "sub")
    press(app, inp, "w")
    assert app.state.message.startswith("Could not save:")
    assert "error" in Answerer(app).answer({"cmd": "screenshot"})


def test_ctl_save_and_its_old_names_through_the_ipc(tmp_path, capsys):
    from py_htop import ctl
    app, _ = make(tmp_path)
    with ipc.serve(app) as server:
        t = threading.Thread(target=ipc.run_headless, args=(app, server),
                             kwargs={"until": time.monotonic() + 8}, daemon=True)
        t.start()
        got = []
        for cmd in ("save", "screenshot", "snapshot"):
            assert ctl.main(["--address", server.address, cmd]) == 0
            got.append(capsys.readouterr().out.split())
        ctl.main(["--address", server.address, "keys", "q"])
        t.join(10)
    for paths in got:
        assert [os.path.basename(p) for p in paths] == ["screen.txt", "screen.ans", "processes.json",
                                                         "processes.csv"]


# -- settings --------------------------------------------------------------------------------
def test_save_view_as_default_keeps_comments_lang_and_other_lines_then_start_reads_it(tmp_path):
    cfg = settings.path()
    import os
    os.makedirs(os.path.dirname(cfg))
    open(cfg, "w", encoding="utf-8", newline="").write(
        '# my settings\nlang = "zh"   # Chinese\nsort = "mem"  # was mem\nother = 3\n\n[extra]\nx = 1\n')
    app, inp = make(tmp_path)
    app.shots_dir = str(tmp_path / "shots")
    app.state.columns = ("pid", "cpu", "command")
    press(app, inp, "N", "I", "t", "Y")
    assert app.state.message.startswith("Saved the view as default")
    text = open(cfg, encoding="utf-8").read()
    assert text.startswith("# my settings\nlang = \"zh\"   # Chinese\n")
    assert 'sort = "pid"  # was mem' in text and "other = 3" in text and "[extra]\nx = 1" in text
    assert text.index("delay =") < text.index("[extra]")      # new entries stay above the tables
    data = settings.load()
    assert data["lang"] == "zh" and data["columns"] == ["pid", "cpu", "command"]
    assert data["tree"] is True and data["reverse"] is True and data["shots_dir"] == app.shots_dir
    again, _ = make(tmp_path)
    again.load_settings()
    st = again.state
    assert (st.sort, st.reverse, st.tree, st.columns) == ("pid", True, True, ("pid", "cpu", "command"))
    assert again.shots_dir == app.shots_dir and again.interval == 0.1   # 0 s is saved as the 1 tenth the -d floor gives
    again.step()
    head = again.screen.text()[again.layout["head_y"]]
    assert "PID" in head and "CPU%" in head and "USER" not in head and "Command" in head


def test_hidden_command_column_and_delay_from_the_file(tmp_path):
    app, inp = make(tmp_path)
    app.load_settings({"columns": ["cpu", "pid"], "delay": 5})
    assert app.interval == 0.5 and app.state.columns == ("pid", "cpu")
    app.step()
    row = app.screen.text()[app.layout["list_y"]]
    assert "Command" not in app.screen.text()[app.layout["head_y"]] and row.strip()
    press(app, inp, "$")                                       # no Command: nothing to scroll to
    assert app.state.hscroll == 0


def test_a_broken_file_or_a_bad_entry_warns_and_uses_defaults_and_is_never_overwritten(tmp_path):
    import os
    cfg = settings.path()
    os.makedirs(os.path.dirname(cfg))
    open(cfg, "w", encoding="utf-8").write("sort = = broken")
    app, inp = make(tmp_path)
    app.load_settings()
    assert "settings.toml" in app.state.message and app.state.sort == "cpu"
    press(app, inp, "Y")
    assert app.state.message.startswith("Could not save")
    assert open(cfg, encoding="utf-8").read() == "sort = = broken"
    app.load_settings({"sort": "nope", "delay": 0, "tree": "yes", "columns": ["x"]})
    assert app.state.message == "Settings not used: delay, sort, tree, columns" or \
        set(app.state.message.split(": ")[1].split(", ")) == {"delay", "sort", "tree", "columns"}
    assert app.state.sort == "cpu" and app.interval == 0.0 and not app.state.tree


def test_save_makes_the_file_and_its_folder_when_there_is_none(tmp_path):
    app, inp = make(tmp_path)
    press(app, inp, "Y")
    assert settings.load()["sort"] == "cpu" and settings.load()["delay"] >= 1
