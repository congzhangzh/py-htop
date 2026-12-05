"""Languages: every string the user reads is t("key"). English is the source; a key missing
in a language falls back to English, a key missing everywhere shows itself.

FROZEN signatures (interfaces.md): t, set_lang, detect, lang, LANGS. Owner: comp-ui.
The catalogs are one module per language in py_htop/lang/ (REVIEW says whether a person has
read the translation); only the language in use and English are imported.

Which language: `--lang`, else the settings file's `lang`, else the system: PY_HTOP_LANG,
LC_ALL, LC_MESSAGES, LANG (Linux, macOS, any POSIX), then macOS AppleLanguages, Windows
GetUserDefaultUILanguage. "C" and "POSIX" mean English.
"""
from __future__ import annotations

import importlib
import os
import sys

LANGS = ("en", "zh", "ja", "fr")

_catalogs: dict[str, dict[str, str]] = {}
_lang = "en"


def _catalog(code: str) -> dict[str, str]:
    cat = _catalogs.get(code)
    if cat is None:
        cat = _catalogs[code] = importlib.import_module(f"py_htop.lang.{code}").CATALOG
    return cat


def review(code: str) -> str:
    """Who checked a language's catalog: "source", "machine" or a reviewer and date."""
    return importlib.import_module(f"py_htop.lang.{code}").REVIEW


def _code(value: str) -> str | None:
    """'zh_CN.UTF-8', 'ja-JP', 'fr', 'zh-Hans-CN' -> one of LANGS; None if not ours or empty."""
    v = value.strip().split(":")[0].split(".")[0].split("@")[0]
    if not v:
        return None
    if v in ("C", "POSIX"):
        return "en"
    code = v.replace("-", "_").split("_")[0].lower()
    return code if code in LANGS else None


def _macos() -> str | None:
    """The first of AppleLanguages, through CoreFoundation (no subprocess: fast). The call starts
    two native threads of CoreFoundation's own (invisible to `threading`; harmless here: py-htop
    never forks; tests that fork call this in a child process)."""
    try:
        import ctypes
        import ctypes.util
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        cf.CFLocaleCopyPreferredLanguages.restype = ctypes.c_void_p
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long,
                                          ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        arr = cf.CFLocaleCopyPreferredLanguages()
        if not arr:
            return None
        try:
            if cf.CFArrayGetCount(arr) < 1:
                return None
            buf = ctypes.create_string_buffer(64)
            if not cf.CFStringGetCString(cf.CFArrayGetValueAtIndex(arr, 0), buf, 64, 0x08000100):
                return None
            return buf.value.decode("utf-8", "replace")      # e.g. "zh-Hans-CN"
        finally:
            cf.CFRelease(arr)
    except (OSError, AttributeError, TypeError):
        return None


_WIN_PRIMARY = {0x09: "en", 0x04: "zh", 0x11: "ja", 0x0C: "fr"}


def _windows() -> str | None:
    try:
        import ctypes
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
    except (OSError, AttributeError):
        return None
    return _WIN_PRIMARY.get(langid & 0x3FF)


def detect(env: dict[str, str] | None = None, platform: str | None = None) -> str:
    env = os.environ if env is None else env
    for var in ("PY_HTOP_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        v = env.get(var, "")
        if v:
            return _code(v) or "en"          # the first one set decides, as POSIX does
    platform = platform or sys.platform
    if platform == "darwin":
        return _code(_macos() or "") or "en"
    if platform == "win32":
        return _windows() or "en"
    return "en"


def set_lang(lang: str | None) -> str:
    """lang if it is one of ours, else the settings' (ui/settings.py), else the system's."""
    global _lang
    if lang not in LANGS:
        from py_htop.ui import settings
        lang = settings.load().get("lang")
        if lang not in LANGS:
            lang = detect()
    _lang = lang
    return _lang


def lang() -> str:
    return _lang


def t(key: str, **kw: object) -> str:
    s = _catalog(_lang).get(key) or _catalog("en").get(key) or key
    return s.format(**kw) if kw else s
