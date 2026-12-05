"""The settings file, read at start (the F2 panel that writes it comes later).

Where: $PY_HTOP_CONFIG if set; Windows %APPDATA%\\py-htop\\settings.toml; elsewhere
$XDG_CONFIG_HOME/py-htop/settings.toml (default ~/.config). Today it holds:

    lang = "zh"          # en zh ja fr; the command line's --lang wins over it

A missing or broken file is no settings at all: the program never fails to start over it.
"""
from __future__ import annotations

import os
import sys

# os.path, not pathlib: pathlib costs ~4 ms of the start (the target is 300 ms to the first frame)


def path(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    if env.get("PY_HTOP_CONFIG"):
        return env["PY_HTOP_CONFIG"]
    if sys.platform == "win32" and env.get("APPDATA"):
        return os.path.join(env["APPDATA"], "py-htop", "settings.toml")
    base = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "py-htop", "settings.toml")


def load(env: dict[str, str] | None = None) -> dict:
    try:
        with open(path(env), "rb") as f:
            data = f.read()
    except OSError:
        return {}
    import tomllib
    try:
        return tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
