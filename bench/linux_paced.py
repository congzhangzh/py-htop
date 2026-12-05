"""Linux at the app's pace (1/s): the reuse of unchanged stat lines on and off, interleaved."""
import os, statistics, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from py_htop.collect.linux import LinuxCollector

class NoStore(dict):
    def __setitem__(self, k, v): pass

on, off = LinuxCollector(extras_thread=False), LinuxCollector(extras_thread=False)
off._parsed = NoStore()
on.collect(); off.collect()
res = {"on": [], "off": [], "reused": []}
for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 15):
    time.sleep(1.0)
    before = {k: v[0] for k, v in on._parsed.items()}
    t = time.perf_counter(); s = on.collect(); res["on"].append((time.perf_counter() - t) * 1e3)
    res["reused"].append(sum(1 for k, v in on._parsed.items() if before.get(k) is v[0]) / len(s.procs))
    time.sleep(1.0)
    t = time.perf_counter(); s2 = off.collect(); res["off"].append((time.perf_counter() - t) * 1e3)
n = len(s.procs)
for k in ("on", "off"):
    m = statistics.median(res[k]); print(f"reuse {k:>3}: median {m:6.2f} ms ({m*1000/n:5.1f} us/proc), min {min(res[k]):6.2f}, max {max(res[k]):6.2f}")
print(f"reused at 1/s: median {statistics.median(res['reused']):.0%} of {n}")
# the floor a C helper could not beat: listdir + one pread per held fd, paced the same way
fl = []
for _ in range(8):
    time.sleep(1.0)
    t = time.perf_counter()
    os.listdir(b"/proc")
    for fd in list(on._fds.values()):
        try: os.pread(fd, 4096, 0)
        except OSError: pass
    fl.append((time.perf_counter() - t) * 1e3)
m = statistics.median(fl); print(f"syscalls only (listdir + pread): median {m:6.2f} ms ({m*1000/n:5.1f} us/proc)")
