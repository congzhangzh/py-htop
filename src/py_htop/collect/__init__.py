"""Collectors: one snapshot of every process and of the system's meters, behind one interface.

FROZEN (interfaces.md). Owner: comp-collect.

Each OS gets its own fast collector, one batch read of the kernel's table per refresh
(Linux lean /proc, Windows NtQuerySystemInformation, macOS sysctl KERN_PROC_ALL +
proc_pidinfo); psutil is the fallback everywhere, `fake` the stand-in for the UI and tests.

A collector:
- returns a Snapshot from collect(), in well under the refresh budget (spike: 1 to 10 ms);
- never blocks a refresh on per-process extras (user, command line): it leaves them None and
  fills them later (on Windows they cost ~15 ms a process through psutil; spike v2);
- leaves Proc.cpu_pct at 0: rates() computes it from two snapshots;
- sets Proc.denied where the OS refused the numbers (macOS: other users' processes).
"""
from __future__ import annotations

import sys
from typing import Protocol

from py_htop.model import Proc, Snapshot, SystemInfo

__all__ = ["Collector", "Proc", "Snapshot", "SystemInfo", "default_collector", "rates", "names"]


class Collector(Protocol):
    name: str

    def collect(self) -> Snapshot: ...

    def close(self) -> None: ...


def _registry() -> dict[str, str]:
    # name -> "module:Class", imported only when chosen (fast start)
    return {
        "fake": "py_htop.collect.fake:FakeCollector",
        "psutil": "py_htop.collect.psutil_collector:PsutilCollector",
        "linux": "py_htop.collect.linux:LinuxCollector",
        "windows": "py_htop.collect.windows:WindowsCollector",
        "macos": "py_htop.collect.macos:MacCollector",
    }


def names() -> list[str]:
    return list(_registry())


def own_name() -> str | None:
    """The name of this OS's own collector, if it has one."""
    return {"linux": "linux", "win32": "windows", "darwin": "macos"}.get(sys.platform)


def default_collector(name: str | None = None) -> Collector:
    """The collector by name, else the best one this OS has (psutil if its own can't start:
    a 32-bit Python on Windows, a kernel table laid out otherwise)."""
    reg = _registry()
    if name is None:
        own = own_name()
        if own in reg:
            try:
                return _load(reg[own])
            except OSError:
                pass
        name = "psutil"
    if name not in reg:
        raise SystemExit(f"py-htop: no collector {name!r} (known: {', '.join(reg)})")
    return _load(reg[name])


def _load(spec: str) -> Collector:
    import importlib
    mod, cls = spec.split(":")
    return getattr(importlib.import_module(mod), cls)()


def rates(prev: Snapshot | None, cur: Snapshot) -> None:
    """Fill cur's Proc.cpu_pct from the CPU time used since prev (100 % = one core, as htop), and
    the network rates (bytes/s) from the counters."""
    if prev is None:
        return
    dt = cur.taken - prev.taken
    if dt <= 0:
        return
    a, b = prev.system, cur.system
    if a.net_ok and b.net_ok:                 # a counter that went down (an interface left): 0
        nd = b.net_at - a.net_at if a.net_at and b.net_at else dt
        if nd > 0:
            b.net_rx_rate = max(0, b.net_rx - a.net_rx) / nd
            b.net_tx_rate = max(0, b.net_tx - a.net_tx) / nd
        else:                                 # the same (throttled) read: keep the last rates
            b.net_rx_rate, b.net_tx_rate = a.net_rx_rate, a.net_tx_rate
    before = {(p.pid, p.start_time): p.cpu_time for p in prev.procs}
    for p in cur.procs:
        t0 = before.get((p.pid, p.start_time))
        if t0 is not None:
            p.cpu_pct = max(0.0, (p.cpu_time - t0) / dt * 100.0)
