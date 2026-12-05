"""Process operations on Linux and macOS (and other POSIX systems): signals, nice, the tree,
suspend/resume, affinity. Owner: comp-ops.

A refusal is a Result with a Reason, never an exception. The kernel says EPERM / EACCES; we
split that by who owns the process:
  - we are root and still refused          -> PROTECTED (init, macOS SIP, a kernel thread)
  - the process belongs to another user    -> OTHER_USER
  - it is ours, yet refused                -> NEEDS_ADMIN (a lower nice, a setuid program)
ESRCH is GONE. A pid of 0 or below is refused before the kernel sees it: os.kill(0, …) signals
our own process group and os.kill(-1, …) every process we may signal.
"""
from __future__ import annotations

import errno
import os
import signal as _signal

from py_htop.ops import Reason, Result, Signal

# What F9 offers, in this order (the first is what `k` sends): the numbers come from this OS
# (SIGSTOP is 19 on Linux, 17 on macOS).
_OFFER = (("sig.term", "SIGTERM"), ("sig.kill", "SIGKILL"), ("sig.hup", "SIGHUP"),
          ("sig.int", "SIGINT"), ("sig.stop", "SIGSTOP"), ("sig.cont", "SIGCONT"))

NICE_MIN, NICE_MAX = -20, 19


def _owner_uid(pid: int) -> int | None:
    """The real uid that owns pid, or None when we cannot tell."""
    try:
        return os.stat(f"/proc/{pid}").st_uid         # Linux: no psutil call needed
    except OSError:
        pass
    try:
        import psutil
        return psutil.Process(pid).uids().real
    except Exception:
        return None


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True                                    # EPERM: it exists, it is not ours
    return True


def refusal(pid: int, err: OSError, what: str) -> Result:
    """Turn the kernel's refusal into a Result: who refused, and the OS's own words."""
    code = err.errno or 0
    detail = f"{what}: {errno.errorcode.get(code, code)} ({os.strerror(code) if code else err})"
    if code == errno.ESRCH:
        return Result(pid, False, Reason.GONE, detail)
    if code in (errno.EPERM, errno.EACCES):
        if os.geteuid() == 0:
            return Result(pid, False, Reason.PROTECTED, detail)
        owner = _owner_uid(pid)
        if owner is None and not _exists(pid):
            return Result(pid, False, Reason.GONE, detail)
        if owner is not None and owner != os.geteuid():
            return Result(pid, False, Reason.OTHER_USER, detail)
        return Result(pid, False, Reason.NEEDS_ADMIN, detail)
    return Result(pid, False, Reason.FAILED, detail)


def _bad_pid(pid: int) -> Result | None:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return Result(pid, False, Reason.PROTECTED, f"pid {pid!r}: not a single process")
    return None


def deepest_first(root, kids: list) -> list:
    """psutil children sorted the deepest first (a grandchild before its parent)."""
    parents = {}
    for k in kids:
        try:
            parents[k.pid] = k.ppid()
        except Exception:
            parents[k.pid] = root.pid

    def depth(p: int) -> int:
        n = 0
        while p != root.pid and n < 4096:
            p = parents.get(p, root.pid)
            n += 1
        return n

    return sorted(kids, key=lambda k: -depth(k.pid))


class PosixOps:
    """The real operations on a POSIX system (Linux, macOS, the BSDs)."""

    def __init__(self) -> None:
        self._signals = [Signal(key, int(getattr(_signal, name)))
                         for key, name in _OFFER if hasattr(_signal, name)]
        self._stop = int(_signal.SIGSTOP)
        self._cont = int(_signal.SIGCONT)

    def signals(self) -> list[Signal]:
        return list(self._signals)

    def send(self, pid: int, sig: Signal) -> Result:
        if bad := _bad_pid(pid):
            return bad
        if sig.number == self._stop and pid == os.getpid():
            # stopping ourselves would freeze the screen with nobody left to send CONT
            return Result(pid, False, Reason.PROTECTED, "py-htop does not stop itself")
        try:
            os.kill(pid, sig.number)
        except OSError as e:
            return refusal(pid, e, f"kill({sig.number})")
        return Result(pid, True)

    def end_tree(self, pid: int) -> list[Result]:
        """SIGTERM to pid and every descendant, the deepest first, so a parent never sees
        its children die and starts new ones before its own turn. The tree is read once
        through psutil, which drops a "child" whose pid was reused (it started before its
        parent); each process is checked again just before its signal."""
        if bad := _bad_pid(pid):
            return [bad]
        import psutil
        try:
            root = psutil.Process(pid)
            kids = root.children(recursive=True)
        except psutil.NoSuchProcess:
            return [Result(pid, False, Reason.GONE, "the tree's root ended")]
        except psutil.AccessDenied as e:
            return [refusal(pid, PermissionError(errno.EPERM, str(e)), "children")]
        order = deepest_first(root, kids) + [root]
        out = []
        for p in order:
            if p.pid == os.getpid():
                out.append(Result(p.pid, False, Reason.PROTECTED, "py-htop does not end itself"))
                continue
            try:
                p.send_signal(_signal.SIGTERM)    # psutil refuses a pid that was reused
            except psutil.NoSuchProcess:
                out.append(Result(p.pid, False, Reason.GONE, "ended meanwhile"))
            except psutil.AccessDenied:
                out.append(refusal(p.pid, PermissionError(errno.EPERM, "EPERM"), "kill(15)"))
            except OSError as e:
                out.append(refusal(p.pid, e, "kill(15)"))
            else:
                out.append(Result(p.pid, True))
        return out

    def set_nice(self, pid: int, nice: int) -> Result:
        if bad := _bad_pid(pid):
            return bad
        nice = max(NICE_MIN, min(NICE_MAX, int(nice)))
        try:
            os.setpriority(os.PRIO_PROCESS, pid, nice)
        except OSError as e:
            return refusal(pid, e, f"setpriority({nice})")
        return Result(pid, True)

    def suspend(self, pid: int) -> Result:
        return self.send(pid, Signal("sig.stop", self._stop))

    def resume(self, pid: int) -> Result:
        return self.send(pid, Signal("sig.cont", self._cont))

    def get_affinity(self, pid: int) -> list[int] | Result:
        if bad := _bad_pid(pid):
            return bad
        if not hasattr(os, "sched_getaffinity"):
            return Result(pid, False, Reason.UNSUPPORTED, "no CPU affinity on this OS")
        try:
            return sorted(os.sched_getaffinity(pid))
        except OSError as e:
            return refusal(pid, e, "sched_getaffinity")

    def set_affinity(self, pid: int, cpus: list[int]) -> Result:
        if bad := _bad_pid(pid):
            return bad
        if not hasattr(os, "sched_setaffinity"):
            return Result(pid, False, Reason.UNSUPPORTED, "no CPU affinity on this OS")
        if not cpus:
            return Result(pid, False, Reason.FAILED, "no CPU chosen")
        try:
            os.sched_setaffinity(pid, set(cpus))
        except OSError as e:
            return refusal(pid, e, "sched_setaffinity")
        return Result(pid, True)
