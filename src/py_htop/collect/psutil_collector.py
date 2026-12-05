"""The fallback collector: psutil, on every OS. Slower than the per-OS ones (it asks the
kernel per process), but complete and always there."""
from __future__ import annotations

import psutil

from py_htop.collect import Proc

_ATTRS = ["pid", "ppid", "name", "username", "status", "nice", "num_threads",
          "memory_info", "cpu_times", "create_time"]


class PsutilCollector:
    name = "psutil"

    def collect(self) -> list[Proc]:
        out = []
        for p in psutil.process_iter(_ATTRS, ad_value=None):
            i = p.info
            mem, cpu = i["memory_info"], i["cpu_times"]
            out.append(Proc(
                pid=i["pid"], ppid=i["ppid"] or 0, name=i["name"] or "",
                user=i["username"] or "", state=(i["status"] or "?")[:1].upper(),
                nice=i["nice"] if isinstance(i["nice"], int) else 0,
                threads=i["num_threads"] or 0,
                rss=mem.rss if mem else 0, vms=mem.vms if mem else 0,
                cpu_time=(cpu.user + cpu.system) if cpu else 0.0,
                start_time=i["create_time"] or 0.0,
            ))
        return out
