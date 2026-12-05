"""A fake collector: a fixed, deterministic process tree whose CPU moves, so the UI, the
overlay, the IPC and the tests run before (and without) the real collectors.

`PY_HTOP_FAKE_N` (default 300) sets how many processes; names include CJK and emoji so the
cell widths are exercised from day one.
"""
from __future__ import annotations

import os
import time

from py_htop.model import Gpu, Nic, Proc, Snapshot, SystemInfo, Thread

_NAMES = ["init", "systemd", "bash", "python3.14", "py-htop", "ghostty", "sshd", "pys",
          "浏览器", "テスト", "éditeur", "🐍worker", "postgres", "nginx", "code"]
_USERS = ["root", "alice", "bob", "聪", "système"]


class FakeCollector:
    name = "fake"
    want_threads = False

    def __init__(self, n: int | None = None, seed_time: float = 1_700_000_000.0):
        self.n = n or int(os.environ.get("PY_HTOP_FAKE_N", "300"))
        self.rounds = 0
        self.base = seed_time

    def _proc(self, i: int) -> Proc:
        pid = i + 1
        # I/O counters grow every round (the virtual clock is one second a round, so a rate is
        # the step); process 17 is "denied" (another user's: no numbers), as on a real box
        r_step, w_step = (i % 7 + 1) * 40_000, (i % 5) * 15_000
        io = {} if i == 17 else dict(
            io_read=(i + 1) * 100_000 + self.rounds * r_step,
            io_write=(i + 1) * 20_000 + self.rounds * w_step,
            io_read_rate=float(r_step), io_write_rate=float(w_step))
        ppid = 0 if i == 0 else (i - 1) // 4 + 1 if i < 40 else (i % 40) + 1
        busy = (i * 7 + self.rounds * 3) % 23 == 0
        threads = None
        if self.want_threads and i % 9 > 0 and i != 17:   # more than one thread; 17 is "denied"
            threads = [Thread(pid * 100 + j, "R" if busy and j == 0 else "S",
                              self.rounds * (0.5 if busy and j == 0 else 0.0) + j * 0.25,
                              20 + j % 3, f"worker-{j}" if j else _NAMES[i % len(_NAMES)],
                              wait="W:UserReq" if j == 2 else "")
                       for j in range(1 + i % 9)]
        return Proc(
            pid=pid, ppid=ppid, name=_NAMES[i % len(_NAMES)], user=_USERS[i % len(_USERS)],
            state="R" if busy else "S", nice=(i % 5) - 2, priority=20 + (i % 5) - 2,
            threads=1 + i % 9, rss=(i % 50 + 1) * 1_048_576, vms=(i % 50 + 1) * 8_388_608,
            cpu_time=self.rounds * (0.9 if busy else 0.01) + i * 0.5,
            start_time=self.base + i, cmdline=f"/usr/bin/{_NAMES[i % len(_NAMES)]} --id {pid}",
            denied=i % 97 == 96, gpu_pct=float((i * 11 + self.rounds * 5) % 40) if i % 6 == 0 else 0.0,
            io_why="denied" if i == 17 else "", thread_list=threads, **io)

    def collect(self) -> Snapshot:
        t0 = time.perf_counter()
        self.rounds += 1
        procs = [self._proc(i) for i in range(self.n)]
        cores = 8
        system = SystemInfo(
            cpu_pct=[(c * 13 + self.rounds * 17) % 100 for c in range(cores)],
            mem_total=16 << 30, mem_used=(6 << 30) + (self.rounds % 10) * (64 << 20),
            swap_total=4 << 30, swap_used=256 << 20, load=(0.42, 0.5, 0.61),
            uptime=123456.0 + self.rounds, tasks=len(procs),
            threads=sum(p.threads for p in procs), running=sum(p.state == "R" for p in procs),
            net_rx=(5 << 20) + self.rounds * 1_300_000, net_tx=(1 << 20) + self.rounds * 46_000,
            net_ok=True)
        system.gpus = [Gpu("Fake NVIDIA GPU", "nvidia", float((self.rounds * 9) % 100), (3 << 30) + (self.rounds % 7) * (64 << 20), 8 << 30),
                       Gpu("Fake AMD GPU", "amd", float((self.rounds * 4) % 50), 512 << 20, 1 << 30)]
        r = self.rounds
        system.nics = [
            Nic("lo", ["127.0.0.1", "::1"], True, 2_000_000 + r * 90_000, 2_000_000 + r * 90_000,
                90_000.0, 90_000.0, None),
            Nic("eth0", ["192.0.2.10", "fe80::1", "2001:db8::10"], True, (5 << 20) + r * 1_300_000,
                (1 << 20) + r * 46_000, 1_300_000.0, 46_000.0, 1000),
            Nic("wlan0", [], False, 123_456, 7_890, 0.0, 0.0, None)]
        # a virtual clock, one second a round, so CPU % reads the same however fast it runs
        return Snapshot(procs, system, float(self.rounds), (time.perf_counter() - t0) * 1000,
                        self.name)

    def close(self) -> None:
        pass
