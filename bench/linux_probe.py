"""Where the Linux collector's refresh goes, on this machine: syscalls vs parse vs objects."""
import os, statistics, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from py_htop.collect.linux import LinuxCollector
from py_htop.model import Proc
c = LinuxCollector(extras_thread=False)
c.collect(); c.collect()
fds = list(c._fds.items())
def tm(f, n=40):
    ts = []
    for _ in range(n):
        t = time.perf_counter(); f(); ts.append(time.perf_counter() - t)
    return statistics.median(ts) * 1e3
datas = [os.pread(fd, 4096, 0) for _, fd in fds]
n = len(fds)
def listdir(): [p for p in os.listdir(b"/proc") if p.isdigit()]
def preads():
    for _, fd in fds:
        try: os.pread(fd, 4096, 0)
        except OSError: pass
def parse():
    for d in datas:
        r = d.rfind(b")"); f = d[r + 2:].split()
        (int(f[1]), int(f[19]), int(f[17]), int(f[16]), int(f[15]), int(f[21]), int(f[20]), int(f[11]) + int(f[12]), d[d.find(b"(") + 1:r].decode())
def objs():
    for i in range(n): Proc(pid=i, ppid=1, name="x", state="S", nice=0, priority=20, threads=1, rss=1, vms=1, cpu_time=0.0, start_time=0.0)
def statm():  # a lighter file, for comparison
    fs = [os.open(b"/proc/" + p + b"/statm", os.O_RDONLY) for p, _ in fds]
    t = tm(lambda: [os.pread(f, 512, 0) for f in fs]); [os.close(f) for f in fs]; return t
print(f"n={n} cpus={os.cpu_count()}")
for name, f in [("listdir", listdir), ("pread stat x n", preads), ("parse x n", parse), ("Proc() x n", objs), ("meters", c._meters), ("collect", c.collect)]:
    ms = tm(f); print(f"{name:>16}: {ms:7.3f} ms  {ms * 1000 / n:6.2f} us/proc")
ms = statm(); print(f"{'pread statm x n':>16}: {ms:7.3f} ms  {ms * 1000 / n:6.2f} us/proc")
import gc
gc.disable(); print(f"collect, gc off: {tm(c.collect):.3f} ms"); gc.enable()
print(f"collect, gc on : {tm(c.collect):.3f} ms  (threshold {gc.get_threshold()})")
import cProfile, pstats, io
pr = cProfile.Profile(); pr.enable()
for _ in range(20): c.collect()
pr.disable(); st = io.StringIO(); pstats.Stats(pr, stream=st).sort_stats("tottime").print_stats(8); print(st.getvalue()[-1600:])
