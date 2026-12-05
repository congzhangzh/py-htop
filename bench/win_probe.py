"""Where the Windows collector's time goes: each extras call timed alone, and the refresh split."""
import ctypes, os, statistics, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from py_htop.collect import windows as w

c = w.WindowsCollector(extras_thread=False, budget_ms=0)
snap = c.collect()
pids = [p.pid for p in snap.procs if p.pid not in (0, 4)]
T = {"open": [], "token_user": [], "cmdline": [], "close": []}
for pid in pids:
    t = time.perf_counter(); h = c._open(w.PROCESS_QUERY_LIMITED_INFORMATION, False, pid); T["open"].append(time.perf_counter() - t)
    if not h:
        continue
    t = time.perf_counter(); c._user(h); T["token_user"].append(time.perf_counter() - t)
    t = time.perf_counter(); c._cmdline(h); T["cmdline"].append(time.perf_counter() - t)
    t = time.perf_counter(); c._close(h); T["close"].append(time.perf_counter() - t)
for k, v in T.items():
    print(f"{k:>11}: n={len(v)} median {statistics.median(v)*1e6:8.1f} us  max {max(v)*1e3:8.2f} ms  total {sum(v)*1e3:8.1f} ms")
# the refresh, split
def tm(f, n=20):
    ts = []
    for _ in range(n):
        t = time.perf_counter(); f(); ts.append(time.perf_counter() - t)
    return statistics.median(ts) * 1e3
print(f"query class 5: {tm(lambda: c._query(5, '_buf')):.2f} ms")
print(f"meters       : {tm(c._meters):.2f} ms")
print(f"collect      : {tm(c.collect):.2f} ms  n={len(snap.procs)} threads={snap.system.threads}")
import struct
ms = w._MEMORYSTATUSEX(dwLength=ctypes.sizeof(w._MEMORYSTATUSEX))
print(f"  class 8 cpu : {tm(lambda: c._query(8, "_cpubuf", exact=True)):.3f} ms")
print(f"  memstatus   : {tm(lambda: c._memstat(ctypes.byref(ms))):.3f} ms")
print(f"  class 18 pf : {tm(lambda: c._query(18, "_pfbuf")):.3f} ms")
print(f"  tick        : {tm(c._tick):.4f} ms")
mv, base, _ = c._query(5, '_buf')
def parse_only(threads=True):
    off = 0; n = 0
    while True:
        r = w._PROC.unpack_from(mv, off); n += 1
        if threads and r[1]:
            t = off + w._PROC_SIZE
            for x in w._THREAD.iter_unpack(mv[t:t + r[1] * w._THREAD_SIZE]): pass
        if not r[0]: break
        off += r[0]
print(f"  parse, procs only : {tm(lambda: parse_only(False)):.3f} ms")
print(f"  parse, + threads  : {tm(parse_only):.3f} ms")
c2 = w.WindowsCollector()
t = time.perf_counter(); s = c2.collect(); cold = (time.perf_counter() - t) * 1e3
c2.extras.wait_idle(30); allx = (time.perf_counter() - t) * 1e3
print(f"threaded cold collect {cold:.1f} ms, all extras {allx:.1f} ms, inline {c2.extras.inline} bg {c2.extras.background}")
