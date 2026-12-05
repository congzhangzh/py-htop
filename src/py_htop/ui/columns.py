"""htop's process columns: the header, the width in cells, how a cell reads, how it sorts.

Each formatter returns a string that fits its width; view.py lays them out by cells
(term.text.fit), so a CJK user name or command never shifts the table.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from py_htop.model import Proc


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


def pid_width(procs: list[Proc]) -> int:
    """The PID column's cells: the OS's widest pid, or a wider one it has handed out."""
    widest = max((p.pid for p in procs), default=0)
    return max(5, os_pid_digits(), len(str(widest)))


def width(c: Column, pid_cells: int) -> int:
    return pid_cells if c.key == "pid" else c.width
# numbers the OS refused us (Proc.denied) read as this, not as a misleading zero
DENIED_COLS = {"virt", "res", "cpu", "mem", "time"}
