#!/usr/bin/env python3
"""Spike: what one full collection of every process costs, psutil against a lean per-OS path.

Usage: python spike/collect_bench.py [--rounds 20] [--json]
Needs psutil (uv run --with psutil ...). Stdlib + ctypes otherwise.

Each method collects what htop's list shows: pid, ppid, name, user, state, nice/priority,
threads, RSS/VIRT, CPU time, start time, command line. Reported per method:
  cold_ms   the first call (every process new: users and command lines looked up)
  wall_ms   the median of the next rounds (steady state: only new processes looked up)
  cpu_ms    our own CPU time per collection (the rounds' total / rounds); at one refresh a second this is
            also our own CPU %, times 0.1 (cpu_ms / 1000 ms * 100)
  n         processes seen; denied: processes whose numbers the OS refused us
The lean paths read the whole table in one call where the OS has one (Windows
NtQuerySystemInformation, macOS sysctl KERN_PROC_ALL) and cache the per-process extras
(user, command line) by (pid, start time), as htop does.
"""
from __future__ import annotations

import argparse, json, os, platform, statistics, sys, time

WIN, MAC, LINUX = sys.platform == "win32", sys.platform == "darwin", sys.platform.startswith("linux")


# --------------------------------------------------------------------------- psutil
def make_psutil(extras: bool = True):
    """extras=False leaves out the user and the command line: what each refresh needs anew"""
    import psutil
    attrs = ["pid", "ppid", "name", "status", "nice", "num_threads",
             "memory_info", "cpu_times", "create_time"] + (["username", "cmdline"] if extras else [])

    def collect():
        out, denied = [], 0
        for p in psutil.process_iter(attrs, ad_value=None):
            i = p.info
            if i["memory_info"] is None or i["cpu_times"] is None:
                denied += 1
            out.append(i)
        return out, denied
    return collect


# --------------------------------------------------------------------------- Linux
def make_linux():
    import pwd
    page = os.sysconf("SC_PAGE_SIZE")
    cache: dict[tuple[bytes, bytes], tuple[str, str]] = {}
    users: dict[int, str] = {}

    def user(uid: int) -> str:
        if uid not in users:
            try:
                users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                users[uid] = str(uid)
        return users[uid]

    def read(path: bytes) -> bytes:
        fd = os.open(path, os.O_RDONLY)
        try:
            return os.read(fd, 8192)
        finally:
            os.close(fd)

    def collect():
        out, denied = [], 0
        for e in os.scandir(b"/proc"):
            pid = e.name
            if not pid.isdigit():
                continue
            try:
                data = read(b"/proc/" + pid + b"/stat")
            except OSError:
                continue  # gone
            r = data.rfind(b")")
            name = data[data.find(b"(") + 1:r]
            f = data[r + 2:].split()
            key = (pid, f[19])
            extra = cache.get(key)
            if extra is None:
                try:
                    uid = e.stat().st_uid
                    cmd = read(b"/proc/" + pid + b"/cmdline").replace(b"\0", b" ").strip()
                except OSError:
                    continue
                extra = cache[key] = (user(uid), cmd.decode("utf-8", "replace"))
            out.append((int(pid), int(f[1]), name.decode("utf-8", "replace"), extra[0], f[0],
                        int(f[16]), int(f[15]), int(f[17]), int(f[21]) * page, int(f[20]),
                        int(f[11]) + int(f[12]), int(f[19]), extra[1]))
        return out, denied
    return collect


# --------------------------------------------------------------------------- Windows
def make_windows():
    import ctypes
    from ctypes import wintypes as W
    import psutil

    class US(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                    ("Buffer", ctypes.c_void_p)]

    class SPI(ctypes.Structure):  # SYSTEM_PROCESS_INFORMATION (x64 and arm64 alike)
        _fields_ = [("NextEntryOffset", ctypes.c_ulong), ("NumberOfThreads", ctypes.c_ulong),
                    ("WorkingSetPrivateSize", ctypes.c_longlong),
                    ("HardFaultCount", ctypes.c_ulong), ("ThreadsHighWatermark", ctypes.c_ulong),
                    ("CycleTime", ctypes.c_ulonglong), ("CreateTime", ctypes.c_longlong),
                    ("UserTime", ctypes.c_longlong), ("KernelTime", ctypes.c_longlong),
                    ("ImageName", US), ("BasePriority", ctypes.c_long),
                    ("UniqueProcessId", ctypes.c_void_p),
                    ("InheritedFromUniqueProcessId", ctypes.c_void_p),
                    ("HandleCount", ctypes.c_ulong), ("SessionId", ctypes.c_ulong),
                    ("UniqueProcessKey", ctypes.c_void_p), ("PeakVirtualSize", ctypes.c_size_t),
                    ("VirtualSize", ctypes.c_size_t), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivatePageCount", ctypes.c_size_t)]

    ntdll = ctypes.WinDLL("ntdll")
    ntq = ntdll.NtQuerySystemInformation
    ntq.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    ntq.restype = ctypes.c_long
    STATUS_INFO_LENGTH_MISMATCH = ctypes.c_long(0xC0000004).value
    state = {"buf": ctypes.create_string_buffer(1 << 20)}
    cache: dict[tuple[int, int], tuple[str, str]] = {}

    def table():
        need = ctypes.c_ulong()
        while True:
            buf = state["buf"]
            st = ntq(5, buf, len(buf), ctypes.byref(need))  # SystemProcessInformation
            if st == STATUS_INFO_LENGTH_MISMATCH:
                state["buf"] = ctypes.create_string_buffer(need.value + (1 << 16))
                continue
            if st < 0:
                raise OSError(f"NtQuerySystemInformation: 0x{st & 0xffffffff:08x}")
            return buf

    def collect():
        buf = table()
        out, denied, off = [], 0, 0
        while True:
            e = SPI.from_buffer(buf, off)
            pid = e.UniqueProcessId or 0
            name = ctypes.wstring_at(e.ImageName.Buffer, e.ImageName.Length // 2) if e.ImageName.Buffer else "System Idle Process"
            key = (pid, e.CreateTime)
            extra = cache.get(key)
            if extra is None:
                try:  # the per-process extras, once per process: its user and command line
                    p = psutil.Process(pid)
                    extra = (p.username() or "", " ".join(p.cmdline()))
                except Exception:
                    denied += 1
                    extra = ("", "")
                cache[key] = extra
            out.append((pid, e.InheritedFromUniqueProcessId or 0, name, extra[0],
                        e.BasePriority, e.NumberOfThreads, e.WorkingSetSize, e.VirtualSize,
                        (e.UserTime + e.KernelTime) / 1e7, e.CreateTime, extra[1]))
            if not e.NextEntryOffset:
                break
            off += e.NextEntryOffset
        return out, denied
    return collect


# --------------------------------------------------------------------------- macOS
def make_macos():
    import ctypes, ctypes.util, pwd, struct
    import psutil
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]

    class TB(ctypes.Structure):
        _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]
    tb = TB()
    libc.mach_timebase_info(ctypes.byref(tb))
    tick = tb.numer / tb.denom / 1e9  # seconds per mach tick

    mib = (ctypes.c_int * 4)(1, 14, 0, 0)  # CTL_KERN, KERN_PROC, KERN_PROC_ALL
    REC = 648                             # sizeof(struct kinfo_proc), 64-bit
    ti = ctypes.create_string_buffer(96)  # struct proc_taskinfo
    cache: dict[tuple[int, int], tuple[str, str]] = {}
    users: dict[int, str] = {}

    def table() -> bytes:
        size = ctypes.c_size_t()
        while True:
            if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0):
                raise OSError(ctypes.get_errno(), "sysctl size")
            buf = ctypes.create_string_buffer(size.value + 64 * REC)
            size.value = len(buf)
            if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0:
                return buf.raw[:size.value]
            if ctypes.get_errno() != 12:  # ENOMEM: it grew meanwhile
                raise OSError(ctypes.get_errno(), "sysctl")

    def user(uid):
        if uid not in users:
            try:
                users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                users[uid] = str(uid)
        return users[uid]

    def collect():
        raw = table()
        out, denied = [], 0
        for off in range(0, len(raw) - REC + 1, REC):
            start_s, start_us = struct.unpack_from("qi", raw, off)
            stat = raw[off + 36]
            pid, = struct.unpack_from("i", raw, off + 40)
            nice = struct.unpack_from("b", raw, off + 242)[0]
            comm = raw[off + 243:off + 260].split(b"\0", 1)[0].decode("utf-8", "replace")
            ruid, = struct.unpack_from("I", raw, off + 392)   # kp_eproc.e_pcred.p_ruid
            ppid, = struct.unpack_from("i", raw, off + 560)   # kp_eproc.e_ppid
            n = libproc.proc_pidinfo(pid, 4, 0, ti, 96)       # PROC_PIDTASKINFO
            if n == 96:
                vsz, rss, ut, st = struct.unpack_from("QQQQ", ti.raw, 0)
                thr, = struct.unpack_from("i", ti.raw, 84)
                cpu = (ut + st) * tick
            else:
                denied += 1
                vsz = rss = thr = 0
                cpu = 0.0
            key = (pid, start_s * 1000000 + start_us)
            extra = cache.get(key)
            if extra is None:
                try:
                    cmd = " ".join(psutil.Process(pid).cmdline())
                except Exception:
                    cmd = ""
                extra = cache[key] = (user(ruid), cmd)
            out.append((pid, ppid, comm, extra[0], stat, nice, thr, rss, vsz, cpu, start_s, extra[1]))
        return out, denied

    def check():
        """The record offsets against psutil: how many pids agree on ppid and uid."""
        rows, _ = collect()
        ok = total = 0
        for r in rows:
            try:
                p = psutil.Process(r[0])
                total += 1
                ok += (p.ppid() == r[1] and p.uids().real == pwd.getpwnam(r[3]).pw_uid)
            except Exception:
                pass
        return ok, total
    collect.check = check
    return collect


# --------------------------------------------------------------------------- the bench
def bench(collect, rounds: int) -> dict:
    t, c = time.perf_counter(), time.process_time()
    rows, denied = collect()
    cold = (time.perf_counter() - t) * 1000
    walls = []
    c0 = time.process_time()  # in total: Windows' process clock ticks in 15.6 ms steps
    for _ in range(rounds):
        t = time.perf_counter()
        rows, denied = collect()
        walls.append((time.perf_counter() - t) * 1000)
    cpu = (time.process_time() - c0) * 1000 / rounds
    return {"cold_ms": round(cold, 2), "wall_ms": round(statistics.median(walls), 2),
            "wall_min_ms": round(min(walls), 2), "cpu_ms": round(cpu, 2),
            "n": len(rows), "denied": denied,
            "cold_extra_ms_per_proc": round((cold - statistics.median(walls)) / max(len(rows), 1), 3)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    lean = make_linux if LINUX else make_windows if WIN else make_macos if MAC else None
    res = {"host": platform.node(), "os": platform.platform(), "machine": platform.machine(),
           "python": platform.python_version(), "cpus": os.cpu_count(),
           "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "rounds": a.rounds}
    import psutil
    res["psutil_version"] = psutil.__version__
    res["psutil"] = bench(make_psutil(), a.rounds)
    res["psutil_no_user_cmd"] = bench(make_psutil(extras=False), a.rounds)
    if lean:
        col = lean()
        res["lean"] = bench(col, a.rounds)
        if hasattr(col, "check"):
            ok, total = col.check()
            res["lean"]["offsets_agree"] = f"{ok}/{total}"
    if a.json:
        print(json.dumps(res))
    else:
        for k, v in res.items():
            print(f"{k:>16}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
