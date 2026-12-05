"""Draws the App into its Screen: the meters header, the process list, the F-key bar, the
overlay. A plain first version over the frozen interfaces; comp-ui owns it from here."""
from __future__ import annotations

from typing import TYPE_CHECKING

from py_htop.i18n import t
from py_htop.term.screen import Style
from py_htop.term.text import fit

if TYPE_CHECKING:
    from py_htop.app import App

HEAD = Style(fg=0x000000, bg=0x5FAF5F)
SEL = Style(fg=0x000000, bg=0x5FAFD7)
BAR = Style(fg=0x5FAF5F, bold=True)
KEY = Style(fg=0x000000, bg=0x5FAFD7)
WARN = Style(fg=0xFFFFFF, bg=0xAF0000, bold=True)
OVL = Style(fg=0xFFFFFF, bg=0x303030)

SORTS = {"cpu": lambda p: p.cpu_pct, "mem": lambda p: p.rss, "pid": lambda p: p.pid,
         "user": lambda p: p.user or "", "time": lambda p: p.cpu_time,
         "command": lambda p: p.name}


def _visible(app: "App") -> list:
    st, procs = app.state, (app.snap.procs if app.snap else [])
    if st.filter:
        f = st.filter.lower()
        procs = [p for p in procs if f in p.name.lower() or f in (p.cmdline or "").lower()]
    if st.user:
        procs = [p for p in procs if p.user == st.user]
    return sorted(procs, key=SORTS.get(st.sort, SORTS["cpu"]), reverse=st.reverse)


def _bar(app: "App", x: int, y: int, label: str, frac: float, w: int, text: str) -> None:
    s = app.screen
    x = s.put(x, y, f"{label:>3}[")
    inner = max(w - len(label) - 2, 1)
    n = int(max(0.0, min(frac, 1.0)) * inner)
    s.put(x, y, "|" * n, BAR)
    s.put(x + inner - len(text), y, text)    # over the bar's end, as htop does
    s.put(x + inner, y, "]")


def _mmss(sec: float) -> str:
    m, s = divmod(sec, 60)
    return f"{int(m)}:{s:05.2f}"


def draw(app: "App") -> None:
    s, st, snap = app.screen, app.state, app.snap
    s.clear()
    y = 0
    if snap:
        sysi, half = snap.system, s.cols // 2
        for i, c in enumerate(sysi.cpu_pct):
            col, row = divmod(i, (len(sysi.cpu_pct) + 1) // 2)
            _bar(app, col * half, row, str(i), c / 100, half - 1, f"{c:.1f}%")
        y = (len(sysi.cpu_pct) + 1) // 2
        gib = 1 << 30
        _bar(app, 0, y, t("hdr.mem"), sysi.mem_used / max(sysi.mem_total, 1), half - 1,
             f"{sysi.mem_used / gib:.2f}G/{sysi.mem_total / gib:.2f}G")
        s.put(half, y, t("hdr.tasks", tasks=sysi.tasks, threads=sysi.threads, running=sysi.running))
        y += 1
        _bar(app, 0, y, t("hdr.swp"), sysi.swap_used / max(sysi.swap_total, 1), half - 1,
             f"{sysi.swap_used / gib:.2f}G/{sysi.swap_total / gib:.2f}G")
        if sysi.load:
            s.put(half, y, t("hdr.load", a=sysi.load[0], b=sysi.load[1], c=sysi.load[2]))
        y += 2
    cols = [("col.pid", 7, ">"), ("col.user", 9, "<"), ("col.pri", 4, ">"), ("col.ni", 4, ">"),
            ("col.res", 8, ">"), ("col.s", 2, ">"), ("col.cpu", 6, ">"), ("col.time", 10, ">")]
    head = "".join(fit(t(k), w - 1, a) + " " for k, w, a in cols) + t("col.command")
    s.put(0, y, fit(head, s.cols), HEAD)
    y += 1
    app.visible = vis = _visible(app)
    rows = max(s.rows - y - 1, 1)
    st.selected = max(0, min(st.selected, len(vis) - 1))
    if st.selected < st.top:
        st.top = st.selected
    elif st.selected >= st.top + rows:
        st.top = st.selected - rows + 1
    for i, p in enumerate(vis[st.top:st.top + rows]):
        idx = st.top + i
        user = p.user if p.user is not None else t("pending")
        res = "-" if p.denied else f"{p.rss / 1048576:.0f}M"
        cells = [str(p.pid), user, str(p.priority), str(p.nice), res, p.state,
                 f"{p.cpu_pct:.1f}", _mmss(p.cpu_time)]
        line = "".join(fit(v, w - 1, a) + " " for v, (k, w, a) in zip(cells, cols))
        line += p.cmdline or p.name
        style = SEL if idx == st.selected else (Style(fg=0xFFD75F) if p.pid in st.tagged else Style())
        s.put(0, y + i, fit(line, s.cols), style)
    foot = s.rows - 1
    if st.message:
        s.put(0, foot, fit(st.message, s.cols), WARN)
    else:
        x = 0
        for n, k in ((1, "key.help"), (3, "key.search"), (4, "key.filter"), (5, "key.tree"),
                     (6, "key.sort"), (7, "key.nice_minus"), (8, "key.nice_plus"),
                     (9, "key.kill"), (10, "key.quit")):
            x = s.put(x, foot, f"F{n}")
            x = s.put(x, foot, fit(t(k), 7), KEY)
    if st.overlay:
        tm = app.timings
        lines = [f"collector {tm.collector}  caps {tm.caps}",
                 f"collect {tm.collect_ms:6.2f} ms  draw {tm.draw_ms:6.2f} ms",
                 f"present {tm.present_ms:6.2f} ms  bytes {tm.bytes_out}",
                 f"frames {tm.frames}  own cpu {tm.own_cpu_pct:.1f}%"]
        w = max(len(l) for l in lines) + 2
        for i, l in enumerate(lines):
            s.put(s.cols - w - 1, 1 + i, fit(" " + l, w), OVL)
