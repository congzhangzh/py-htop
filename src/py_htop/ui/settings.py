"""The settings file, read at start and written by `Y` ("save this view as my default").

Where: $PY_HTOP_CONFIG if set; Windows %APPDATA%\\py-htop\\settings.toml; elsewhere
$XDG_CONFIG_HOME/py-htop/settings.toml (default ~/.config). It holds:

    lang = "zh"          # en zh ja fr; the command line's --lang wins over it
    delay = 15           # the refresh interval in tenths of a second; -d wins over it
    sort = "cpu"         # a column key: pid user pri ni virt res s cpu mem time command
    reverse = true       # high to low
    tree = false
    threads = false      # H: user threads under their process
    columns = ["pid", "user", "cpu", "command"]   # shown, in table order (default: all)
    tab = "io"           # the tab at start: processes, io, conns (shown as Network) or network (shown as
                         # Adapters: the name a saved view has always used for the interfaces)
    conn_columns = ["proto", "local", "remote", "cstate", "cpid", "process", "crxs", "ctxs", "crx", "ctx"]
    conn_sort = "local"  # the Network tab's own sort, and conn_reverse its direction
    shots_dir = "~/shots"   # where Save Info (w) puts its dated folders (default: the current directory)

A missing or broken file is no settings at all: the program never fails to start over it (a
broken file, or an entry of the wrong kind, is named in the footer). `Y` rewrites only the
entries above except `lang`, keeping the file's comments and every other line.
"""
from __future__ import annotations

import os
import sys

TABS = ("processes", "io", "conns", "network")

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


def load_checked(env: dict[str, str] | None = None) -> tuple[dict, bool]:
    """(settings, broken): broken when the file exists but cannot be read as TOML."""
    try:
        with open(path(env), "rb") as f:
            data = f.read()
    except OSError:
        return {}, False
    import tomllib
    try:
        return tomllib.loads(data.decode("utf-8")), False
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}, True


def apply(app, data: dict) -> list[str]:
    """Put the settings into the app's state; returns the names of the entries it could not use."""
    from py_htop.ui.columns import BY_KEY, COLUMNS, CONN_BY_KEY, CONN_COLUMNS
    st, bad = app.state, []
    if "delay" in data:
        d = data["delay"]
        if isinstance(d, int) and not isinstance(d, bool) and d >= 1:
            app.interval = d / 10.0
        else:
            bad.append("delay")
    if "sort" in data:
        if data["sort"] in BY_KEY:
            st.sort = data["sort"]
            st.reverse = BY_KEY[st.sort].numeric
        else:
            bad.append("sort")
    for name in ("reverse", "tree", "threads"):
        if name in data:
            if isinstance(data[name], bool):
                setattr(st, name, data[name])
            else:
                bad.append(name)
    if "columns" in data:
        cols = data["columns"]
        if isinstance(cols, list) and cols and all(c in BY_KEY for c in cols):
            st.columns = tuple(c.key for c in COLUMNS if c.key in cols)
        else:
            bad.append("columns")
    if "conn_columns" in data:
        cols = data["conn_columns"]
        if isinstance(cols, list) and cols and all(c in CONN_BY_KEY for c in cols):
            st.conn_columns = tuple(c.key for c in CONN_COLUMNS if c.key in cols)
        else:
            bad.append("conn_columns")
    if "conn_sort" in data:
        if data["conn_sort"] in CONN_BY_KEY:
            st.conn_sort = data["conn_sort"]
            st.conn_reverse = CONN_BY_KEY[st.conn_sort].numeric
        else:
            bad.append("conn_sort")
    if "conn_reverse" in data:
        if isinstance(data["conn_reverse"], bool):
            st.conn_reverse = data["conn_reverse"]
        else:
            bad.append("conn_reverse")
    if "tab" in data:
        if data["tab"] in TABS:
            st.tab = data["tab"]
        else:
            bad.append("tab")
    if "shots_dir" in data:
        if isinstance(data["shots_dir"], str):
            app.shots_dir = os.path.expanduser(data["shots_dir"])
        else:
            bad.append("shots_dir")
    return bad


def _toml(v) -> str:
    import json
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)       # a TOML basic string is JSON's


def save(app, env: dict[str, str] | None = None) -> str:
    """Write the view as the default (`Y`); returns the file's path. Keeps the file's comments
    and the lines it does not manage; raises ValueError for a broken file (never overwritten)
    and OSError when it cannot be written."""
    import re
    import tomllib
    st = app.state
    from py_htop.ui.view import shown
    new = {"delay": max(1, round(app.interval * 10)), "sort": st.sort, "reverse": st.reverse,
           "tree": st.tree, "threads": st.threads, "tab": st.tab, "columns": list(st.columns or tuple(c.key for c in shown(st, app.snap)))}
    new["conn_sort"], new["conn_reverse"] = st.conn_sort, st.conn_reverse
    if st.conn_columns:
        new["conn_columns"] = list(st.conn_columns)
    if app.shots_dir:
        new["shots_dir"] = app.shots_dir
    p = path(env)
    try:
        with open(p, encoding="utf-8", newline="") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{p}: {e}") from None
    lines = text.splitlines(keepends=True)
    top = next((i for i, l in enumerate(lines) if l.lstrip().startswith("[")), len(lines))
    nl = "\r\n" if "\r\n" in text else "\n"
    pending = []
    for key, val in new.items():
        line_re = re.compile(rf"^(\s*{key}\s*=\s*)(\"(?:[^\"\\]|\\.)*\"|\[[^\]]*\]|[^#\s]+)(\s*#.*?)?(\r?\n)?$")
        for i in range(top):
            m = line_re.match(lines[i])
            if m:
                lines[i] = m.group(1) + _toml(val) + (m.group(3) or "") + (m.group(4) or "")
                break
        else:
            pending.append(f"{key} = {_toml(val)}{nl}")
    if pending:
        if top and not lines[top - 1].endswith("\n"):
            lines[top - 1] += nl
        lines[top:top] = pending
    out = "".join(lines)
    try:
        got = tomllib.loads(out)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{p}: {e}") from None
    if any(got.get(k) != v for k, v in new.items()):
        raise ValueError(f"{p}: an entry is not on a line of its own")
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(out)
    os.replace(tmp, p)
    return p
