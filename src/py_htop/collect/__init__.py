"""Collectors: one snapshot of every process, behind one interface.

Each OS gets its own fast collector (Linux lean /proc, Windows NtQuerySystemInformation,
macOS sysctl + proc_pidinfo); psutil is the fallback everywhere. A collector returns plain
`Proc` records; CPU % is computed by the caller from two snapshots' cpu_time.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(slots=True)
class Proc:
    pid: int
    ppid: int
    name: str
    user: str = ""
    state: str = "?"
    nice: int = 0
    priority: int = 0
    threads: int = 0
    rss: int = 0          # bytes
    vms: int = 0          # bytes
    cpu_time: float = 0.0  # user + system, seconds
    start_time: float = 0.0
    cmdline: str = ""


class Collector(Protocol):
    name: str

    def collect(self) -> list[Proc]: ...


def default_collector(name: str | None = None) -> Collector:
    """The collector by name, else the best one this OS has."""
    from py_htop.collect.psutil_collector import PsutilCollector
    known = {"psutil": PsutilCollector}
    if name is not None:
        if name not in known:
            raise SystemExit(f"py-htop: no collector {name!r} (known: {', '.join(known)})")
        return known[name]()
    return PsutilCollector()
