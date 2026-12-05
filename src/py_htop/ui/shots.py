"""Save (`w`, and `W` the same): ONE dated folder py-htop-YYYYMMDD-HHMMSS[-N]/ in app.shots_dir
(settings `shots_dir`; "" = the current directory), never overwriting (the folder is made with
exist_ok=False, -N is added on a clash), holding
    screen.txt, screen.ans    the screen as last drawn (plain; with SGR colours)
    processes.json, processes.csv   the whole process table now (the frozen one while paused),
                              every row and every field, unfiltered.
"""

from __future__ import annotations

import csv
import json
import os
import time
from dataclasses import asdict, fields

from py_htop.term.screen import WIDE_TAIL, Style


def _folder(app) -> str:
    """Make and return the new dated folder (a clash with an existing one adds -N)."""
    d = os.path.abspath(app.shots_dir or ".")
    os.makedirs(d, exist_ok=True)
    stem = os.path.join(d, "py-htop-" + time.strftime("%Y%m%d-%H%M%S"))
    n, path = 1, stem
    while True:
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            n += 1
            path = f"{stem}-{n}"


def _sgr(s: Style) -> str:
    codes = ["0"]
    if s.bold:
        codes.append("1")
    if s.underline:
        codes.append("4")
    if s.reverse:
        codes.append("7")
    for c, base in ((s.fg, 38), (s.bg, 48)):
        if c is not None:
            codes.append(f"{base};2;{c >> 16 & 255};{c >> 8 & 255};{c & 255}")
    return "\x1b[" + ";".join(codes) + "m"


def ansi(screen) -> str:
    """The screen as text with SGR colours, one reset at the end of every line."""
    out = []
    for chars, styles in zip(screen.chars, screen.styles):
        line, cur = [], None
        for ch, st in zip(chars, styles):
            if ch == WIDE_TAIL:
                continue
            if st != cur:
                line.append(_sgr(st))
                cur = st
            line.append(ch)
        out.append("".join(line) + "\x1b[0m")
    return "\n".join(out) + "\n"


def _write(path: str, text: str) -> None:
    with open(path, "x", encoding="utf-8", newline="") as f:     # "x": never overwrite
        f.write(text)


def _screen_files(app, folder: str) -> list[str]:
    paths = [os.path.join(folder, "screen.txt"), os.path.join(folder, "screen.ans")]
    _write(paths[0], "\n".join(r.rstrip() for r in app.screen.text()) + "\n")
    _write(paths[1], ansi(app.screen))
    return paths


def _table_files(app, folder: str) -> list[str]:
    from py_htop.ui import listing
    snap = app.snap
    mem_total = snap.system.mem_total
    procs, _ = listing.visible(snap.procs, app.state.sort, app.state.reverse, "", None, False,
                               None, mem_total)
    names = [f.name for f in fields(procs[0])] if procs else []
    rows = []
    for p in procs:
        r = asdict(p)
        r["mem_pct"] = round(p.rss * 100.0 / mem_total, 2) if mem_total else 0.0
        rows.append(r)
    paths = [os.path.join(folder, "processes.json"), os.path.join(folder, "processes.csv")]
    doc = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "paused": app.state.paused,
           "collector": snap.collector, "system": asdict(snap.system), "processes": rows}
    _write(paths[0], json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    with open(paths[1], "x", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow([*names, "mem_pct"])
        for r in rows:
            w.writerow([r[n] if r[n] is not None else "" for n in [*names, "mem_pct"]])
    return paths


def save(app) -> list[str]:
    """The four files in one new folder; returns their paths. Raises ValueError before the first
    collection (nothing to save: no folder is made) and OSError when it cannot write."""
    if app.snap is None:
        raise ValueError("no snapshot yet")
    folder = _folder(app)
    return _screen_files(app, folder) + _table_files(app, folder)


screenshot = snapshot = save          # the IPC's old names: the same action, the same answer


def message(paths: list[str]) -> str:
    from py_htop.i18n import t
    return t("msg.saved", path=os.path.dirname(paths[0]))
