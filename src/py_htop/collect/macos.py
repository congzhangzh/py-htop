"""The macOS collector: one sysctl(KERN_PROC_ALL) reads every process. Owner: comp-collect.

Per refresh (spike v2: 1.0 ms for 662 processes, against psutil's 30 ms):
- sysctl {CTL_KERN, KERN_PROC, KERN_PROC_ALL}: a `struct kinfo_proc` (648 bytes, 64-bit) per
  process: pid, parent, state, nice, the short name, the real uid, the start time; the offsets
  below were checked against psutil on 662/662 processes (spike v2);
- proc_pidinfo(PROC_PIDTASKINFO) per process: memory, CPU time, threads, running threads.
  Other users' processes refuse it to a non-root user: those get `denied=True`;
- the meters: host_processor_info (per core), host_statistics64 (memory), sysctl vm.swapusage,
  getloadavg, kern.boottime.
The user comes from the uid in the table (getpwuid, cached by uid), so it is never pending; the
command line (sysctl KERN_PROCARGS2, refused for other users' processes) goes off the refresh
(collect/_extras.py), cached by (pid, start time).
Threads (want_threads, the H key; none of it runs otherwise): for a process with more than one
thread, proc_pidinfo(PROC_PIDLISTTHREADS) lists its thread ids and PROC_PIDTHREADINFO gives each one's
times, run state, priority and name; another user's process refuses both (no rows, Proc.denied is set).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct
import sys
import time

from py_htop.collect._extras import Extras
from py_htop.collect._net import listing_cached, make_nics, pernic_cached, psutil_totals_cached
from py_htop.collect.gpu import Gpus
from py_htop.model import Proc, Snapshot, SystemInfo, Thread

CTL_KERN, KERN_PROC, KERN_PROC_ALL, KERN_ARGMAX, KERN_PROCARGS2 = 1, 14, 0, 8, 49
ENOMEM = 12
PROC_PIDTASKINFO, TASKINFO_SIZE = 4, 96
PROC_PIDTHREADINFO, PROC_PIDLISTTHREADS, THREADINFO_SIZE = 5, 6, 112
# struct proc_threadinfo: pth_user_time Q, pth_system_time Q (mach ticks), pth_cpu_usage i,
# pth_policy i, pth_run_state i (TH_STATE_*), pth_flags i, pth_sleep_time i, pth_curpri i,
# pth_priority i, pth_maxpriority i, pth_name[64]
_THREADINFO = struct.Struct("<QQiiiiiiii64s")
# TH_STATE_RUNNING 1, STOPPED 2, WAITING 3, UNINTERRUPTIBLE 4, HALTED 5
_THSTATE = {1: "R", 2: "T", 3: "S", 4: "D", 5: "T"}
RUSAGE_INFO_V2, RUSAGE_V2_SIZE = 2, 160
# struct rusage_info_v2: ri_diskio_bytesread at 144, ri_diskio_byteswritten at 152 (bytes that
# went to storage; another user's process refuses it, as proc_pidinfo)
_RUSAGE_IO = struct.Struct("<QQ")
# struct kinfo_proc (64-bit, 648 bytes): p_starttime (tv_sec q, tv_usec i) at 0, p_stat at 36,
# p_pid at 40, p_nice at 242, p_comm[17] at 243, kp_eproc.e_pcred.p_ruid at 392,
# kp_eproc.e_ppid at 560
_KINFO = struct.Struct("<qi24xB3xi198xb17s132xI164xi84x")
# struct proc_taskinfo: virtual_size, resident_size, total_user, total_system (Q, at 0..32);
# pti_threadnum at 84, pti_numrunning at 88, pti_priority at 92
_TASK = struct.Struct("<QQQQ52xiii")
_STATE = {1: "I", 4: "T", 5: "Z"}           # SIDL, SSTOP, SZOMB; SRUN/SSLEEP from numrunning
PROCESSOR_CPU_LOAD_INFO, HOST_VM_INFO64, HOST_VM_INFO64_COUNT = 2, 4, 38
# vm_statistics64: free, active, inactive, wire (I, at 0..16) ... compressor_page_count at 128
_VM = struct.Struct("<IIII112xI20x")


def available() -> bool:
    return sys.platform == "darwin" and struct.calcsize("P") == 8


class _TB(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


class MacCollector:
    name = "macos"
    want_threads = False       # the app sets it while H shows the threads
    want_conns = False         # the app sets it while the Network tab (the sockets) is shown

    def __init__(self, extras_thread: bool = True, budget_ms: float = 3.0):
        if not available():
            raise OSError("the macOS collector needs 64-bit Python on macOS")
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self._libc = libc
        libc.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        libc.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p,
                                      ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p,
                                      ctypes.c_size_t]
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        self._pidinfo = libproc.proc_pidinfo
        self._pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p,
                                  ctypes.c_int]
        self._rusage = libproc.proc_pid_rusage
        self._rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self._ru = ctypes.create_string_buffer(RUSAGE_V2_SIZE)
        tb = _TB()
        libc.mach_timebase_info(ctypes.byref(tb))
        self._tick = tb.numer / tb.denom / 1e9   # seconds per mach tick (Apple silicon: not 1 ns)
        self._host = ctypes.c_uint(libc.mach_host_self())
        self._task_self = ctypes.c_uint.in_dll(libc, "mach_task_self_")
        libc.host_processor_info.argtypes = [ctypes.c_uint, ctypes.c_int,
                                             ctypes.POINTER(ctypes.c_uint),
                                             ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(ctypes.c_uint)]
        libc.host_statistics64.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_uint)]
        libc.vm_deallocate.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t]
        self._mib = (ctypes.c_int * 4)(CTL_KERN, KERN_PROC, KERN_PROC_ALL, 0)
        self._ti = ctypes.create_string_buffer(TASKINFO_SIZE)
        self._buf = ctypes.create_string_buffer(1 << 20)
        self._users: dict[int, str] = {}
        self._page = os.sysconf("SC_PAGE_SIZE")
        self._mem_total = self._sysctl_struct(b"hw.memsize", "<Q")[0]
        sec, usec = self._sysctl_struct(b"kern.boottime", "<ql4x")
        self._boot = sec + usec / 1e6
        self._argmax = self._sysctl_struct(b"kern.argmax", "<i")[0] or (1 << 18)
        self._prev_cpu: list[tuple[int, int]] | None = None
        self.extras = Extras(self._lookup, budget_ms=budget_ms, thread=extras_thread)
        self.gpus = Gpus()

    def _sysctl_struct(self, name: bytes, fmt: str) -> tuple:
        buf = ctypes.create_string_buffer(struct.calcsize(fmt))
        n = ctypes.c_size_t(len(buf))
        if self._libc.sysctlbyname(name, buf, ctypes.byref(n), None, 0):
            raise OSError(ctypes.get_errno(), f"sysctl {name.decode()}")
        return struct.unpack_from(fmt, buf.raw, 0)

    def _table(self) -> memoryview:
        size = ctypes.c_size_t()
        while True:
            size.value = len(self._buf)
            if self._libc.sysctl(self._mib, 3, self._buf, ctypes.byref(size), None, 0) == 0:
                return memoryview(self._buf).cast("B")[:size.value]
            err = ctypes.get_errno()
            if err != ENOMEM:
                raise OSError(err, "sysctl KERN_PROC_ALL")
            self._libc.sysctl(self._mib, 3, None, ctypes.byref(size), None, 0)
            self._buf = ctypes.create_string_buffer(size.value + 128 * _KINFO.size)

    def _user(self, uid: int) -> str:
        u = self._users.get(uid)
        if u is None:
            import pwd   # Unix only: this module's parse_procargs is imported (tested) everywhere
            try:
                u = pwd.getpwuid(uid).pw_name
            except KeyError:
                u = str(uid)
            self._users[uid] = u
        return u

    # -- one refresh -----------------------------------------------------------------------
    def collect(self) -> Snapshot:
        t0 = time.perf_counter()
        raw = self._table()
        pidinfo, ti, tick, task = self._pidinfo, self._ti, self._tick, _TASK.unpack_from
        extras = self.extras
        rusage, ru, rd_io = self._rusage, self._ru, _RUSAGE_IO.unpack_from
        want_threads = self.want_threads
        deadline = extras.deadline()
        procs: list[Proc] = []
        keys = []
        threads_total = running = 0
        for start_s, start_us, stat, pid, nice, comm, ruid, ppid in _KINFO.iter_unpack(raw):
            if pid == 0 and procs:
                continue                     # a record past the table's end
            if pidinfo(pid, PROC_PIDTASKINFO, 0, ti, TASKINFO_SIZE) == TASKINFO_SIZE:
                vsz, rss, ut, st, thr, nrun, prio = task(ti, 0)
                denied = False
            else:
                vsz = rss = ut = st = thr = nrun = prio = 0
                denied = True
            state = _STATE.get(stat) or ("R" if nrun else "S")
            threads_total += thr
            running += nrun
            key = (pid, start_s, start_us)
            keys.append(key)
            p = Proc(pid=pid, ppid=ppid,
                     name=comm.split(b"\0", 1)[0].decode("utf-8", "replace"),
                     user=self._user(ruid), state=state, nice=nice, priority=prio,
                     threads=thr, rss=rss, vms=vsz, cpu_time=(ut + st) * tick,
                     start_time=start_s + start_us / 1e6, denied=denied)
            if denied or rusage(pid, RUSAGE_INFO_V2, ru):
                p.io_why = "denied"
            else:
                p.io_read, p.io_write = rd_io(ru, 144)
            if want_threads and thr > 1 and not denied:
                p.thread_list = self._threads(pid, thr)
            ex = extras.get(pid, key, None, deadline)
            if ex is not None:
                p.cmdline = ex[1]
            procs.append(p)
        extras.seen(keys)
        system = self._meters()
        system.tasks, system.threads, system.running = len(procs), threads_total, running
        self.gpus.fill(procs, system)
        if self.want_conns:                # the Network tab is shown: its sockets (nothing otherwise)
            from py_htop.collect import conns
            conns.fill_for(self, system)
        return Snapshot(procs, system, time.monotonic(), (time.perf_counter() - t0) * 1000,
                        self.name)

    def _threads(self, pid: int, count: int) -> list[Thread] | None:
        """The process's threads: the ids from PROC_PIDLISTTHREADS, then PROC_PIDTHREADINFO each.
        None when the OS refuses (another user's process) or the process has gone."""
        room = count + 16                     # threads may start between the two calls
        ids = (ctypes.c_uint64 * room)()
        got = self._pidinfo(pid, PROC_PIDLISTTHREADS, 0, ids, room * 8)
        if got <= 0:
            return None
        tick, buf, out = self._tick, ctypes.create_string_buffer(THREADINFO_SIZE), []
        for i in range(min(got // 8, room)):
            if self._pidinfo(pid, PROC_PIDTHREADINFO, ids[i], buf, THREADINFO_SIZE) != THREADINFO_SIZE:
                continue                      # the thread ended meanwhile
            out.append(decode_thread(ids[i], buf.raw, tick))
        out.sort(key=lambda th: th.tid)
        return out or None

    def _meters(self) -> SystemInfo:
        libc = self._libc
        ncpu = ctypes.c_uint()
        info = ctypes.c_void_p()
        count = ctypes.c_uint()
        cores: list[tuple[int, int]] = []
        if libc.host_processor_info(self._host, PROCESSOR_CPU_LOAD_INFO, ctypes.byref(ncpu),
                                    ctypes.byref(info), ctypes.byref(count)) == 0:
            try:
                ticks = (ctypes.c_uint * count.value).from_address(info.value)
                for c in range(ncpu.value):
                    user, system, idle, nice = ticks[c * 4:c * 4 + 4]
                    busy = user + system + nice
                    cores.append((busy, busy + idle))
            finally:
                libc.vm_deallocate(self._task_self, info, count.value * 4)
        prev = self._prev_cpu if self._prev_cpu and len(self._prev_cpu) == len(cores) else None
        self._prev_cpu = cores
        pct = []
        for i, (busy, total) in enumerate(cores):
            b0, t0 = prev[i] if prev else (0, 0)   # the first call: since boot
            dt = (total - t0) & 0xFFFFFFFF if prev else total
            pct.append(min(100.0, ((busy - b0) & 0xFFFFFFFF) * 100.0 / dt) if dt else 0.0)
        vm = ctypes.create_string_buffer(HOST_VM_INFO64_COUNT * 4)
        n = ctypes.c_uint(HOST_VM_INFO64_COUNT)
        used = 0
        if libc.host_statistics64(self._host, HOST_VM_INFO64, vm, ctypes.byref(n)) == 0:
            _free, active, _inactive, wire, compressed = _VM.unpack_from(vm.raw, 0)
            used = (active + wire + compressed) * self._page   # htop's: what can't be dropped
        try:
            sw_total, _sw_avail, sw_used = self._sysctl_struct(b"vm.swapusage", "<QQQI4x")[:3]
        except OSError:
            sw_total = sw_used = 0
        try:
            load = os.getloadavg()
        except OSError:
            load = None
        net, net_at = psutil_totals_cached()
        nics = make_nics(pernic_cached(), listing_cached())
        return SystemInfo(cpu_pct=pct, mem_total=self._mem_total, mem_used=used,
                          swap_total=sw_total, swap_used=sw_used, load=load,
                          uptime=time.time() - self._boot, net_rx=net[0] if net else 0,
                          net_tx=net[1] if net else 0, net_ok=net is not None, net_at=net_at, nics=nics)

    # -- the extras, off the refresh -------------------------------------------------------
    def _lookup(self, pid: int, key, hint) -> tuple[str, str]:
        """The command line from KERN_PROCARGS2: argc, the exec path, NULs, then argv."""
        mib = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
        buf = ctypes.create_string_buffer(self._argmax)
        n = ctypes.c_size_t(len(buf))
        if self._libc.sysctl(mib, 3, buf, ctypes.byref(n), None, 0) or n.value < 4:
            return ("", "")                  # another user's process: refused (the name shows)
        return ("", parse_procargs(buf.raw[:n.value]))

    def close(self) -> None:
        self.extras.close()
        self.gpus.close()


def decode_thread(tid: int, raw: bytes, tick: float) -> Thread:
    """One struct proc_threadinfo: times in mach ticks (`tick` seconds each), run state, the current
    priority and the name (NUL-padded, often empty)."""
    ut, st, _usage, _policy, run, _flags, _sleep, curpri, _pri, _maxpri, name = _THREADINFO.unpack_from(raw, 0)
    return Thread(tid, _THSTATE.get(run, "?"), (ut + st) * tick, curpri,
                  name.split(b"\0", 1)[0].decode("utf-8", "replace"))


def parse_procargs(raw: bytes) -> str:
    """KERN_PROCARGS2's buffer: int argc, the exec path, NUL padding, argc strings, then env."""
    argc = struct.unpack_from("<i", raw, 0)[0]
    i = raw.find(b"\0", 4)                    # the end of the exec path
    if i < 0:
        return ""
    while i < len(raw) and raw[i] == 0:
        i += 1
    args = []
    for _ in range(max(argc, 0)):
        j = raw.find(b"\0", i)
        if j < 0:
            j = len(raw)
        args.append(raw[i:j].decode("utf-8", "replace"))
        i = j + 1
        if i >= len(raw):
            break
    return " ".join(args)
