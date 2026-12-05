"""The Windows collector: one NtQuerySystemInformation call reads every process. Owner: comp-collect.

Per refresh (spike v2: 6.3 ms for 343 processes, against psutil's 8.8 s):
- SystemProcessInformation (class 5): one buffer with a SYSTEM_PROCESS_INFORMATION record per
  process (pid, parent, name, threads, CPU times, memory, base priority) and its threads'
  SYSTEM_THREAD_INFORMATION records (their state gives R / S / T); PID 0, the System Idle
  Process, is left out: its CPU time is the cores' idle time, which the meters show;
- the meters: SystemProcessorPerformanceInformation (class 8, per core), GlobalMemoryStatusEx,
  SystemPageFileInformation (class 18, the page files' real use), GetTickCount64; Windows has
  no load average (load=None).
Off the refresh (collect/_extras.py): the user (OpenProcess QUERY_LIMITED + OpenProcessToken +
LookupAccountSidW, cached by SID) and the command line (NtQueryInformationProcess
ProcessCommandLineInformation, Windows 8.1+), cached by (pid, CreateTime).

64-bit Python only (x64 and arm64 share the layouts below); elsewhere `available()` is False
and the registry falls back to psutil. Layouts: the Windows SDK's winternl.h and the
documented sizes (SYSTEM_PROCESS_INFORMATION 0x100, SYSTEM_THREAD_INFORMATION 0x50 on 64-bit).
"""
from __future__ import annotations

import ctypes
import struct
import sys
import time

from py_htop.collect._extras import Extras
from py_htop.collect._net import listing_cached, make_nics, pernic_cached, psutil_totals_cached
from py_htop.collect.gpu import Gpus
from py_htop.model import Proc, Snapshot, SystemInfo, Thread
from py_htop.ops import WIN_CLASS_NICE

EPOCH_DIFF = 11644473600          # seconds from 1601-01-01 (FILETIME) to 1970-01-01
STATUS_INFO_LENGTH_MISMATCH = -1073741820  # 0xC0000004
STATUS_BUFFER_TOO_SMALL = -1073741789      # 0xC0000023
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008

# SYSTEM_PROCESS_INFORMATION, 64-bit: the fields we read, the rest skipped (x)
#  0 NextEntryOffset I, 4 NumberOfThreads I, 8..32 skipped, 32 CreateTime q, 40 UserTime q,
# 48 KernelTime q, 56 ImageName (Length H, MaximumLength H, pad, Buffer Q), 72 BasePriority i,
# 80 UniqueProcessId Q, 88 InheritedFromUniqueProcessId Q, 96 HandleCount I, 100 SessionId I,
# 120 VirtualSize Q, 144 WorkingSetSize Q, 184 PagefileUsage Q, 200 PrivatePageCount Q,
# 232 ReadTransferCount Q, 240 WriteTransferCount Q (the IO_COUNTERS at the record's end: bytes
# read and written by the process, files, pipes and network alike; every process, no denial)
_PROC = struct.Struct("<II24xqqqHH4xQi4xQQII16xQ16xQ32xQ8xQ24xQQ")
_PROC_SIZE = 0x100
# SYSTEM_THREAD_INFORMATION, 64-bit: ThreadState at 68, WaitReason at 72
_THREAD = struct.Struct("<68xII4x")
_THREAD_SIZE = 0x50
_RUNNING, _WAITING, _SUSPENDED = 2, 5, 5   # KTHREAD_STATE Running, Waiting; KWAIT_REASON Suspended
# the same record in full, for the thread view (H): KernelTime q at 0, UserTime q at 8 (100 ns),
# ClientId.UniqueThread Q at 48, Priority i at 56, ThreadState I at 68, WaitReason I at 72
_THREADX = struct.Struct("<qq32xQi8xII4x")
# KTHREAD_STATE -> the letter of Proc.state: Ready, Running, Standby, DeferredReady run (or wait for a
# core); Waiting and Transition sleep; Terminated is a zombie; Initialized is "I"
_TSTATE = {0: "I", 1: "R", 2: "R", 3: "R", 4: "Z", 5: "S", 6: "S", 7: "R", 9: "S"}
# KWAIT_REASON (wdm.h / ntddk, the documented values) in short words; the Wr* reasons are the same
# waits through the newer path, so they share the word
_WAIT_WORDS = ("Executive", "FreePage", "PageIn", "PoolAlloc", "Delay", "Suspended", "UserReq",
               "Executive", "FreePage", "PageIn", "PoolAlloc", "Delay", "Suspended", "UserReq",
               "EventPair", "Queue", "LpcRecv", "LpcReply", "VirtMem", "PageOut", "Rendezvous",
               "KeyedEvent", "Terminated", "ProcSwap", "CpuRate", "CalloutStack", "Kernel",
               "Resource", "PushLock", "Mutex", "QuantumEnd", "DispatchInt", "Preempted", "Yield",
               "FastMutex", "GuardedMutex", "Rundown", "AlertById", "DeferPreempt", "PhysFault",
               "IoRing", "MdlCache")


def wait_word(reason: int) -> str:
    """A waiting thread's KWAIT_REASON as the state cell shows it: "W:UserReq", "W:Suspended"."""
    return "W:" + (_WAIT_WORDS[reason] if 0 <= reason < len(_WAIT_WORDS) else f"#{reason}")


def read_threads(mv, off: int, n: int) -> list[Thread]:
    """The n SYSTEM_THREAD_INFORMATION records at `off` of the process table, as Threads (no names:
    GetThreadDescription needs an OpenThread per thread, ~tens of microseconds each, which a
    refresh of thousands of threads cannot afford)."""
    out = []
    for kt, ut, tid, prio, tstate, wait in _THREADX.iter_unpack(mv[off:off + n * _THREAD_SIZE]):
        waiting = tstate == _WAITING
        state = "T" if waiting and wait == _SUSPENDED else _TSTATE.get(tstate, "?")
        out.append(Thread(tid, state, (kt + ut) / 1e7, prio, "", 0.0,
                          wait_word(wait) if waiting else ""))
    out.sort(key=lambda th: th.tid)
    return out
# SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION: Idle, Kernel (idle included), User, Dpc, Interrupt, count
_CPU = struct.Struct("<qqqqqI4x")
# SYSTEM_PAGEFILE_INFORMATION: NextEntryOffset, TotalSize, TotalInUse, PeakUsage (pages), name
_PAGEFILE = struct.Struct("<IIII")
_MAX_BUF = 256 << 20   # no table is near this; past it a ULONG length would be next to wrap


# the priority class each base priority belongs to (the class's base: idle 4, below normal 6,
# normal 8, above normal 10, high 13, realtime 24), so Proc.nice reads ops.WIN_CLASS_NICE: one
# table for the column and for F7 / F8, which move one class a step
_CLASS_OF_BASE = ((4, 0x40), (6, 0x4000), (8, 0x20), (10, 0x8000), (13, 0x80), (24, 0x100))


def class_of_base(base: int) -> int:
    """The priority class whose base priority is nearest at or above `base`."""
    for top, cls in _CLASS_OF_BASE:
        if base <= top:
            return cls
    return 0x100


def nice_of_base(base: int) -> int:
    """The process's base priority as a Unix nice (ops.WIN_CLASS_NICE): idle 4 -> 19,
    below normal 6 -> 10, normal 8 -> 0, above normal 10 -> -5, high 13 -> -10,
    realtime 24 -> -20."""
    return WIN_CLASS_NICE[class_of_base(base)]


def available() -> bool:
    return sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


class WindowsCollector:
    name = "windows"
    want_threads = False       # the app sets it while H shows the threads
    want_conns = False         # the app sets it while the Network tab (the sockets) is shown

    def __init__(self, extras_thread: bool = True, budget_ms: float = 3.0):
        if not available():
            raise OSError("the Windows collector needs 64-bit Python on Windows")
        from ctypes import wintypes as W
        self._W = W
        ntdll = ctypes.WinDLL("ntdll")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._ntq = ntdll.NtQuerySystemInformation
        self._ntq.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                              ctypes.POINTER(ctypes.c_ulong)]
        self._ntq.restype = ctypes.c_long
        try:                       # per processor group (Windows 7+): beyond 64 cores too
            self._ntqx = ntdll.NtQuerySystemInformationEx
            self._ntqx.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                   ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
            self._ntqx.restype = ctypes.c_long
        except AttributeError:
            self._ntqx = None
        self._ntqip = ntdll.NtQueryInformationProcess
        self._ntqip.argtypes = [W.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                ctypes.POINTER(ctypes.c_ulong)]
        self._ntqip.restype = ctypes.c_long
        self._open = k32.OpenProcess
        self._open.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        self._open.restype = W.HANDLE
        self._close = k32.CloseHandle
        self._close.argtypes = [W.HANDLE]
        self._tick = k32.GetTickCount64
        self._tick.restype = ctypes.c_uint64
        self._memstat = k32.GlobalMemoryStatusEx
        self._memstat.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
        self._opentok = adv.OpenProcessToken
        self._opentok.argtypes = [W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)]
        self._tokinfo = adv.GetTokenInformation
        self._tokinfo.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD,
                                  ctypes.POINTER(W.DWORD)]
        self._sidlen = adv.GetLengthSid
        self._sidlen.argtypes = [ctypes.c_void_p]
        self._sidlen.restype = W.DWORD
        self._lookupsid = adv.LookupAccountSidW
        self._lookupsid.argtypes = [W.LPCWSTR, ctypes.c_void_p, W.LPWSTR, ctypes.POINTER(W.DWORD),
                                    W.LPWSTR, ctypes.POINTER(W.DWORD), ctypes.POINTER(ctypes.c_int)]
        si = ctypes.create_string_buffer(64)               # SYSTEM_INFO: dwPageSize at 4
        k32.GetSystemInfo(si)
        self._page = struct.unpack_from("<I", si.raw, 4)[0] or 4096
        self._buf = ctypes.create_string_buffer(1 << 20)
        # SystemProcessorPerformanceInformation fills as many cores as the buffer holds and says
        # success (one core for a one-core buffer: 20261205.2 showed 1 bar of 32), and refuses a
        # buffer much bigger than all of them: so each processor group's buffer is sized exactly
        # from its own count (a group holds at most 64; plain class 8 sees only the caller's)
        k32.GetActiveProcessorGroupCount.restype = ctypes.c_ushort
        k32.GetActiveProcessorCount.argtypes = [ctypes.c_ushort]
        k32.GetActiveProcessorCount.restype = ctypes.c_ulong
        groups = k32.GetActiveProcessorGroupCount() or 1
        self._groups = [(g, max(1, k32.GetActiveProcessorCount(g))) for g in range(groups)]
        self._cpubufs = [ctypes.create_string_buffer(_CPU.size * n) for _, n in self._groups]
        self._pfbuf = ctypes.create_string_buffer(1 << 10)
        self._mem = _MEMORYSTATUSEX(dwLength=ctypes.sizeof(_MEMORYSTATUSEX))
        self._sids: dict[bytes, str] = {}
        self._prev_cpu: list[tuple[int, int]] | None = None
        self.extras = Extras(self._lookup, budget_ms=budget_ms, thread=extras_thread)
        self.gpus = Gpus()

    # -- the kernel's tables ---------------------------------------------------------------
    def _query(self, cls: int, buf_attr: str, exact: bool = False) -> tuple[memoryview, int, int]:
        """One NtQuerySystemInformation call into self.<buf_attr>, grown when the kernel asks.

        exact: grow to exactly the size the kernel names, no slack. (Per-core CPU does not come
        through here: see _core_times. Growing without a cap once wrapped the ULONG length after
        gigabytes, 1.6 s for a first call: hence _MAX_BUF.)"""
        need = ctypes.c_ulong()
        for _ in range(8):
            buf = getattr(self, buf_attr)
            st = self._ntq(cls, buf, len(buf), ctypes.byref(need))
            if st in (STATUS_INFO_LENGTH_MISMATCH, STATUS_BUFFER_TOO_SMALL):
                want = need.value if exact else need.value + (1 << 16)
                if not need.value or (exact and want == len(buf)) or want > _MAX_BUF:
                    break
                setattr(self, buf_attr, ctypes.create_string_buffer(want))
                continue
            if st < 0:
                break
            return memoryview(buf).cast("B"), ctypes.addressof(buf), need.value
        raise OSError(f"NtQuerySystemInformation({cls}): 0x{st & 0xffffffff:08x}, "
                      f"{need.value} bytes asked")

    # -- one refresh -----------------------------------------------------------------------
    def collect(self) -> Snapshot:
        t0 = time.perf_counter()
        mv, base, _ = self._query(5, "_buf")      # SystemProcessInformation
        unpack, tunpack = _PROC.unpack_from, _THREAD.iter_unpack
        extras = self.extras
        deadline = extras.deadline()
        want_threads = self.want_threads
        procs: list[Proc] = []
        keys = []
        threads_total = running = 0
        off = 0
        while True:
            (nxt, nthr, create, utime, ktime, nlen, _nmax, nbuf, basepri, pid, ppid,
             _handles, _session, _vsize, ws, pagefile, _private, io_r, io_w) = unpack(mv, off)
            if pid == 0:   # the System Idle Process: not a process; its CPU time is every
                if not nxt:  # core's idle time (4102 % in a frame), which the meters show already
                    break
                off += nxt
                continue
            if nbuf:
                o = nbuf - base
                name = mv[o:o + nlen].tobytes().decode("utf-16-le", "replace")
            else:
                name = ""
            run = susp = 0
            if nthr:
                t_off = off + _PROC_SIZE
                for tstate, wait in tunpack(mv[t_off:t_off + nthr * _THREAD_SIZE]):
                    if tstate == _RUNNING:
                        run += 1
                    elif tstate == _WAITING and wait == _SUSPENDED:
                        susp += 1
            state = "R" if run else ("T" if susp == nthr and nthr else "S")
            threads_total += nthr
            running += run
            key = (pid, create)
            keys.append(key)
            p = Proc(pid=pid, ppid=ppid, name=name, state=state, nice=nice_of_base(basepri),
                     priority=basepri, threads=nthr, rss=ws, vms=pagefile,
                     cpu_time=(utime + ktime) / 1e7,
                     start_time=create / 1e7 - EPOCH_DIFF if create else 0.0,
                     io_read=io_r, io_write=io_w)
            ex = extras.get(pid, key, None, deadline)
            if ex is not None:
                p.user, p.cmdline = ex
            if want_threads and nthr > 1:     # the records are in the buffer already: no more calls
                p.thread_list = read_threads(mv, off + _PROC_SIZE, nthr)
            procs.append(p)
            if not nxt:
                break
            off += nxt
        extras.seen(keys)
        system = self._meters()
        system.tasks, system.threads, system.running = len(procs), threads_total, running
        self.gpus.fill(procs, system)
        if self.want_conns:                # the Network tab is shown: its sockets (nothing otherwise)
            from py_htop.collect import conns
            conns.fill_for(self, system)
        return Snapshot(procs, system, time.monotonic(), (time.perf_counter() - t0) * 1000,
                        self.name)

    def _core_times(self) -> list[tuple[int, int]]:
        """(busy, total) in 100 ns ticks for every logical processor, group by group."""
        cores: list[tuple[int, int]] = []
        n = ctypes.c_ulong()
        for (group, _count), buf in zip(self._groups, self._cpubufs):
            if self._ntqx is not None:
                g = ctypes.c_ushort(group)
                st = self._ntqx(8, ctypes.byref(g), ctypes.sizeof(g), buf, len(buf), ctypes.byref(n))
            elif group == 0:
                st = self._ntq(8, buf, len(buf), ctypes.byref(n))
            else:
                break
            if st < 0:
                if group == 0 and self._ntqx is not None:   # no Ex for this class: the plain call
                    st = self._ntq(8, buf, len(buf), ctypes.byref(n))
                if st < 0:
                    raise OSError(f"SystemProcessorPerformanceInformation: 0x{st & 0xffffffff:08x}")
            mv = memoryview(buf).cast("B")
            for o in range(0, min(n.value, len(buf)) - _CPU.size + 1, _CPU.size):
                idle, kernel, user, *_ = _CPU.unpack_from(mv, o)
                cores.append((kernel - idle + user, kernel + user))   # kernel includes idle
        return cores

    def _meters(self) -> SystemInfo:
        cores = self._core_times()
        prev = self._prev_cpu if self._prev_cpu and len(self._prev_cpu) == len(cores) else None
        self._prev_cpu = cores
        pct = []
        for i, (busy, total) in enumerate(cores):
            b0, t0 = prev[i] if prev else (0, 0)    # the first call: since boot
            dt = total - t0
            pct.append(min(100.0, max(0.0, (busy - b0) * 100.0 / dt)) if dt > 0 else 0.0)
        self._memstat(ctypes.byref(self._mem))
        m = self._mem
        swap_total = swap_used = 0
        try:
            pmv, _, pn = self._query(18, "_pfbuf")  # SystemPageFileInformation
            off = 0
            while pn:
                nxt, total, inuse, _peak = _PAGEFILE.unpack_from(pmv, off)
                swap_total += total * self._page
                swap_used += inuse * self._page
                if not nxt:
                    break
                off += nxt
        except OSError:
            pass
        net, net_at = psutil_totals_cached()
        nics = make_nics(pernic_cached(), listing_cached())
        return SystemInfo(cpu_pct=pct, mem_total=m.ullTotalPhys,
                          mem_used=m.ullTotalPhys - m.ullAvailPhys, swap_total=swap_total,
                          swap_used=swap_used, load=None, uptime=self._tick() / 1000.0,
                          net_rx=net[0] if net else 0, net_tx=net[1] if net else 0,
                          net_ok=net is not None, net_at=net_at, nics=nics)

    # -- the extras, off the refresh -------------------------------------------------------
    def _lookup(self, pid: int, key, hint) -> tuple[str, str]:
        if pid == 4:                               # the System process
            return ("SYSTEM", "")
        h = self._open(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ("?", "")
        try:
            return (self._user(h), self._cmdline(h))
        finally:
            self._close(h)

    def _user(self, h) -> str:
        W = self._W
        tok = W.HANDLE()
        if not self._opentok(h, TOKEN_QUERY, ctypes.byref(tok)):
            return "?"
        try:
            buf = ctypes.create_string_buffer(256)
            n = W.DWORD()
            if not self._tokinfo(tok, 1, buf, len(buf), ctypes.byref(n)):   # TokenUser
                if n.value <= len(buf):
                    return "?"
                buf = ctypes.create_string_buffer(n.value)
                if not self._tokinfo(tok, 1, buf, len(buf), ctypes.byref(n)):
                    return "?"
            sid = ctypes.c_void_p.from_buffer(buf).value   # TOKEN_USER.User.Sid
            raw = ctypes.string_at(sid, self._sidlen(sid))
            name = self._sids.get(raw)
            if name is None:
                nm, dom = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
                nn, dn, use = W.DWORD(256), W.DWORD(256), ctypes.c_int()
                if self._lookupsid(None, sid, nm, ctypes.byref(nn), dom, ctypes.byref(dn),
                                   ctypes.byref(use)):
                    name = nm.value
                else:
                    name = "?"
                self._sids[raw] = name
            return name
        finally:
            self._close(tok)

    def _cmdline(self, h) -> str:
        n = ctypes.c_ulong()
        buf = ctypes.create_string_buffer(4096)
        st = self._ntqip(h, 60, buf, len(buf), ctypes.byref(n))   # ProcessCommandLineInformation
        if st in (STATUS_INFO_LENGTH_MISMATCH, STATUS_BUFFER_TOO_SMALL) and n.value > len(buf):
            buf = ctypes.create_string_buffer(n.value)
            st = self._ntqip(h, 60, buf, len(buf), ctypes.byref(n))
        if st < 0:
            return ""
        length, _mx, ptr = struct.unpack_from("<HH4xQ", buf.raw, 0)   # a UNICODE_STRING
        if not ptr or not length:
            return ""
        # some carry a NUL and junk after it (audiodg.exe's did): cut there, as psutil does
        return ctypes.wstring_at(ptr, length // 2).split("\0", 1)[0].strip()

    def close(self) -> None:
        self.extras.close()
        self.gpus.close()
