"""Screenshot (`w`) and snapshot (`W`): files named py-htop-YYYYMMDD-HHMMSS[-N].<ext>, never
overwriting one (-N is added), in app.shots_dir (settings `shots_dir`; "" = the current directory).

screenshot: the screen as last drawn, `.txt` (plain) and `.ans` (with SGR colours).
snapshot:   the whole process table now (the frozen one while paused), every row and every
            field, unfiltered: `.json` (rows and the system's meters) and `.csv`.
"""
from __future__ import annotations

import csv
import json
import os
import time
from dataclasses import asdict, fields

from py_htop.term.screen import WIDE_TAIL, Style


def _base(app, exts: tuple[str, ...]) -> str:
    d = os.path.abspath(app.shots_dir or ".")
    os.makedirs(d, exist_ok=True)
    stem = os.path.join(d, "py-htop-" + time.strftime("%Y%m%d-%H%M%S"))
    n, base = 1, stem
    while any(os.path.exists(base + e) for e in exts):
        n += 1
        base = f"{stem}-{n}"
    return base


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


def screenshot(app) -> list[str]:
    base = _base(app, (".txt", ".ans"))
    paths = [base + ".txt", base + ".ans"]
    _write(paths[0], "\n".join(r.rstrip() for r in app.screen.text()) + "\n")
    _write(paths[1], ansi(app.screen))
    return paths


def snapshot(app) -> list[str]:
    """Raises ValueError before the first collection (nothing to save)."""
    from py_htop.ui import listing
    snap = app.snap
    if snap is None:
        raise ValueError("no snapshot yet")
    mem_total = snap.system.mem_total
    procs, _ = listing.visible(snap.procs, app.state.sort, app.state.reverse, "", None, False,
                               None, mem_total)
    names = [f.name for f in fields(procs[0])] if procs else []
    rows = []
    for p in procs:
        r = asdict(p)
        r["mem_pct"] = round(p.rss * 100.0 / mem_total, 2) if mem_total else 0.0
        rows.append(r)
    base = _base(app, (".json", ".csv"))
    paths = [base + ".json", base + ".csv"]
    doc = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "paused": app.state.paused,
           "collector": snap.collector, "system": asdict(snap.system), "processes": rows}
    _write(paths[0], json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    with open(paths[1], "x", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow([*names, "mem_pct"])
        for r in rows:
            w.writerow([r[n] if r[n] is not None else "" for n in [*names, "mem_pct"]])
    return paths


def message(paths: list[str]) -> str:
    from py_htop.i18n import t
    stem, ext = os.path.splitext(paths[0])
    exts = ",".join(os.path.splitext(p)[1][1:] for p in paths)
    return t("msg.saved", path=f"{stem}.{{{exts}}}")
