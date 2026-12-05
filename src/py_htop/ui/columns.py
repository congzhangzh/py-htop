"""htop's process columns: the header, the width in cells, how a cell reads, how it sorts.

Each formatter returns a string that fits its width; view.py lays them out by cells
(term.text.fit), so a CJK user name or command never shifts the table.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from py_htop.model import Nic, Proc
from py_htop.term.text import fit
from py_htop.term.text import width as text_width


def mem(b: int) -> str:
    """htop's memory cell: KiB below 100000, M below 10000 MiB, then G (one decimal below
    100), then T: at most five characters, so it fits its six cells."""
    kib = b // 1024
    if kib < 100_000:
        return str(kib)
    mib = kib // 1024
    if mib < 10_000:
        return f"{mib}M"
    gib = mib / 1024
    if gib < 1000:
        return f"{gib:.1f}G" if gib < 100 else f"{gib:.0f}G"
    return f"{gib / 1024:.1f}T"


def time_plus(sec: float) -> str:
    """htop's TIME+: M:SS.hh under an hour, then HhMM:SS, then Hh (100 hours and more)."""
    if sec < 0:
        sec = 0.0
    total = int(sec)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    if h == 0:
        return f"{m}:{s:02d}.{int(sec * 100) % 100:02d}"
    if h < 100:
        return f"{h}h{m:02d}:{s:02d}"
    return f"{h}h"


def short_user(user: str | None) -> str:
    """The name without a Windows domain ("NT AUTHORITY\\SYSTEM" -> "SYSTEM", "PC\\me" -> "me"),
    so nine cells show the name itself; the menu and the filter keep the full one."""
    return (user or "").rpartition("\\")[2]


def pct(v: float) -> str:
    """CPU% / MEM%: one decimal below 100, none above (htop)."""
    return f"{v:.1f}" if v < 99.95 else f"{v:.0f}"


@dataclass(frozen=True, slots=True)
class Column:
    key: str                                    # the sort key, also State.sort
    title: str                                  # i18n key of the header
    width: int                                  # cells, without the separating space
    align: str                                  # "<" or ">"
    cell: Callable[[Proc, int], str]            # (proc, mem_total) -> text
    sort: Callable[[Proc, int], object]
    numeric: bool = True                        # the first press sorts high to low


def _mem_pct(p: Proc, total: int) -> float:
    return p.rss * 100.0 / total if total else 0.0


COLUMNS: list[Column] = [
    Column("pid", "col.pid", 7, ">", lambda p, _: str(p.pid), lambda p, _: p.pid, numeric=False),
    Column("user", "col.user", 9, "<", lambda p, _: short_user(p.user),
           lambda p, _: p.user or "", numeric=False),
    Column("pri", "col.pri", 3, ">", lambda p, _: str(p.priority), lambda p, _: p.priority),
    Column("ni", "col.ni", 3, ">", lambda p, _: str(p.nice), lambda p, _: p.nice),
    Column("virt", "col.virt", 6, ">", lambda p, _: mem(p.vms), lambda p, _: p.vms),
    Column("res", "col.res", 6, ">", lambda p, _: mem(p.rss), lambda p, _: p.rss),
    Column("s", "col.s", 1, "<", lambda p, _: p.state[:1], lambda p, _: p.state, numeric=False),
    Column("cpu", "col.cpu", 5, ">", lambda p, _: pct(p.cpu_pct), lambda p, _: p.cpu_pct),
    Column("mem", "col.mem", 5, ">", lambda p, t: pct(_mem_pct(p, t)), lambda p, _: p.rss),
    Column("gpu", "col.gpu", 5, ">", lambda p, _: "-" if p.gpu_pct is None else pct(p.gpu_pct),
           lambda p, _: -1.0 if p.gpu_pct is None else p.gpu_pct),
    Column("time", "col.time", 9, ">", lambda p, _: time_plus(p.cpu_time),
           lambda p, _: p.cpu_time),
    Column("command", "col.command", 0, "<", lambda p, _: p.cmdline or p.name,
           lambda p, _: (p.cmdline or p.name).lower(), numeric=False),
]
BY_KEY = {c.key: c for c in COLUMNS}


def size(b: int | float | None) -> str:
    """A byte count for the I/O and Network tabs: 0B, 512B, 1.5K, 23.4M, 1.02G (three significant
    digits, K = KiB); None (unknown) is an ASCII "-" (one cell: U+2014 is two in a CJK terminal)."""
    if b is None:
        return "-"
    b = max(float(b), 0.0)
    if b < 1024:
        return f"{int(b)}B"
    for unit in "KMGTP":
        b /= 1024
        if b < 1000 or unit == "P":
            return (f"{b:.2f}" if b < 10 else f"{b:.1f}" if b < 100 else f"{b:.0f}") + unit
    return "?"


def per_s(b: float | None) -> str:
    return "-" if b is None else size(b) + "/s"


def _none_low(v):
    return -1.0 if v is None else v


# the I/O tab: the same process list, the columns that matter for disk (and other) I/O; pid, user
# and command are the process columns themselves, so the sort keys agree across the tabs
IO_COLUMNS: list[Column] = [
    BY_KEY["pid"], BY_KEY["user"],
    Column("rrate", "col.rrate", 10, ">", lambda p, _: per_s(p.io_read_rate),
           lambda p, _: _none_low(p.io_read_rate)),
    Column("wrate", "col.wrate", 10, ">", lambda p, _: per_s(p.io_write_rate),
           lambda p, _: _none_low(p.io_write_rate)),
    Column("rtotal", "col.rtotal", 8, ">", lambda p, _: size(p.io_read),
           lambda p, _: _none_low(p.io_read)),
    Column("wtotal", "col.wtotal", 8, ">", lambda p, _: size(p.io_write),
           lambda p, _: _none_low(p.io_write)),
    BY_KEY["command"],
]
IO_BY_KEY = {c.key: c for c in IO_COLUMNS}


def endpoint(addr: str, port: int, w: int) -> str:
    """`addr:port` (IPv6 as `[addr]:port`) in w cells: the address is cut (marked ~), never the port. A
    socket with no peer reads `*:*`; one bound to every address, `*:port`."""
    if not addr or addr in ("0.0.0.0", "::"):
        return f"*:{port}" if port else "*:*"
    tail = f":{port}"
    head = f"[{addr}]" if ":" in addr else addr
    if text_width(head + tail) <= w:
        return head + tail
    return fit(head, max(w - len(tail) - 1, 1)).rstrip() + "~" + tail


def _cnone(v):
    return -1 if v is None else v


def conn_pid_text(c) -> str:
    return "-" if c.pid is None else str(c.pid)


# the Network tab (connections): one row per socket (a ConnRow of listing.py); the keys differ from the
# process tab's ("cpid", not "pid") so the sort of each tab stays its own
CONN_COLUMNS: list[Column] = [
    Column("proto", "col.proto", 5, "<", lambda r, _: r.conn.proto, lambda r, _: r.conn.proto, numeric=False),
    Column("local", "col.local", 25, "<", lambda r, _: endpoint(r.conn.laddr, r.conn.lport, 25),
           lambda r, _: (r.conn.lport, r.conn.laddr), numeric=False),
    Column("remote", "col.remote", 25, "<", lambda r, _: endpoint(r.conn.raddr, r.conn.rport, 25),
           lambda r, _: (r.conn.rport, r.conn.raddr), numeric=False),
    Column("cstate", "col.cstate", 12, "<", lambda r, _: r.conn.state or "-", lambda r, _: r.conn.state,
           numeric=False),
    Column("cpid", "col.pid", 7, ">", lambda r, _: conn_pid_text(r.conn),
           lambda r, _: (r.conn.pid is None, r.conn.pid or 0), numeric=False),
    Column("process", "col.process", 0, "<", lambda r, _: r.name or "-", lambda r, _: r.name.lower(),
           numeric=False),
    Column("crxs", "col.rxs", 10, ">", lambda r, _: per_s(r.conn.rx_rate), lambda r, _: _cnone(r.conn.rx_rate)),
    Column("ctxs", "col.txs", 10, ">", lambda r, _: per_s(r.conn.tx_rate), lambda r, _: _cnone(r.conn.tx_rate)),
    Column("crx", "col.rxtotal", 8, ">", lambda r, _: size(r.conn.rx), lambda r, _: _cnone(r.conn.rx)),
    Column("ctx", "col.txtotal", 8, ">", lambda r, _: size(r.conn.tx), lambda r, _: _cnone(r.conn.tx)),
]
CONN_BY_KEY = {c.key: c for c in CONN_COLUMNS}
CONN_DEFAULT = ("proto", "local", "remote", "cstate", "cpid", "process")   # the bandwidth ones are optional
ALL_BY_KEY = {**BY_KEY, **IO_BY_KEY, **CONN_BY_KEY}      # every sort key of the list tabs


def addr_text(addrs: list[str], w: int) -> str:
    """The first address, then "+N" when there are more (the +N is never cut: the address is)."""
    if not addrs:
        return ""
    more = f" +{len(addrs) - 1}" if len(addrs) > 1 else ""
    return fit(addrs[0], max(w - len(more), 1)).rstrip() + more


# the Network tab: one row per interface (title i18n key, width, align, cell(nic, width) -> text)
NIC_COLUMNS: list[tuple[str, int, str, Callable[[Nic, int], str]]] = [
    ("col.nic", 12, "<", lambda n, w: n.name),
    ("col.addr", 26, "<", lambda n, w: addr_text(n.addrs, w)),
    ("col.link", 5, "<", lambda n, w: "?" if n.up is None else ("up" if n.up else "down")),
    ("col.rxs", 10, ">", lambda n, w: per_s(n.rx_rate)),
    ("col.txs", 10, ">", lambda n, w: per_s(n.tx_rate)),
    ("col.rx", 8, ">", lambda n, w: size(n.rx)),
    ("col.tx", 8, ">", lambda n, w: size(n.tx)),
    ("col.speed", 9, ">", lambda n, w: f"{n.speed_mbps}Mb/s" if n.speed_mbps else "-"),
]

_os_pid_digits: int | None = None


def os_pid_digits() -> int:
    """Digits of the largest pid this OS hands out, as htop sizes its PID column: Linux
    /proc/sys/kernel/pid_max (4194304 at most: 7), macOS 99999 (5); elsewhere 5, and the
    snapshot's own largest pid widens it (pid_width), so a pid is never cut."""
    global _os_pid_digits
    if _os_pid_digits is None:
        import sys
        digits = 5
        if sys.platform.startswith("linux"):
            try:
                with open("/proc/sys/kernel/pid_max", encoding="utf-8") as f:
                    digits = len(str(max(int(f.read().strip()) - 1, 1)))
            except (OSError, ValueError):
                digits = 7
        _os_pid_digits = digits
    return _os_pid_digits


def pid_width(procs: list[Proc], threads: bool = False) -> int:
    """The PID column's cells: the OS's widest pid, or a wider one it has handed out. With the
    threads shown (H) their ids count too: a macOS thread id has ten digits."""
    widest = max((p.pid for p in procs), default=0)
    if threads:
        widest = max([widest] + [t.tid for p in procs for t in p.thread_list or ()])
    return max(5, os_pid_digits(), len(str(widest)))


def width(c: Column, pid_cells: int) -> int:
    return pid_cells if c.key in ("pid", "cpid") else c.width
# numbers the OS refused us (Proc.denied) read as this, not as a misleading zero
DENIED_COLS = {"virt", "res", "cpu", "mem", "time"}
