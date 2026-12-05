import os
import subprocess
import sys

from py_htop import i18n, main
from py_htop.app import App
from py_htop.collect import default_collector, names
from py_htop.collect.fake import FakeCollector
from py_htop.ops import FakeOps, Reason
from py_htop.term.caps import MODERN, PLAIN, detect
from py_htop.term.input import Key, ScriptedInput
from py_htop.term.render import FullRenderer
from py_htop.term.screen import WIDE_TAIL, Screen
from py_htop.term.text import fit, width


def test_psutil_finds_ourselves():
    snap = default_collector("psutil").collect()
    me = [p for p in snap.procs if p.pid == os.getpid()]
    assert me and me[0].rss > 0
    assert snap.system.mem_total > 0 and snap.system.cpu_pct


def test_default_collector_is_known():
    assert default_collector().name in names()


def test_once_prints_a_listing(capsys):
    assert main(["--once"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[0] == "PID"
    assert "processes, collected in" in out


def test_screen_headless_with_fake(capsys):
    assert main(["--screen", "100x30", "--fake", "--lang", "en"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 30
    assert any("PID" in r and "Command" in r for r in rows)


def test_version_runs_as_a_module():
    r = subprocess.run([sys.executable, "-m", "py_htop", "--version"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("py-htop ")


def test_widths():
    assert width("abc") == 3 and width("浏览器") == 6 and width("é") == 1
    assert width(fit("浏览器", 5)) == 5      # the third wide char would straddle: a space
    assert fit("ab", 4, ">") == "  ab"


def test_screen_wide_chars():
    s = Screen(6, 1)
    assert s.put(0, 0, "a中b") == 4
    assert s.chars[0][:4] == ["a", "中", WIDE_TAIL, "b"]
    s.put(5, 0, "中")                        # does not fit: a space, never a broken cell
    assert s.chars[0][5] == " "


def test_app_keys_and_refusal():
    inp = ScriptedInput(size=(100, 30))
    ops = FakeOps()
    app = App(FakeCollector(n=50), ops, inp, None, PLAIN, interval=0.0)
    app.step()
    inp.push(Key("N"))                       # sort by PID, ascending
    app.step()
    assert app.visible[0].pid == 1
    inp.push(*[Key("down")] * 6, Key("f9"), Key("enter"))  # PID 7, which FakeOps refuses: TERM
    app.step()
    assert app.state_dict()["selected_pid"] == 7
    assert ops.log[-1][:2] == ("send", 7)
    assert app.state.message == i18n.t(Reason.OTHER_USER)
    inp.push(Key("q"))
    app.step()
    assert app.state.quit


def test_renderer_writes_sync_output_when_modern():
    import io
    buf = io.BytesIO()
    n = FullRenderer(buf, MODERN).present(Screen(10, 2))
    assert n == len(buf.getvalue()) and buf.getvalue().startswith(b"\x1b[?2026h")


def test_caps_and_lang_detect():
    assert detect({"TERM_PROGRAM": "ghostty"}).sync_output
    assert detect({"TERM": "vt100"}) == PLAIN
    assert i18n.detect({"LANG": "zh_CN.UTF-8"}) == "zh"
    assert i18n.detect({"LANG": "de_DE.UTF-8"}) == "en"
