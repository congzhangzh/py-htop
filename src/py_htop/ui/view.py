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
from py_htop.ui.columns import (ALL_BY_KEY, COLUMNS, CONN_COLUMNS, CONN_DEFAULT, DENIED_COLS, IO_COLUMNS,
                                NIC_COLUMNS,
                                pct, pid_width, time_plus)
from py_htop.ui.columns import width as col_width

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
    "net": [("F1", "key.help", "f1"), ("F10", "key.quit", "f10")],
    "menu": [("Enter", "key.select", "enter"), ("Esc", "key.cancel", "esc")],
    "affinity": [("Space", "key.toggle", "space"), ("Enter", "key.apply", "enter"),
                 ("Esc", "key.cancel", "esc")],
}

# conns = the sockets (labelled Network), network = the interfaces (labelled Adapters; its key is the one
# a saved view has always had)
TABS = (("processes", "tab.processes"), ("io", "tab.io"), ("conns", "tab.conns"), ("network", "tab.network"))

HELP = [("↑ ↓ PgUp PgDn Home End", "help.move"), ("Tab", "help.tabs"),
        ("← → ^A ^E", "help.hscroll"), ("Space", "help.tag"), ("U", "help.untag"),
        ("F3 /", "help.search"), ("F4 \\", "help.filter"), ("F5 t", "help.tree"), ("H", "help.threads"),
        ("- + *", "help.fold"), ("F6 < >", "help.sort"), ("P M T N", "help.sort_keys"),
        ("I", "help.invert"), ("F", "help.follow"), ("u", "help.user"), ("F7 ]  F8 [", "help.nice"),
        ("F9 k", "help.kill"), ("a", "help.affinity"), ("Z", "help.pause"),
        ("w W", "help.shots"), ("Y", "help.save"), ("F12 D", "help.overlay"),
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


def rate(bps: float) -> str:
    """A network rate: 1.23 MiB/s, 45.6 KiB/s, 0 B/s (three significant digits)."""
    if bps < 1024:
        return f"{int(max(bps, 0))} B/s"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        bps /= 1024
        if bps < 1000 or unit == "TiB":
            return (f"{bps:.2f}" if bps < 10 else f"{bps:.1f}" if bps < 100 else f"{bps:.0f}") \
                + f" {unit}/s"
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
    if width(text) >= inner:
        text = ""                                     # a cut number misleads: none at all
    tx = inner - width(text)
    for i in range(inner):
        if i >= tx:
            break
        s.put(x + i, y, "|" if i < n else " ", BAR)
    s.put(x + tx, y, text, BAR_TEXT)
    s.put(x + inner, y, "]", BRACKET)


WIDE = 160        # cells: from here the header has four meter columns, the GPUs in the 3rd and 4th


def _header(app: "App") -> int:
    """The meters; returns the first free row. With GPUs: on a wide terminal (WIDE cells) the
    CPU and the summary keep the left half and the GPUs the right half (two columns); on a
    narrower one the GPU rows sit under Mem and Swp. No GPU: nothing of this."""
    s, snap = app.screen, app.snap
    if snap is None or s.rows < 8:
        return 0
    sysi = snap.system
    gpus = sysi.gpus
    wide = bool(gpus) and s.cols >= WIDE
    tw = s.cols // 2 if wide else s.cols          # the width of the CPU/summary part
    half = tw // 2
    y = _cpus(app, sysi.cpu_pct, max(1, (s.rows - 6) // 3), tw)
    lw = max(3, width(t("hdr.mem")), width(t("hdr.swp")))        # Mem and Swp (メモリ: 6 cells)
    mem_text = f"{human(sysi.mem_used)}/{human(sysi.mem_total)}"
    _bar(app, 0, y, t("hdr.mem"), lw, sysi.mem_used / max(sysi.mem_total, 1), half - 1, mem_text)
    swp_text = f"{human(sysi.swap_used)}/{human(sysi.swap_total)}"
    _bar(app, 0, y + 1, t("hdr.swp"), lw, sysi.swap_used / max(sysi.swap_total, 1), half - 1,
         swp_text)
    right = [t("hdr.tasks", tasks=sysi.tasks, threads=sysi.threads, running=sysi.running)]
    if sysi.load is not None:
        right.append(t("hdr.load", a=sysi.load[0], b=sysi.load[1], c=sysi.load[2]))
    right.append(t("hdr.uptime", t=uptime(sysi.uptime)))
    if sysi.net_ok:
        right.append(t("hdr.net", rx=rate(sysi.net_rx_rate), tx=rate(sysi.net_tx_rate)))
    for i, line in enumerate(right):
        _label_line(app, half + 1, y + i, line, tw - half - 1)
    if app.state.paused:                      # in the blank row under the right-hand meters
        _label_line(app, half + 1, y + max(2, len(right)), t("hdr.paused"), tw - half - 1)
    end = y + max(2, len(right)) + 1
    if not gpus:
        return end
    cap = max(2, (s.rows - 10) // 4)          # rows the GPUs may take: the list keeps its room
    if wide:
        cw = (s.cols - tw) // 2
        n_left = math.ceil(len(gpus) / 2)
        rows = _gpus(app, gpus[:n_left], tw, 0, cw - 2, cap)
        rows = max(rows, _gpus(app, gpus[n_left:], tw + cw, n_left, s.cols - tw - cw - 1, cap))
        return max(end, rows + 1)
    rows = _gpus(app, gpus, 0, 0, half - 1, cap, y + 2, titles=False)
    return max(end, y + 2 + rows + 1)


def short_gpu(name: str, vendor: str = "other") -> str:
    """A GPU's name for one meter row: the legal marks and filler words dropped ("NVIDIA GeForce
    RTX 5070" -> "NVIDIA RTX 5070", "AMD Radeon(TM) 610M Graphics" -> "AMD 610M", "Intel(R) HD
    Graphics 500" -> "Intel HD 500"), the vendor named when the name lacks it."""
    for mark in ("(R)", "(TM)", "®", "™"):
        name = name.replace(mark, "")
    drop = {"geforce", "radeon", "graphics", "corporation", "series", "gpu", "laptop", "(tm)"}
    words = [w for w in name.split() if w.lower() not in drop]
    brand = {"nvidia": "NVIDIA", "amd": "AMD", "intel": "Intel", "apple": "Apple"}.get(vendor)
    if brand and not any(w.lower() == brand.lower() for w in words):
        words.insert(0, brand)
    return " ".join(words) or brand or name


def cut(text: str, w: int) -> str:
    """text in at most w cells; a longer one ends in "..." (three ASCII dots: the ellipsis U+2026
    is East Asian Ambiguous, two cells in a CJK terminal, so it could overflow the column)."""
    if width(text) <= w:
        return text
    if w <= 3:
        return fit(text, w)
    while text and width(text) > w - 3:
        text = text[:-1]
    return text.rstrip() + "..."


def _gpus(app: "App", gpus: list, x: int, first: int, w: int, cap: int, y0: int = 0,
          titles: bool = True) -> int:
    """GPU rows from (x, y0) in w cells. Titles (the wide layout): per card a title line with its
    name (cut with "..." when the column is narrow), then `GPU0[|||     23.5%]` and, when the
    driver gives both numbers, `VRAM[||| 1.2G/8.0G]`; the memory rows go first when the rows are
    capped. No titles (the narrow layout): one line per card, its name as the bar's label.
    Unknown use: an empty bar and N/A. Returns the rows used."""
    if not gpus or w < 14:
        return 0
    y = y0
    if not titles:
        names = [cut(short_gpu(g.name, g.vendor), max(6, w // 3)) for g in gpus]
        lw = max(width(n) for n in names)
        for g, name in zip(gpus[:cap], names):
            if g.util_pct is None:
                frac, text = 0.0, t("hdr.na")
            else:
                frac, text = g.util_pct / 100.0, f"{g.util_pct:.1f}%"
            if g.mem_used is not None and g.mem_total and w - lw - 2 >= 36:
                text += f" {human(g.mem_used)}/{human(g.mem_total)}"
            _bar(app, x, y, name, lw, frac, w, text)
            y += 1
        return y - y0
    with_mem = [bool(g.mem_used is not None and g.mem_total) for g in gpus]
    if sum(2 + m for m in with_mem) > cap:
        with_mem = [False] * len(gpus)
    lw = max(width(t("hdr.gpu", n=first + len(gpus) - 1)), width(t("hdr.vram")) if any(with_mem) else 0)
    for k, g in enumerate(gpus):
        if y - y0 + 2 > cap:
            break
        app.screen.put(x, y, fit(cut(short_gpu(g.name, g.vendor), w), w), VALUE)
        y += 1
        if g.util_pct is None:
            frac, text = 0.0, t("hdr.na")
        else:
            frac, text = g.util_pct / 100.0, f"{g.util_pct:.1f}%"
        _bar(app, x, y, t("hdr.gpu", n=first + k), lw, frac, w, text)
        y += 1
        if with_mem[k] and y - y0 < cap:
            _bar(app, x, y, t("hdr.vram"), lw, g.mem_used / g.mem_total, w,
                 f"{human(g.mem_used)}/{human(g.mem_total)}")
            y += 1
    return y - y0


BLOCKS = " ▁▂▃▄▅▆▇█"


def _cpus(app: "App", cores: list[float], max_rows: int, tw: int | None = None) -> int:
    """The CPU meters in at most max_rows rows; returns the rows used. Two columns of bars,
    several bars a row when there are many cores (tw: the cells it may use, the screen's width by default), as long as each bar keeps its label and
    three cells of bar; beyond that one cell per core (▁ to █), rows labelled by core range."""
    s, n = app.screen, len(cores)
    if n == 0:
        return 0
    tw = s.cols if tw is None else tw
    half, lab = tw // 2, len(str(n - 1))
    left_n = math.ceil(n / 2)
    for per in range(1, left_n + 1):
        rows = math.ceil(left_n / per)
        if rows > max_rows:
            continue
        bw = (half - 1) // per
        lc = max(3, lab) if per == 1 else lab
        if bw - 1 < lc + 2 + 3:
            break                                     # too narrow: the compact form
        for i, c in enumerate(cores):
            side, j = (0, i) if i < left_n else (1, i - left_n)
            row, k = divmod(j, per)
            _bar(app, side * half + k * bw, row, str(i), lc, c / 100.0, bw - 1, f"{c:.1f}%")
        return rows
    lw = len(f"{n - 1}-{n - 1}")
    per_row = max(tw - lw - 2, 1)
    rows = min(math.ceil(n / per_row), max_rows)
    for r in range(rows):
        a, b = r * per_row, min((r + 1) * per_row, n) - 1
        x = s.put(0, r, fit(f"{a}-{b}", lw, ">"), LABEL)
        x = s.put(x, r, "[", BRACKET)
        for c in cores[a:b + 1]:
            level = max(0.0, min(c, 100.0)) / 100.0
            x = s.put(x, r, BLOCKS[round(level * (len(BLOCKS) - 1))], BAR)
        s.put(x, r, "]", BRACKET)
    return rows


def _label_line(app: "App", x: int, y: int, line: str, w: int) -> None:
    """'Tasks: 300, …' with the label cyan and the values bold, htop's look."""
    head, sep, tail = line.partition(": ")
    if not sep:
        app.screen.put(x, y, fit(line, w), VALUE)
        return
    lab = head + sep
    x2 = app.screen.put(x, y, fit(lab, min(width(lab), w)), LABEL)
    app.screen.put(x2, y, fit(tail, max(w - (x2 - x), 0)), VALUE)


def shown(st, snap=None) -> list:
    """The columns drawn, in table order: those the settings file lists, else all but GPU%,
    which joins when the snapshot has a GPU and one process has a GPU % (not on macOS, not on
    a box without a GPU)."""
    if st.columns:
        return [c for c in COLUMNS if c.key in st.columns]
    if snap is not None and snap.system.gpus and any(p.gpu_pct is not None for p in snap.procs):
        return COLUMNS
    return [c for c in COLUMNS if c.key != "gpu"]


def active(st, snap=None) -> list:
    """The columns of the list on the current tab (Processes: shown(); I/O: its own)."""
    if st.tab == "conns":
        keys = st.conn_columns or CONN_DEFAULT
        return [c for c in CONN_COLUMNS if c.key in keys]
    return IO_COLUMNS if st.tab == "io" else shown(st, snap)


def sort_of(st) -> tuple[str, bool]:
    """The sort column and direction of the current list tab."""
    if st.tab == "conns":
        return st.conn_sort, st.conn_reverse
    return (st.io_sort, st.io_reverse) if st.tab == "io" else (st.sort, st.reverse)


def _tabbar(app: "App", y: int) -> None:
    """`Processes  I/O  Network`, the current tab highlighted; where each label is is kept for
    the mouse."""
    s, x = app.screen, 0
    spans = app.layout["tabs"] = []
    app.layout["tab_y"] = y
    for tab, key in TABS:
        label = " " + t(key) + " "
        x0 = x
        x = s.put(x, y, label, SEL if tab == app.state.tab else LABEL)
        spans.append((x0, x, tab))
        x += 1


def _nic_columns(app: "App", y: int) -> None:
    s = app.screen
    s.put(0, y, " " * s.cols, HEAD)
    x = -app.state.hscroll
    for title, w, align, _ in NIC_COLUMNS:
        s.put(x, y, fit(t(title), w, align), HEAD)
        x += w + 1


def _nic_row(app: "App", y: int, nic, selected: bool) -> None:
    s = app.screen
    base = SEL if selected else Style()
    if selected:
        s.put(0, y, " " * s.cols, SEL)
    x = -app.state.hscroll
    for _, w, align, cell in NIC_COLUMNS:
        text = cell(nic, w)
        style = base
        if not selected and w == 5:                      # the link state
            style = Style(fg=GREEN, bold=True) if nic.up else Style(fg=RED) if nic.up is False else DIM
        s.put(x, y, fit(text, w, align), style)
        x += w + 1


def _columns(app: "App", y: int) -> list[tuple[int, int, str]]:
    """The header row, scrolled left by state.hscroll with the rows (htop: nothing pinned);
    returns each visible column's on-screen (x0, x1, key) for the mouse."""
    s, st = app.screen, app.state
    s.put(0, y, " " * s.cols, HEAD)
    x, spans = -st.hscroll, []
    sort = sort_of(st)[0]
    for c in active(st, app.snap):
        w = col_width(c, app.pid_cells) or max(s.cols - x, 0)
        style = HEAD_SORT if c.key == sort else HEAD
        s.put(x, y, fit(t(c.title), w, c.align), style)
        x0, x1 = max(x, 0), min(x + w + 1, s.cols)
        if x1 > x0:
            spans.append((x0, x1, c.key))
        x += w + 1
        if x >= s.cols:
            break
    return spans


_CONN_STATE = {"LISTEN": Style(fg=GREEN, bold=True), "ESTABLISHED": Style(),
               "TIME_WAIT": DIM, "CLOSE_WAIT": Style(fg=YELLOW), "SYN_SENT": Style(fg=YELLOW),
               "SYN_RECV": Style(fg=YELLOW)}


def conn_reason(app: "App") -> str:
    """Why the selected socket has no owner we can act on."""
    snap = app.snap
    why = snap.system.conns_why if snap else ""
    return t("foot.conn_root") if why == "root" else t("foot.conn_own") if why == "own" else t("foot.conn_none")


def _conn_row(app: "App", y: int, r, selected: bool) -> None:
    """One socket: protocol, both ends, state, owner pid and process (and the optional bytes)."""
    s, st = app.screen, app.state
    c = r.conn
    tagged = c.pid is not None and c.pid in st.tagged
    base = SEL if selected else TAG if tagged else DIM if c.pid is None else Style()
    if selected:
        s.put(0, y, " " * s.cols, SEL)
    x = -st.hscroll
    for col in active(st, app.snap):
        text = col.cell(r, 0)
        cw = col_width(col, app.pid_cells)
        if col.key == "process":
            app.layout["cmd_x"] = x + st.hscroll
            s.put(x, y, fit(text, max(s.cols - x, 0)), base)
            return
        style = base
        if col.key == "cstate" and not selected and not tagged:
            style = _CONN_STATE.get(c.state, base) if c.pid is not None else DIM
        s.put(x, y, fit(text, cw, col.align), style)
        s.put(x + cw, y, " ", base)
        x += cw + 1
    app.layout["cmd_x"] = x + st.hscroll


def _row(app: "App", y: int, p, prefix: str, selected: bool, mem_total: int) -> None:
    """One process, scrolled left by state.hscroll (Screen.put clips both edges)."""
    s, st = app.screen, app.state
    tagged = p.pid in st.tagged
    base = SEL if selected else TAG if tagged else DIM if p.denied else Style()
    if selected:
        s.put(0, y, " " * s.cols, SEL)
    x = -st.hscroll
    for c in active(st, app.snap):
        if c.key == "command":
            break
        if p.denied and st.tab == "processes" and c.key in DENIED_COLS:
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
        cw = col_width(c, app.pid_cells)
        s.put(x, y, fit(text, cw, c.align), style)
        s.put(x + cw, y, " ", base)
        x += cw + 1
    app.layout["cmd_x"] = x + st.hscroll
    if st.tab == "processes" and "command" not in (st.columns or ("command",)):
        return
    w = max(s.cols - x, 0)
    cmd = command_text(p, prefix)
    if p.cmdline is None:
        style = base if selected or tagged else DIM
    else:
        style = base
    s.put(x, y, fit(cmd, w), style)


THREAD = Style(fg=GREEN)         # htop paints user threads green
_THREAD_CELLS = {"pid": lambda r: str(r.thread.tid), "pri": lambda r: str(r.thread.priority),
                 "s": lambda r: r.thread.state[:1], "cpu": lambda r: pct(r.thread.cpu_pct),
                 "time": lambda r: time_plus(r.thread.cpu_time)}


def _thread_row(app: "App", y: int, r, selected: bool) -> None:
    """A thread under its process: TID in the PID column, its state, CPU %, TIME+ and priority; the
    cells a thread has no value for are blank, the Command cell holds its name and why it waits."""
    s, st = app.screen, app.state
    tagged = r.pid in st.tagged
    base = SEL if selected else TAG if tagged else THREAD
    if selected:
        s.put(0, y, " " * s.cols, SEL)
    x = -st.hscroll
    for c in active(st, app.snap):
        if c.key == "command":
            break
        cell = _THREAD_CELLS.get(c.key)
        text = cell(r) if cell else ""
        style = base
        if c.key == "s" and not selected and not tagged:
            style = STATE.get(text, base)
        cw = col_width(c, app.pid_cells)
        s.put(x, y, fit(text, cw, c.align), style)
        s.put(x + cw, y, " ", base)
        x += cw + 1
    app.layout["cmd_x"] = x + st.hscroll
    if "command" not in (st.columns or ("command",)):
        return
    s.put(x, y, fit(command_text(r, ""), max(s.cols - x, 0)), base)


def command_text(p, prefix: str) -> str:
    """The Command cell's whole text (the tree prefix, then the command line or the name)."""
    if isinstance(p, listing.ThreadRow):          # its own prefix, its name, why it waits
        th = p.thread
        return p.prefix + " ".join(x for x in (th.name, th.wait) if x)
    if p.cmdline is None:
        return prefix + p.name + " " + t("pending")
    return prefix + (p.cmdline or p.name)        # "": none to read (a kernel thread)


def selected_cells(app: "App") -> int:
    """The selected row's whole width in cells, unscrolled (Ctrl+E / $: htop's selectedLen),
    for the selection as it is now, not as last drawn: keys can come several in one read."""
    st = app.state
    if not 0 <= st.selected < len(app.visible) or "cmd_x" not in app.layout:
        return 0
    p = app.visible[st.selected]
    if isinstance(p, listing.ConnRow):
        return app.layout["cmd_x"] + width(p.name or "-")
    if st.tab == "processes" and st.columns and "command" not in st.columns:
        return app.layout["cmd_x"]            # no Command column: the row ends where it began
    return app.layout["cmd_x"] + width(command_text(p, app.layout.get("prefix", {}).get(p.pid, "")))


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


def _buttons(app: "App") -> list[tuple[str, str, str]]:
    """Our own keys, as buttons after F1-F10: (label, i18n key, key sent when clicked)."""
    return [("Z", "key.resume" if app.state.paused else "key.pause", "Z"),
            ("w", "key.save_info", "w"), ("Y", "key.save_view", "Y"),
            ("D", "key.stats", "D"), ("H", "key.threads", "H")]


def _span(entries: list[tuple[str, str, str]]) -> list[int]:
    """The cells each entry takes in the bar (label, then its name in at least 6 cells)."""
    return [width(label) + max(6, width(t(key))) for label, key, _ in entries]


MIN_ROWS_2LINES = 16      # below this the list keeps its room: the buttons stay on one line or drop


def foot_plan(app: "App") -> tuple[int, int, int]:
    """(bottom lines, buttons on the F-key line, buttons on the second line): in the list the
    F-keys come first and our buttons follow on the same line when ALL fit with a gap; else they
    go on a second bottom line (while the screen is tall enough), as many whole buttons as fit,
    the last ones dropped; on a short screen, whole buttons after the F-keys as far as they fit."""
    s, st = app.screen, app.state
    if st.mode != "list":
        return 1, 0, 0
    fk = FKEYS["net" if st.tab == "network" else "list"]
    fend = sum(_span(fk))
    spans = [w + 1 for w in _span(_buttons(app))]      # a blank cell after each button

    def fits(room: int) -> int:
        n, used = 0, 0
        for w in spans:
            if used + w > room:
                break
            used += w
            n += 1
        return n
    note = _note(app, reason=False)
    extra = width(note) + 2 if note else 0                       # the note keeps its place
    if st.tab == "conns":    # the selected socket's reason comes and goes: room for the longest
        extra += max(width(t("foot.conn_root")), width(t("foot.conn_none"))) + 2
    if st.tab == "io":       # the selected row's reason comes and goes as the selection moves: room for
        extra += max(width(t("foot.io_denied")), width(t("foot.io_na"))) + 2   # the longest, so the bar never jumps
    room = s.cols - fend - 1 - extra
    if sum(spans) <= room:
        return 1, len(spans), 0
    if s.rows >= MIN_ROWS_2LINES:
        return 2, 0, fits(s.cols)
    return 1, fits(room), 0


def io_reason(p) -> str:
    """Why the selected process has no I/O numbers ("" when it has them)."""
    if p.io_read is not None or p.io_write is not None:
        return ""
    return t({"denied": "foot.io_denied", "n/a": "foot.io_na"}.get(p.io_why, "foot.io_na"))


def thread_note(app: "App") -> str:
    """With H on and a thread row selected: that F7 F8 F9 a act on its process; with a process whose
    threads could not be read: that they could not."""
    st = app.state
    if st.tab == "conns" and 0 <= st.selected < len(app.visible):     # a socket acts on its owner
        pid = app.visible[st.selected].pid
        return t("foot.conn_proc", pid=pid) if pid is not None else ""
    if st.tab != "processes" or not st.threads or not 0 <= st.selected < len(app.visible):
        return ""
    sel = app.visible[st.selected]
    if isinstance(sel, listing.ThreadRow):
        return t("foot.thread_proc", pid=sel.pid)
    return t("foot.thread_na") if sel.thread_list is None and sel.threads > 1 else ""


def _note(app: "App", reason: bool = True) -> str:
    """What is narrowing the list or missing from it, for the right of the F-key line (reason=False:
    without the selected row's I/O reason, which foot_plan keeps room for on its own)."""
    st, notes = app.state, []
    if reason and st.tab == "io" and 0 <= st.selected < len(app.visible):
        why = io_reason(app.visible[st.selected])
        if why:
            notes.append(why)
    if st.tab == "conns" and app.snap is not None and app.snap.system.conns is not None:
        sy = app.snap.system
        if sy.conns_why == "own":
            notes.append(t("foot.conn_own"))
        elif reason and 0 <= st.selected < len(app.visible) and app.visible[st.selected].pid is None:
            notes.append(conn_reason(app))
        if sy.conns_bytes_why and any(c.key in ("crx", "ctx", "crxs", "ctxs") for c in active(st, app.snap)):
            notes.append(t("foot.conn_bytes_admin" if sy.conns_bytes_why == "admin" else "foot.conn_bytes_os"))
    if st.filter:
        notes.append(t("foot.filtered", text=st.filter))
    if st.user is not None:
        notes.append(t("foot.user", user=st.user))
    if st.tagged:
        notes.append(t("foot.tagged", n=len(st.tagged)))
    return "  ".join(notes)


def _button_bar(app: "App", x: int, y: int, entries: list[tuple[str, str, str]]) -> int:
    """The buttons in the F-bar's style; where each is goes to layout["kbtn"] for the mouse."""
    s = app.screen
    spans = app.layout.setdefault("kbtn", [])
    for label, key, send in entries:
        x0 = x
        x = s.put(x, y, label, FKEY)
        name = t(key)
        on = send == "H" and app.state.threads          # like Pause/Resume, it shows its state: lit while on
        x = s.put(x, y, fit(name, max(6, width(name))), TAG if on else KEY)
        spans.append((x0, x, y, send))
        x += 1
    return x


def _footer(app: "App") -> None:
    s, st = app.screen, app.state
    nlines, n1, n2 = foot_plan(app)
    y = s.rows - nlines
    app.layout["fkeys_y"] = y
    for k in range(nlines):
        s.put(0, y + k, " " * s.cols)
    end = 0                                           # where the last bottom line's content ends
    if n2:
        end = _button_bar(app, 0, s.rows - 1, _buttons(app)[:n2])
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
    if mode == "list" and st.tab == "network":
        mode = "net"
    x = _fkeys(app, y, FKEYS.get(mode, FKEYS["list"]))
    if n1:
        x = _button_bar(app, x + 1, y, _buttons(app)[:n1])
    if not n2:
        end = x
    # the thread note takes the room left on the last bottom line, only whole (never moves a button)
    note = _note(app)                 # what is narrowing the list: a filtered view never looks like missing processes
    tn = thread_note(app)
    if tn and (n2 or not note) and s.cols - width(tn) > end:
        s.put(s.cols - width(tn), s.rows - 1, tn, TAG)
    if note and x < s.cols - 2:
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
        return [t(ALL_BY_KEY[k].title) for k in items]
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


def _network(app: "App", y: int) -> None:
    """The Network tab's rows: its own selection and scroll, drawn under the header at y."""
    s, st = app.screen, app.state
    nics = app.snap.system.nics if app.snap else []
    rows = max(s.rows - y - foot_plan(app)[0], 1)
    app.layout["list_y"], app.layout["list_rows"] = y, rows
    st.net_selected = max(0, min(st.net_selected, len(nics) - 1))
    if st.net_selected < st.net_top:
        st.net_top = st.net_selected
    elif st.net_selected >= st.net_top + rows:
        st.net_top = st.net_selected - rows + 1
    st.net_top = max(0, min(st.net_top, max(len(nics) - rows, 0)))
    for i, nic in enumerate(nics[st.net_top:st.net_top + rows]):
        _nic_row(app, y + i, nic, st.net_top + i == st.net_selected)
    if not nics:
        s.put(1, y, t("net.none"), DIM)
    _footer(app)
    if st.overlay:
        _overlay(app)


def draw(app: "App") -> None:
    s, st, snap = app.screen, app.state, app.snap
    s.clear()
    app.layout = {}
    if st.mode == "help":
        _help(app)
        return
    y = _header(app)
    app.pid_cells = pid_width(snap.procs if snap else [], st.threads and st.tab == "processes")
    if snap is not None and s.rows >= 8:
        _tabbar(app, y)
        y += 1
    app.layout["head_y"] = y
    if st.tab == "network":
        app.visible, app.layout["prefix"], app.layout["cols"] = [], {}, []
        _nic_columns(app, y)
        _network(app, y + 1)
        return
    app.layout["cols"] = _columns(app, y)
    y += 1
    mem_total = snap.system.mem_total if snap else 0
    sort, reverse = sort_of(st)
    if st.tab == "conns":
        conns = snap.system.conns if snap else None
        vis, prefix = listing.conn_rows(conns or [], snap.procs if snap else [], sort, reverse, st.filter), {}
        if not vis:
            s.put(1, y, t("net.no_conns" if not st.filter else "net.no_match"), DIM)
    else:
        vis, prefix = listing.visible(snap.procs if snap else [], sort, reverse, st.filter,
                                      st.user, st.tree, st.folded, mem_total,
                                      st.threads and st.tab == "processes")
    app.visible = vis
    rows = max(s.rows - y - foot_plan(app)[0], 1)
    app.layout["list_y"], app.layout["list_rows"] = y, rows
    # htop: the bar stays on its row while the list moves under it (a re-sort too); F follows
    # one process until you move (menus fix their targets when they open: keys.py)
    if st.follow is not None:
        for i, p in enumerate(vis):
            if p.pid == st.follow:
                st.selected = i
                break
        else:
            st.follow = None             # it ended: stop following
    st.selected = max(0, min(st.selected, len(vis) - 1))
    if st.selected < st.top:
        st.top = st.selected
    elif st.selected >= st.top + rows:
        st.top = st.selected - rows + 1
    st.top = max(0, min(st.top, max(len(vis) - rows, 0)))
    app.layout["prefix"] = prefix
    for i, p in enumerate(vis[st.top:st.top + rows]):
        if isinstance(p, listing.ConnRow):
            _conn_row(app, y + i, p, st.top + i == st.selected)
        elif isinstance(p, listing.ThreadRow):
            _thread_row(app, y + i, p, st.top + i == st.selected)
        else:
            _row(app, y + i, p, prefix.get(p.pid, ""), st.top + i == st.selected, mem_total)
    if st.mode in ("sort", "signal", "user", "affinity"):
        _menu(app, y - 1)
    _footer(app)
    if st.overlay:
        _overlay(app)
