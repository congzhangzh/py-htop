"""The settings file, read at start (the F2 panel that writes it comes later).

Where: $PY_HTOP_CONFIG if set; Windows %APPDATA%\\py-htop\\settings.toml; elsewhere
$XDG_CONFIG_HOME/py-htop/settings.toml (default ~/.config). Today it holds:

    lang = "zh"          # en zh ja fr; the command line's --lang wins over it

A missing or broken file is no settings at all: the program never fails to start over it.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def path(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("PY_HTOP_CONFIG"):
        return Path(env["PY_HTOP_CONFIG"])
    if sys.platform == "win32" and env.get("APPDATA"):
        return Path(env["APPDATA"]) / "py-htop" / "settings.toml"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "py-htop" / "settings.toml"


def load(env: dict[str, str] | None = None) -> dict:
    p = path(env)
    try:
        data = p.read_bytes()
    except OSError:
        return {}
    import tomllib
    try:
        return tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
