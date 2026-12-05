"""Draws the App into its Screen, as htop: the meters header (a bar per core in two columns,
memory, swap; tasks, load average, uptime), the process list, the F-key bar or the footer's
input line and messages, the menus (sort, signal, user, affinity), the help and the overlay.

Every width is in cells (term.text.fit / width), never characters. Where things land is kept
in app.layout so the mouse (keys.py) hits what was drawn.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from py_htop.i18n import t
from py_htop.term.screen import Style
from py_htop.term.text import fit, width
from py_htop.ui import listing
from py_htop.ui.columns import BY_KEY, COLUMNS, DENIED_COLS

if TYPE_CHECKING:
    from py_htop.app import App

# htop's default colour scheme, in 24-bit (the renderer falls back to 256 colours)
CYAN, GREEN, RED, YELLOW, MAGENTA, BLUE = 0x00AFAF, 0x5FAF00, 0xD70000, 0xD7AF00, 0xAF00AF, 0x0087D7
GREY = 0x8A8A8A
LABEL = Style(fg=CYAN)
BRACKET = Style(bold=True)
BAR = Style(fg=GREEN)
BAR_TEXT = Style(fg=GREY)
VALUE = Style(bold=True)
HEAD = Style(fg=0x000000, bg=GREEN)
HEAD_SORT = Style(fg=0x000000, bg=CYAN)
SEL = Style(fg=0x000000, bg=CYAN)
TAG = Style(fg=YELLOW, bold=True)
DIM = Style(fg=GREY)
KEY = Style(fg=0x000000, bg=CYAN)
FKEY = Style()
WARN = Style(fg=0xFFFFFF, bg=RED, bold=True)
OVL = Style(fg=0xFFFFFF, bg=0x303030)
PANEL = Style(fg=0x000000, bg=GREEN)
INPUT = Style(fg=0x000000, bg=CYAN)
STATE = {"R": Style(fg=GREEN, bold=True), "D": Style(fg=RED, bold=True),
         "Z": Style(fg=MAGENTA, bold=True), "T": Style(fg=RED)}

# the F-key bar per mode: (label, i18n key, the key it sends when clicked)
FKEYS = {
    "list": [("F1", "key.help", "f1"), ("F3", "key.search", "f3"), ("F4", "key.filter", "f4"),
             ("F5", "key.tree", "f5"), ("F6", "key.sort", "f6"), ("F7", "key.nice_minus", "f7"),
             ("F8", "key.nice_plus", "f8"), ("F9", "key.kill", "f9"), ("F10", "key.quit", "f10")],
    "menu": [("Enter", "key.select", "enter"), ("Esc", "key.cancel", "esc")],
    "affinity": [("Space", "key.toggle", "space"), ("Enter", "key.apply", "enter"),
                 ("Esc", "key.cancel", "esc")],
}

HELP = [("↑ ↓ PgUp PgDn Home End", "help.move"), ("Space", "help.tag"), ("U", "help.untag"),
        ("F3 /", "help.search"), ("F4 \\", "help.filter"), ("F5 t", "help.tree"),
        ("- + *", "help.fold"), ("F6 < >", "help.sort"), ("P M T N", "help.sort_keys"),
        ("I", "help.invert"), ("u", "help.user"), ("F7 ]  F8 [", "help.nice"),
        ("F9 k", "help.kill"), ("a", "help.affinity"), ("F12 D", "help.overlay"),
        ("F1 h ?", "help.help"), ("F10 q", "help.quit"), ("@help.mouse_keys", "help.mouse")]


def human(b: float) -> str:
    """A meter's number, htop's way: three significant digits and a unit (742M, 5.71G, 15.5G);
    nothing at all is 0K."""
    if b <= 0:
        return "0K"
    for unit in ("K", "M", "G", "T", "P"):
        b /= 1024
        if b < 1000 or unit == "P":
            return (f"{b:.2f}" if b < 10 else f"{b:.1f}" if b < 100 else f"{b:.0f}") + unit
    return "?"


def uptime(sec: float) -> str:
    d, rest = divmod(int(sec), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    hms = f"{h:02d}:{m:02d}:{s:02d}"
    if d == 0:
        return hms
    return (t("hdr.day") if d == 1 else t("hdr.days", n=d)) + ", " + hms


def _bar(app: "App", x: int, y: int, label: str, lw: int, frac: float, w: int, text: str) -> None:
    """`label[|||||     text]` in w cells, as htop's bar meters."""
    s = app.screen
    x = s.put(x, y, fit(label, lw, ">"), LABEL)
    x = s.put(x, y, "[", BRACKET)
    inner = max(w - lw - 2, 1)
    n = round(max(0.0, min(frac, 1.0)) * inner)
    text = fit(text, min(width(text), inner))
    tx = inner - width(text)
    for i in range(inner):
        if i >= tx:
            break
        s.put(x + i, y, "|" if i < n else " ", BAR)
    s.put(x + tx, y, text, BAR_TEXT)
    s.put(x + inner, y, "]", BRACKET)


def _header(app: "App") -> int:
    """The meters; returns the first free row."""
    s, snap = app.screen, app.snap
    if snap is None or s.rows < 8:
        return 0
    sysi = snap.system
    half = s.cols // 2
    cores = sysi.cpu_pct
    n = len(cores)
    # cores per row in each half: one, unless they would take more than a third of the screen
    max_rows = max(1, (s.rows - 6) // 3)
    per = max(1, math.ceil(n / (2 * max_rows)))
    rows_l = math.ceil(math.ceil(n / 2) / per) if n else 0
    lc = max(3, len(str(n - 1)) if n else 1)                     # the cores' labels
    lw = max(3, width(t("hdr.mem")), width(t("hdr.swp")))        # Mem and Swp (メモリ: 6 cells)
    left_n = math.ceil(n / 2)
    for i, c in enumerate(cores):
        side, j = (0, i) if i < left_n else (1, i - left_n)
        row, k = divmod(j, per)
        bw = (half - 1) // per
        _bar(app, side * half + k * bw, row, str(i), lc if per == 1 else len(str(n - 1)),
             c / 100.0, bw - 1, f"{c:.1f}%")
    y = rows_l
    mem_text = f"{human(sysi.mem_used)}/{human(sysi.mem_total)}"
    _bar(app, 0, y, t("hdr.mem"), lw, sysi.mem_used / max(sysi.mem_total, 1), half - 1, mem_text)
    swp_text = f"{human(sysi.swap_used)}/{human(sysi.swap_total)}"
    _bar(app, 0, y + 1, t("hdr.swp"), lw, sysi.swap_used / max(sysi.swap_total, 1), half - 1,
         swp_text)
    right = [t("hdr.tasks", tasks=sysi.tasks, threads=sysi.threads, running=sysi.running)]
    if sysi.load is not None:
        right.append(t("hdr.load", a=sysi.load[0], b=sysi.load[1], c=sysi.load[2]))
    right.append(t("hdr.uptime", t=uptime(sysi.uptime)))
    for i, line in enumerate(right):
        _label_line(app, half + 1, y + i, line, s.cols - half - 1)
    return y + max(2, len(right)) + 1


def _label_line(app: "App", x: int, y: int, line: str, w: int) -> None:
    """'Tasks: 300, …' with the label cyan and the values bold, htop's look."""
    head, sep, tail = line.partition(": ")
    if not sep:
        app.screen.put(x, y, fit(line, w), VALUE)
        return
    lab = head + sep
    x2 = app.screen.put(x, y, fit(lab, min(width(lab), w)), LABEL)
    app.screen.put(x2, y, fit(tail, max(w - (x2 - x), 0)), VALUE)


def _columns(app: "App", y: int) -> list[tuple[int, int, str]]:
    """The header row; returns each column's (x0, x1, key) for the mouse."""
    s, st = app.screen, app.state
    s.put(0, y, " " * s.cols, HEAD)
    x, spans = 0, []
    for c in COLUMNS:
        w = c.width or max(s.cols - x, 0)
        style = HEAD_SORT if c.key == st.sort else HEAD
        s.put(x, y, fit(t(c.title), w, c.align), style)
        spans.append((x, min(x + w + 1, s.cols), c.key))
        x += w + 1
        if x >= s.cols:
            break
    return spans


def _row(app: "App", y: int, p, prefix: str, selected: bool, mem_total: int) -> None:
    s, st = app.screen, app.state
    tagged = p.pid in st.tagged
    base = SEL if selected else TAG if tagged else DIM if p.denied else Style()
    if selected:
        s.put(0, y, " " * s.cols, SEL)
    x = 0
    for c in COLUMNS:
        if c.key == "command":
            break
        if p.denied and c.key in DENIED_COLS:
            text = "-"
        elif c.key == "user" and p.user is None:
            text = t("pending")
        else:
            text = c.cell(p, mem_total)
        style = base
        if not selected and not tagged:
            if c.key == "s":
                style = STATE.get(text, base)
            elif c.key == "user" and p.user is None:
                style = DIM
        x = s.put(x, y, fit(text, c.width, c.align), style)
        x = s.put(x, y, " ", base)
    w = max(s.cols - x, 0)
    if p.cmdline is None:
        cmd = prefix + p.name + " " + t("pending")
        style = base if selected or tagged else DIM
    else:
        cmd = prefix + (p.cmdline or p.name)      # "": none to read (a kernel thread)
        style = base
    s.put(x, y, fit(cmd, w), style)


def _fkeys(app: "App", y: int, entries: list[tuple[str, str, str]], x: int = 0) -> int:
    s = app.screen
    spans = app.layout.setdefault("fkeys", [])
    for label, key, send in entries:
        x0 = x
        x = s.put(x, y, label, FKEY)
        name = t(key)
        x = s.put(x, y, fit(name, max(6, width(name))), KEY)
        spans.append((x0, x, send))
        if x >= s.cols:
            break
    return x


def _footer(app: "App") -> None:
    s, st = app.screen, app.state
    y = s.rows - 1
    s.put(0, y, " " * s.cols)
    if st.mode in ("search", "filter"):
        label = t("foot.search") if st.mode == "search" else t("foot.filter")
        text = st.search if st.mode == "search" else st.filter
        x = _fkeys(app, y, [("Enter", "key.done", "enter"), ("Esc", "key.cancel", "esc")]
                   + ([("F3", "key.next", "f3")] if st.mode == "search" else []))
        x = s.put(x + 1, y, label, LABEL)
        x = s.put(x, y, fit(text, max(s.cols - x - 1, 0)), Style(bold=True))
        s.put(x, y, " ", INPUT)                       # where the next character goes
        if st.message:
            s.put(max(s.cols - width(st.message) - 1, x + 2), y, st.message, WARN)
        return
    if st.message:
        s.put(0, y, fit(st.message, s.cols), WARN)
        return
    mode = "menu" if st.mode in ("sort", "signal", "user") else st.mode
    x = _fkeys(app, y, FKEYS.get(mode, FKEYS["list"]))
    # what is narrowing the list, so a filtered view never looks like missing processes
    notes = []
    if st.filter:
        notes.append(t("foot.filtered", text=st.filter))
    if st.user is not None:
        notes.append(t("foot.user", user=st.user))
    if st.tagged:
        notes.append(t("foot.tagged", n=len(st.tagged)))
    if notes and x < s.cols - 2:
        note = "  ".join(notes)
        s.put(max(x + 1, s.cols - width(note)), y, fit(note, max(s.cols - x - 1, 0)), TAG)


def _menu(app: "App", top: int) -> None:
    """The open menu as a panel on the left, over the list (htop puts it there too)."""
    s, st = app.screen, app.state
    title = {"sort": "menu.sort", "signal": "menu.signal", "user": "menu.user",
             "affinity": "menu.affinity"}[st.mode]
    labels = _menu_labels(app)
    w = min(max([width(t(title))] + [width(l) for l in labels]) + 2, max(s.cols, 1))
    w = max(w, 16)
    height = max(s.rows - top - 1, 2)
    s.put(0, top, fit(" " + t(title), w), PANEL)
    rows = height - 1
    first = max(0, min(st.menu - rows // 2, len(labels) - rows))
    app.layout["menu"] = (0, top + 1, w, first)
    for i in range(rows):
        y = top + 1 + i
        idx = first + i
        if idx >= len(labels):
            s.put(0, y, " " * w)
            continue
        style = SEL if idx == st.menu else Style()
        s.put(0, y, fit(" " + labels[idx], w), style)
    s.put(w, top, " ", Style())  # a gap between the panel and the list


def _menu_labels(app: "App") -> list[str]:
    st, items = app.state, app.menu_items
    if st.mode == "sort":
        return [t(BY_KEY[k].title) for k in items]
    if st.mode == "signal":
        return [(f"{sig.number:>2} " if sig.number > 0 else "") + t(sig.key) for sig in items]
    if st.mode == "user":
        return [t("menu.all_users") if u is None else u for u in items]
    if st.mode == "affinity":
        return [("[x] " if on else "[ ] ") + t("menu.cpu", n=i) for i, on in enumerate(app.affinity)]
    return []


def _help(app: "App") -> None:
    s = app.screen
    s.clear()
    s.put(0, 0, fit(" " + t("help.title"), s.cols), HEAD)
    y = 2
    keys = [t(k[1:]) if k.startswith("@") else k for k, _ in HELP]   # "@": an i18n key
    kw = max(width(k) for k in keys) + 2
    for k, (_, key) in zip(keys, HELP):
        if y >= s.rows - 2:
            break
        x = s.put(1, y, fit(k, kw), Style(fg=CYAN, bold=True))
        s.put(x, y, fit(t(key), max(s.cols - x, 0)))
        y += 1
    s.put(1, s.rows - 1, fit(t("help.close"), s.cols - 1), DIM)


def _overlay(app: "App") -> None:
    s, tm = app.screen, app.timings
    lines = [f"collector {tm.collector}  caps {tm.caps}",
             f"collect {tm.collect_ms:6.2f} ms  draw {tm.draw_ms:6.2f} ms",
             f"present {tm.present_ms:6.2f} ms  bytes {tm.bytes_out}",
             f"frames {tm.frames}  own cpu {tm.own_cpu_pct:.1f}%",
             f"procs {len(app.snap.procs) if app.snap else 0}  shown {len(app.visible)}"]
    w = min(max(width(l) for l in lines) + 2, s.cols)
    for i, l in enumerate(lines):
        s.put(max(s.cols - w - 1, 0), 1 + i, fit(" " + l, w), OVL)


def draw(app: "App") -> None:
    s, st, snap = app.screen, app.state, app.snap
    s.clear()
    app.layout = {}
    if st.mode == "help":
        _help(app)
        return
    y = _header(app)
    app.layout["head_y"] = y
    app.layout["cols"] = _columns(app, y)
    y += 1
    mem_total = snap.system.mem_total if snap else 0
    vis, prefix = listing.visible(snap.procs if snap else [], st.sort, st.reverse, st.filter,
                                  st.user, st.tree, st.folded, mem_total)
    app.visible = vis
    rows = max(s.rows - y - 1, 1)
    app.layout["list_y"], app.layout["list_rows"] = y, rows
    if st.follow is not None:            # keep the same process selected as the list moves
        for i, p in enumerate(vis):
            if p.pid == st.follow:
                st.selected = i
                break
    st.selected = max(0, min(st.selected, len(vis) - 1))
    st.follow = vis[st.selected].pid if vis else None
    if st.selected < st.top:
        st.top = st.selected
    elif st.selected >= st.top + rows:
        st.top = st.selected - rows + 1
    st.top = max(0, min(st.top, max(len(vis) - rows, 0)))
    for i, p in enumerate(vis[st.top:st.top + rows]):
        _row(app, y + i, p, prefix.get(p.pid, ""), st.top + i == st.selected, mem_total)
    if st.mode in ("sort", "signal", "user", "affinity"):
        _menu(app, y - 1)
    _footer(app)
    if st.overlay:
        _overlay(app)
