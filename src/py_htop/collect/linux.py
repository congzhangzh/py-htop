"""The Linux collector: lean /proc, one read of /proc/<pid>/stat per process. Owner: comp-collect.

Per refresh (spike v2: 7.6 ms for 624 processes, psutil 93 ms):
- listdir(/proc) for the pids, then /proc/<pid>/stat: state, parent, CPU times, priority,
  nice, threads, start time, memory, all in one line;
- keep_open (the default): each stat file stays open across refreshes and is read again with
  pread, so a refresh costs one syscall per process instead of three (open, read, close).
  A held file refers to its process, not its pid: once the process is gone the read fails
  (ESRCH) and the pid's next process is opened anew. The open-files limit is raised to the
  hard limit when it is lower than what we need; past it, the rest are opened and closed;
- the meters: /proc/stat (per core), /proc/meminfo, /proc/loadavg, /proc/uptime.
Running = the listed processes in state R (/proc/stat's procs_running is the whole host's inside
a container: 22 running of 14 tasks in the demo box).
Off the refresh (collect/_extras.py): the user (the real uid in /proc/<pid>/status, getpwuid
cached by uid) and the command line (/proc/<pid>/cmdline), cached by (pid, start time).
Per-process I/O: /proc/<pid>/io's read_bytes and write_bytes (bytes that went to storage, htop's
IO_READ / IO_WRITE), each file held open and read again with pread like stat. Measured: ~7 us
a process, a third more than the whole refresh; so a process whose stat line did not change (it
slept) has its I/O read every 4th refresh only, the others reuse the last bytes (a rate then
shows 0 for up to 3 refreshes, and the whole of its I/O in the 4th). Another user's process refuses the open (EACCES) without root: None, io_why "denied",
remembered per process; a kernel without I/O accounting has no file: io_why "n/a".
Threads (want_threads, the H key): /proc/<pid>/task/<tid>/stat of each thread (its comm sits in the
stat line, so no second file), for the processes with more than one thread; read afresh each
refresh, open and close (no descriptors held: H is the rare view). A process we may not list, or
that has gone, has none (thread_list None), no error. Nothing of this runs while want_threads is False.
"""
from __future__ import annotations

import os
import pwd
import sys
import time

from py_htop.collect._extras import Extras
from py_htop.collect._net import (listing_cached, make_nics, parse_proc_net_dev_pernic,
                                   totals_of)
from py_htop.collect.gpu import _AUTO, Gpus
from py_htop.model import Proc, Snapshot, SystemInfo, Thread

_SPARE_FDS = 64   # left for everything else in the process


def available() -> bool:
    return sys.platform.startswith("linux") and os.path.isdir("/proc/self")


class LinuxCollector:
    name = "linux"
    want_threads = False       # the app sets it while H shows the threads
    want_conns = False         # the app sets it while the Network tab (the sockets) is shown

    def __init__(self, extras_thread: bool = True, budget_ms: float = 3.0,
                 keep_open: bool = True, proc: str = "/proc", gpus: Gpus | None = None):
        if not available():
            raise OSError("the Linux collector needs /proc")
        self._proc = proc.encode()
        self._page = os.sysconf("SC_PAGE_SIZE")
        self._hz = os.sysconf("SC_CLK_TCK")
        self._keep = keep_open
        self._fds: dict[bytes, int] = {}
        self._parsed: dict[bytes, tuple[bytes, tuple]] = {}   # pid -> (stat line, its values)
        self._iofds: dict[bytes, tuple[int, tuple]] = {}      # pid -> (/proc/<pid>/io, process key)
        self._io_no: dict[bytes, tuple[str, tuple]] = {}      # pid -> (why it is refused, key)
        self._io_last: dict[bytes, tuple[bytes, tuple[int, int]]] = {}   # pid -> (io bytes, values)
        self._list_nics = proc == "/proc"      # psutil's interface list: not for a fake /proc
        self._rounds = 0
        self._fd_cap = self._raise_fd_limit() if keep_open else 0
        self._meter_fds: dict[str, int] = {}
        self._users: dict[int, str] = {}
        self._boot = 0.0
        for line in self._read_meter("stat").splitlines():
            if line.startswith(b"btime "):
                self._boot = float(line.split()[1])
                break
        self._prev_cpu: list[tuple[int, int]] | None = None
        self.extras = Extras(self._lookup, budget_ms=budget_ms, thread=extras_thread)
        # the GPU part is optional data; a fake /proc (the tests) has none unless given one
        self.gpus = gpus if gpus is not None else Gpus(_AUTO if proc == "/proc" else None)

    @staticmethod
    def _raise_fd_limit() -> int:
        """How many stat files we may hold: the soft limit, raised toward the hard one."""
        try:
            import resource
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            want = 65536 if hard == resource.RLIM_INFINITY else min(hard, 65536)
            if soft != resource.RLIM_INFINITY and soft < want:
                resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
                soft = want
            return (65536 if soft == resource.RLIM_INFINITY else soft) - _SPARE_FDS
        except (ImportError, ValueError, OSError):
            return 1024 - _SPARE_FDS

    # -- reading ----------------------------------------------------------------------------
    def _read_meter(self, name: str) -> bytes:
        fd = self._meter_fds.get(name)
        if fd is None:
            fd = self._meter_fds[name] = os.open(self._proc + b"/" + name.encode(), os.O_RDONLY)
        return os.pread(fd, 1 << 16, 0)

    def _stat(self, pid: bytes) -> bytes | None:
        """/proc/<pid>/stat's line, or None if the process is gone."""
        fds = self._fds
        fd = fds.get(pid)
        if fd is not None:
            try:
                data = os.pread(fd, 4096, 0)
                if data:
                    return data
            except OSError:
                pass
            os.close(fd)                 # its process is gone; the pid may have a new one
            del fds[pid]
        try:
            fd = os.open(self._proc + b"/" + pid + b"/stat", os.O_RDONLY)
        except OSError:
            return None
        try:
            data = os.read(fd, 4096)
        except OSError:
            os.close(fd)
            return None
        if self._keep and len(fds) < self._fd_cap:
            fds[pid] = fd
        else:
            os.close(fd)
        return data or None

    def _io(self, pid: bytes, key: tuple) -> tuple[int, int] | str:
        """(read_bytes, write_bytes) of the process, or why not: "denied" or "n/a" (or "" if it
        is gone: the next refresh will not list it)."""
        held = self._iofds.get(pid)
        if held is not None and held[1] != key:        # the pid's next process
            os.close(held[0])
            del self._iofds[pid]
            self._io_last.pop(pid, None)
            held = None
        if held is None:
            no = self._io_no.get(pid)
            if no is not None:
                if no[1] == key:
                    return no[0]
                del self._io_no[pid]
            try:
                fd = os.open(self._proc + b"/" + pid + b"/io", os.O_RDONLY)
            except PermissionError:
                self._io_no[pid] = ("denied", key)
                return "denied"
            except FileNotFoundError:
                return "n/a"
            except OSError:
                return ""
            if len(self._fds) + len(self._iofds) < self._fd_cap:
                self._iofds[pid] = (fd, key)
                held = (fd, key)
            else:                                       # no room to hold it: read, close
                try:
                    data = os.pread(fd, 512, 0)
                except OSError:
                    data = b""
                finally:
                    os.close(fd)
                return self._parse_io(pid, data)
        try:
            data = os.pread(held[0], 512, 0)
        except PermissionError:
            self._io_no[pid] = ("denied", key)
            return "denied"
        except OSError:
            data = b""
        if not data:
            os.close(held[0])
            del self._iofds[pid]
            return ""
        return self._parse_io(pid, data)

    def _parse_io(self, pid: bytes, data: bytes) -> tuple[int, int] | str:
        last = self._io_last.get(pid)
        if last is not None and last[0] == data:        # a sleeper's: the same bytes
            return last[1]
        try:
            i = data.index(b"\nread_bytes: ") + 13
            j = data.index(b"\nwrite_bytes: ") + 14
            v = (int(data[i:data.index(b"\n", i)]), int(data[j:data.index(b"\n", j)]))
        except ValueError:
            return "n/a"
        self._io_last[pid] = (data, v)
        return v

    def _threads(self, pid: bytes) -> list[Thread] | None:
        """The threads of one process from /proc/<pid>/task/*/stat; None if the list is refused
        or the process is gone. A thread that exits while we read is left out."""
        base = self._proc + b"/" + pid + b"/task"
        try:
            tids = os.listdir(base)
        except OSError:
            return None
        hz, out = self._hz, []
        for tid in tids:
            if not tid.isdigit():
                continue
            try:
                fd = os.open(base + b"/" + tid + b"/stat", os.O_RDONLY)
            except OSError:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                continue
            finally:
                os.close(fd)
            r = data.rfind(b")")
            try:
                f = data[r + 2:].split()
                out.append(Thread(int(tid), chr(f[0][0]), (int(f[11]) + int(f[12])) / hz,
                                  int(f[15]),
                                  data[data.find(b"(") + 1:r].decode("utf-8", "replace")))
            except (IndexError, ValueError):
                continue
        out.sort(key=lambda th: th.tid)
        return out or None

    def _user(self, uid: int) -> str:
        u = self._users.get(uid)
        if u is None:
            try:
                u = pwd.getpwuid(uid).pw_name
            except KeyError:
                u = str(uid)
            self._users[uid] = u
        return u

    # -- one refresh -----------------------------------------------------------------------
    def collect(self) -> Snapshot:
        t0 = time.perf_counter()
        hz, page, boot = self._hz, self._page, self._boot
        fds, stat, pread, parsed = self._fds, self._stat, os.pread, self._parsed
        extras, io_of = self.extras, self._io
        io_no, io_last, rounds = self._io_no, self._io_last, self._rounds
        want_threads = self.want_threads
        done, get = extras._done, extras.get       # the hot loop: a known key is one dict get
        deadline = extras.deadline()
        procs: list[Proc] = []
        append = procs.append
        keys = []
        threads_total = 0
        listed = [p for p in os.listdir(self._proc) if p.isdigit()]
        # Measured on a 4-core Celeron J3455 (233 processes): pread 9.6 us a process (the
        # kernel's own work), parse 4.4, Proc() 2.1; the rest was calls, now inlined here.
        # A sleeping process's stat line is the same bytes as last time: its parsed values
        # are reused (one bytes compare instead of a split and ten int()s).
        for pid in listed:
            fd = fds.get(pid)
            data = None
            if fd is not None:
                try:
                    data = pread(fd, 4096, 0)
                except OSError:
                    pass
            if not data:
                data = stat(pid)                # the slow path: new, or its process is gone
                if data is None:
                    continue
            last = parsed.get(pid)
            asleep = last is not None and last[0] == data
            if asleep:
                v = last[1]                     # unchanged since the last refresh (asleep)
            else:
                r = data.rfind(b")")
                f = data[r + 2:].split()
                start = int(f[19])
                v = (int(pid), int(f[1]), data[data.find(b"(") + 1:r].decode("utf-8", "replace"),
                     chr(f[0][0]), int(f[16]), int(f[15]), int(f[17]), int(f[21]) * page,
                     int(f[20]), (int(f[11]) + int(f[12])) / hz, boot + start / hz,
                     (int(pid), start))
                parsed[pid] = (data, v)
            key = v[11]
            keys.append(key)
            threads_total += v[6]
            ex = done.get(key) or get(v[0], key, pid, deadline) or (None, None)
            p = Proc(v[0], v[1], v[2], ex[0], v[3], v[4], v[5], v[6], v[7], v[8], v[9],
                     v[10], ex[1])
            if want_threads and v[6] > 1:
                p.thread_list = self._threads(pid)
            if asleep and (rounds + v[0]) & 3:   # its stat line is unchanged: its I/O is read
                lastio = io_last.get(pid)         # every 4th refresh (a sleeper's bytes are the
                if lastio is not None:            # same: a refresh in the sum costs 8 us a process)
                    p.io_read, p.io_write = lastio[1]
                    append(p)
                    continue
                no = io_no.get(pid)
                if no is not None:
                    p.io_why = no[0]
                    append(p)
                    continue
            io = io_of(pid, key)                # the rest: new, changed, gone
            if io.__class__ is tuple:
                p.io_read, p.io_write = io
            else:
                p.io_why = io
            append(p)
        self._rounds += 1                 # forget the processes gone from /proc: at once when
        if (len(fds) > len(listed) or len(parsed) > len(listed) or len(self._iofds) > len(listed)
                or not self._rounds % 30):
            alive = set(listed)           # we hold more than is listed, and now and then
            for pid in [k for k in self._fds if k not in alive]:
                os.close(self._fds.pop(pid))
            for pid in [k for k in parsed if k not in alive]:
                del parsed[pid]
            for pid in [k for k in self._iofds if k not in alive]:
                os.close(self._iofds.pop(pid)[0])
            for d in (self._io_no, self._io_last):
                for pid in [k for k in d if k not in alive]:
                    del d[pid]
        extras.seen(keys)
        system = self._meters()
        system.tasks, system.threads = len(procs), threads_total
        system.running = sum(p.state == "R" for p in procs)
        self.gpus.fill(procs, system)
        if self.want_conns:                # the Network tab is shown: its sockets (nothing otherwise)
            from py_htop.collect import conns
            if getattr(self, "_conns", None) is None:
                self._conns = conns.Conns("linux", conns.LinuxConns(self._proc.decode(), diag=self._list_nics).read)
            self._conns.fill(system)
        return Snapshot(procs, system, time.monotonic(), (time.perf_counter() - t0) * 1000,
                        self.name)

    def _meters(self) -> SystemInfo:
        cores: list[tuple[int, int]] = []
        for line in self._read_meter("stat").splitlines():
            if line.startswith(b"cpu") and line[3:4] != b" ":
                v = [int(x) for x in line.split()[1:]]
                idle = v[3] + (v[4] if len(v) > 4 else 0)            # idle + iowait
                total = sum(v[:8])                                    # guest is inside user
                cores.append((total - idle, total))
        prev = self._prev_cpu if self._prev_cpu and len(self._prev_cpu) == len(cores) else None
        self._prev_cpu = cores
        pct = []
        for i, (busy, total) in enumerate(cores):
            b0, t0 = prev[i] if prev else (0, 0)    # the first call: since boot
            dt = total - t0
            pct.append(min(100.0, max(0.0, (busy - b0) * 100.0 / dt)) if dt > 0 else 0.0)
        mem = {}
        for line in self._read_meter("meminfo").splitlines():
            k, _, v = line.partition(b":")
            if k in (b"MemTotal", b"MemAvailable", b"MemFree", b"SwapTotal", b"SwapFree"):
                mem[k] = int(v.split()[0]) * 1024
        total = mem.get(b"MemTotal", 0)
        avail = mem.get(b"MemAvailable", mem.get(b"MemFree", 0))
        try:
            pernic = parse_proc_net_dev_pernic(self._read_meter("net/dev"))
        except OSError:
            pernic = None
        net = totals_of({k: v for k, v in pernic.items() if k != "lo"} if pernic else None)
        if pernic and net is None:
            net = (0, 0)
        nics = make_nics(pernic, listing_cached() if self._list_nics else None)
        la = self._read_meter("loadavg").split()
        up = self._read_meter("uptime").split()
        return SystemInfo(cpu_pct=pct, mem_total=total, mem_used=total - avail,
                          swap_total=mem.get(b"SwapTotal", 0),
                          swap_used=mem.get(b"SwapTotal", 0) - mem.get(b"SwapFree", 0),
                          load=(float(la[0]), float(la[1]), float(la[2])),
                          uptime=float(up[0]), net_rx=net[0] if net else 0,
                          net_tx=net[1] if net else 0, net_ok=net is not None, nics=nics)

    # -- the extras, off the refresh -------------------------------------------------------
    def _lookup(self, pid: int, key, hint) -> tuple[str, str]:
        path = self._proc + b"/" + hint
        try:   # the real uid, as psutil and macOS: /proc/<pid>'s owner is root for a
            with open(path + b"/status", "rb") as f:   # non-dumpable process (measured: 3 of 608)
                status = f.read()
            i = status.index(b"\nUid:")
            uid = int(status[i + 5:status.index(b"\n", i + 5)].split()[0])
        except (OSError, ValueError):
            return ("?", "")
        user = self._user(uid)
        try:
            fd = os.open(path + b"/cmdline", os.O_RDONLY)
            try:
                chunks = []
                while True:
                    b = os.read(fd, 1 << 16)
                    if not b:
                        break
                    chunks.append(b)
                    if sum(map(len, chunks)) >= 1 << 18:   # a command line past 256 KiB: enough
                        break
            finally:
                os.close(fd)
        except OSError:
            return (user, "")
        cmd = b"".join(chunks).rstrip(b"\0").replace(b"\0", b" ")
        return (user, cmd.decode("utf-8", "replace"))

    def close(self) -> None:
        self.extras.close()
        self.gpus.close()
        for fd in (list(self._fds.values()) + list(self._meter_fds.values())
                   + [h[0] for h in self._iofds.values()]):
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()
        self._iofds.clear()
        self._meter_fds.clear()
