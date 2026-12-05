"""The fallback collector: psutil, on every OS. Complete and always there, but it asks the
kernel per process: 45 ms (Linux) to 3.5 s (Windows) a refresh in the spike. Owner: comp-collect."""
from __future__ import annotations

import sys
import time

import psutil

from py_htop.collect._net import listing_cached, make_nics, pernic_cached, psutil_totals_cached
from py_htop.collect.gpu import Gpus
from py_htop.model import Proc, Snapshot, SystemInfo, Thread

_ATTRS = ["pid", "ppid", "name", "username", "status", "nice", "num_threads",
          "memory_info", "cpu_times", "create_time"]
_HAS_IO = hasattr(psutil.Process, "io_counters")   # not on macOS
if _HAS_IO:
    _ATTRS.append("io_counters")


def _nice(v) -> int:
    """Unix: the nice itself; Windows: psutil's priority class (e.g. 32), on the nice scale."""
    if not isinstance(v, int):
        return 0
    if sys.platform == "win32":
        from py_htop.ops import WIN_CLASS_NICE
        return WIN_CLASS_NICE.get(int(v), 0)
    return v


def _threads(p) -> list[Thread] | None:
    """Process.threads(): the id and the times (no state, priority or name); None where the OS
    refuses (another user's process) or the process has gone."""
    try:
        got = p.threads()
    except (psutil.Error, OSError, NotImplementedError):
        return None
    return sorted((Thread(th.id, "?", th.user_time + th.system_time) for th in got),
                  key=lambda th: th.tid) or None


class PsutilCollector:
    name = "psutil"
    want_threads = False       # the app sets it while H shows the threads
    want_conns = False         # the app sets it while the Network tab (the sockets) is shown

    def __init__(self):
        self.gpus = Gpus()

    def collect(self) -> Snapshot:
        t0 = time.perf_counter()
        procs = []
        for p in psutil.process_iter(_ATTRS, ad_value=None):
            i = p.info
            mem, cpu = i["memory_info"], i["cpu_times"]
            procs.append(Proc(
                pid=i["pid"], ppid=i["ppid"] or 0, name=i["name"] or "",
                user=i["username"], state=(i["status"] or "?")[:1].upper(),
                nice=_nice(i["nice"]),
                threads=i["num_threads"] or 0,
                rss=mem.rss if mem else 0, vms=mem.vms if mem else 0,
                cpu_time=(cpu.user + cpu.system) if cpu else 0.0,
                start_time=i["create_time"] or 0.0,
                denied=mem is None or cpu is None,
            ))
            if self.want_threads and procs[-1].threads > 1:
                procs[-1].thread_list = _threads(p)
            if _HAS_IO:
                io = i.get("io_counters")
                if io is not None:
                    procs[-1].io_read, procs[-1].io_write = io.read_bytes, io.write_bytes
                else:
                    procs[-1].io_why = "denied"
            else:
                procs[-1].io_why = "n/a"
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        try:
            load = psutil.getloadavg() if hasattr(psutil, "getloadavg") else None
        except OSError:
            load = None
        net, net_at = psutil_totals_cached()
        system = SystemInfo(
            cpu_pct=psutil.cpu_percent(percpu=True), mem_total=vm.total,
            mem_used=vm.total - vm.available, swap_total=sw.total, swap_used=sw.used,
            load=load, uptime=time.time() - psutil.boot_time(), tasks=len(procs),
            threads=sum(p.threads for p in procs),
            running=sum(p.state == "R" for p in procs),
            net_rx=net[0] if net else 0, net_tx=net[1] if net else 0, net_ok=net is not None, net_at=net_at,
            nics=make_nics(pernic_cached(), listing_cached()))
        self.gpus.fill(procs, system)
        if self.want_conns:                # the Network tab is shown: its sockets (nothing otherwise)
            from py_htop.collect import conns
            conns.fill_for(self, system)
        return Snapshot(procs, system, time.monotonic(),
                        (time.perf_counter() - t0) * 1000, self.name)

    def close(self) -> None:
        self.gpus.close()
