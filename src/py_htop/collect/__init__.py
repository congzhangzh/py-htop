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
- sets Proc.denied where the OS refused the numbers (macOS: other users' processes);
- reads user threads (Proc.thread_list) only while `want_threads` is True (the app sets it when
  H is on): nothing is read, and no time is spent, otherwise. A process with one thread, and one
  whose threads the OS refuses, keep thread_list None.
- reads the sockets (SystemInfo.conns, collect/conns.py) only while `want_conns` is True (the app sets it
  while the Network tab is shown): otherwise nothing is read, nothing imported, no time spent.
"""
from __future__ import annotations

import sys
from typing import Protocol

from py_htop.model import Proc, Snapshot, SystemInfo

__all__ = ["Collector", "Proc", "Snapshot", "SystemInfo", "default_collector", "rates", "names"]


class Collector(Protocol):
    name: str
    want_threads: bool
    want_conns: bool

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
    the network rates and every process's I/O rates (bytes/s) from the counters."""
    if prev is None:
        return
    dt = cur.taken - prev.taken
    if dt <= 0:
        return
    if cur.system.conns and prev.system.conns:      # a connection by its two endpoints: bytes since last time
        was = {(c.proto, c.laddr, c.lport, c.raddr, c.rport): c for c in prev.system.conns}
        for c in cur.system.conns:
            o = was.get((c.proto, c.laddr, c.lport, c.raddr, c.rport))
            if o is not None and c.rx is not None and o.rx is not None and c.tx is not None and o.tx is not None:
                c.rx_rate, c.tx_rate = max(0, c.rx - o.rx) / dt, max(0, c.tx - o.tx) / dt
    a, b = prev.system, cur.system
    nd = b.net_at - a.net_at if a.net_at and b.net_at else dt
    if a.net_ok and b.net_ok:                 # a counter that went down (an interface left): 0
        if nd > 0:
            b.net_rx_rate = max(0, b.net_rx - a.net_rx) / nd
            b.net_tx_rate = max(0, b.net_tx - a.net_tx) / nd
        else:                                 # the same (throttled) read: keep the last rates
            b.net_rx_rate, b.net_tx_rate = a.net_rx_rate, a.net_tx_rate
    if b.nics:                                # per interface, by name; a new one starts at 0
        before_nic = {n.name: n for n in a.nics}
        for n in b.nics:
            o = before_nic.get(n.name)
            if o is None:
                continue
            if nd > 0:
                n.rx_rate = max(0, n.rx - o.rx) / nd
                n.tx_rate = max(0, n.tx - o.tx) / nd
            else:
                n.rx_rate, n.tx_rate = o.rx_rate, o.tx_rate
    before = {(p.pid, p.start_time): p for p in prev.procs}
    for p in cur.procs:
        o = before.get((p.pid, p.start_time))
        if o is not None:
            if p.thread_list and o.thread_list:       # a thread by its tid; a new one starts at 0
                was = {th.tid: th.cpu_time for th in o.thread_list}
                for th in p.thread_list:
                    if th.tid in was:
                        th.cpu_pct = max(0.0, (th.cpu_time - was[th.tid]) / dt * 100.0)
            p.cpu_pct = max(0.0, (p.cpu_time - o.cpu_time) / dt * 100.0)
            if p.io_read is not None and o.io_read is not None:    # a counter that went down: 0
                p.io_read_rate = max(0, p.io_read - o.io_read) / dt
            if p.io_write is not None and o.io_write is not None:
                p.io_write_rate = max(0, p.io_write - o.io_write) / dt
