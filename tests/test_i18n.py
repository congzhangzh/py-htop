"""Languages: complete catalogs, the same placeholders, honest review marks, detection in the
right order, the settings file, and a screen that lines up in every language."""
import importlib
import os
import string
import subprocess
import sys

import pytest

from py_htop import i18n, main
from py_htop.app import App
from py_htop.collect.fake import FakeCollector
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, ScriptedInput
from py_htop.term.text import width
from py_htop.ui import settings

EN = importlib.import_module("py_htop.lang.en").CATALOG
# kept the same in every language on purpose: htop's column names and one-cell headers
SAME = {"col.pid", "col.pri", "col.ni", "col.virt", "col.res", "col.s", "col.cpu", "col.gpu", "col.mem",
        "col.time", "pending", "menu.cpu", "key.setup"}


@pytest.fixture(autouse=True)
def _restore():
    yield
    i18n.set_lang("en")


def fields(s):
    return sorted(f for _, f, _, _ in string.Formatter().parse(s) if f)


@pytest.mark.parametrize("code", ["zh", "ja", "fr"])
def test_catalog_complete_with_the_same_placeholders(code):
    mod = importlib.import_module(f"py_htop.lang.{code}")
    missing = set(EN) - set(mod.CATALOG) - SAME
    assert not missing, f"{code} lacks {sorted(missing)}"
    assert not set(mod.CATALOG) - set(EN), "a key English does not have"
    for k, v in mod.CATALOG.items():
        assert fields(v) == fields(EN[k]), (code, k)
    assert mod.REVIEW == "machine" or mod.REVIEW.count(" ") >= 1  # "machine" or "<who> <date>"


def test_every_key_the_code_uses_is_in_english():
    import pathlib
    import re
    src = pathlib.Path(i18n.__file__).parent
    used = set()
    for p in list(src.glob("ui/*.py")) + [src / "app.py"]:
        used |= set(re.findall(r'\bt\("([a-z_.]+)"', p.read_text(encoding="utf-8")))
        used |= set(re.findall(r'"((?:key|help|menu|col|hdr|foot|msg|ops)\.[a-z_]+)"',
                               p.read_text(encoding="utf-8")))
    from py_htop.ops import Reason
    used |= {r.value for r in Reason}
    assert not used - set(EN), sorted(used - set(EN))


def test_fallback_to_english_and_to_the_key():
    i18n.set_lang("zh")
    assert i18n.t("col.pid") == "PID" and i18n.t("no.such.key") == "no.such.key"
    assert i18n.t("key.quit") == "退出"


@pytest.mark.parametrize("env,want", [
    ({"LANG": "zh_CN.UTF-8"}, "zh"), ({"LC_ALL": "ja_JP.UTF-8", "LANG": "fr_FR"}, "ja"),
    ({"LC_MESSAGES": "fr_CA.UTF-8"}, "fr"), ({"LANG": "de_DE.UTF-8"}, "en"),
    ({"LANG": "C"}, "en"), ({"LANG": "C.UTF-8"}, "en"), ({"PY_HTOP_LANG": "ja", "LANG": "zh_CN"}, "ja"),
    ({"LANG": "zh_TW.UTF-8"}, "zh"), ({"LANG": "sr_RS@latin"}, "en"),
])
def test_detect_from_the_environment(env, want):
    assert i18n.detect(env, platform="linux") == want


def test_detect_without_env_uses_the_os(monkeypatch):
    monkeypatch.setattr(i18n, "_windows", lambda: "ja")
    monkeypatch.setattr(i18n, "_macos", lambda: "zh-Hans-CN")
    assert i18n.detect({}, platform="win32") == "ja"
    assert i18n.detect({}, platform="darwin") == "zh"
    assert i18n.detect({}, platform="linux") == "en"


def test_the_real_os_lookup_never_raises():
    """In a child process: on macOS CoreFoundation's lookup starts native threads that stay for
    the life of the process, and a later forkpty() in this one (the pty tests) then warns that
    the process is multi-threaded."""
    r = subprocess.run([sys.executable, "-c", "from py_htop import i18n; print(i18n.detect({}))"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, PYTHONUTF8="1"), timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() in i18n.LANGS


def test_settings_file_and_lang_order(tmp_path, monkeypatch):
    cfg = tmp_path / "settings.toml"
    monkeypatch.setenv("PY_HTOP_CONFIG", str(cfg))
    for var in ("PY_HTOP_LANG", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "ja_JP.UTF-8")
    assert i18n.set_lang(None) == "ja"                    # no file: the system
    cfg.write_text('lang = "fr"\n', encoding="utf-8")
    assert settings.load() == {"lang": "fr"}
    assert i18n.set_lang(None) == "fr"                    # the settings beat the system
    assert i18n.set_lang("zh") == "zh"                    # --lang beats the settings
    cfg.write_text("lang = = broken", encoding="utf-8")
    assert settings.load() == {} and i18n.set_lang(None) == "ja"


def test_settings_path(monkeypatch):
    assert settings.path({"XDG_CONFIG_HOME": "/x"}).replace("\\", "/").endswith("/x/py-htop/settings.toml")


@pytest.mark.parametrize("code", ["en", "zh", "ja", "fr"])
@pytest.mark.parametrize("size", [(120, 40), (80, 24), (60, 20)])
def test_every_screen_lines_up_in_every_language(code, size):
    i18n.set_lang(code)
    inp = ScriptedInput(size=size)
    app = App(FakeCollector(n=80), FakeOps(), inp, None, PLAIN, interval=0.0)
    for keys in ([], ["t"], ["f6"], ["esc", "k"], ["esc", "u"], ["esc", "a"], ["esc", "f3", "x"],
                 ["esc", "f4", "浏"], ["enter", "f1"], ["x", "D"]):
        inp.push(*[Key(k) for k in keys])
        app.step()
        for r in app.screen.text():
            assert width(r) == size[0], (code, keys, r)


def test_lang_flag(capsys):
    assert main(["--screen", "100x20", "--fake", "--lang", "ja"]) == 0
    assert "コマンド" in capsys.readouterr().out
