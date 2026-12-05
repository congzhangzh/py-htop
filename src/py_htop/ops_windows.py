"""Process operations on Windows, through the Win32 API (ctypes): end, end the tree, the
priority classes, suspend/resume, affinity. Owner: comp-ops.

A refusal is a Result with a Reason, never an exception. Windows says ERROR_ACCESS_DENIED for
three different things, and the UI must say which (`why_denied`):
  - a protected process (ProcessProtectionLevelInfo is not NONE; the Idle and System
    processes; or we are elevated and still refused)                 -> PROTECTED
  - another user's process (its token's user SID is not ours, read from the token or,
    when its token is closed to us, from WTSEnumerateProcesses)        -> OTHER_USER
  - our own process, yet refused (it runs elevated, we don't)          -> NEEDS_ADMIN
OpenProcess on a pid that is gone fails with ERROR_INVALID_PARAMETER: GONE. A process that has
exited but whose handle someone still holds also refuses TerminateProcess with ACCESS_DENIED;
GetExitCodeProcess tells it apart: GONE.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes as w

from py_htop.ops import (Reason, Result, Signal, win_class_for, win_class_name,
                         win_priority_result)

PROCESS_TERMINATE = 0x0001
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_SUSPEND_RESUME = 0x0800
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS, TOKEN_ELEVATION_CLASS = 1, 20
PROCESS_PROTECTION_LEVEL_INFO = 7               # PROCESS_INFORMATION_CLASS
PROTECTION_LEVEL_NONE = 0xFFFFFFFE
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED, ERROR_INVALID_PARAMETER = 5, 87
END_EXIT_CODE = 1                               # what an ended process exits with

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_nt = ctypes.WinDLL("ntdll")
_wts = ctypes.WinDLL("wtsapi32", use_last_error=True)


def _fn(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = res, list(args)
    return f


PDWORD_PTR = ctypes.POINTER(ctypes.c_size_t)
OpenProcess = _fn(_k32, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
CloseHandle = _fn(_k32, "CloseHandle", w.BOOL, w.HANDLE)
TerminateProcess = _fn(_k32, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
GetExitCodeProcess = _fn(_k32, "GetExitCodeProcess", w.BOOL, w.HANDLE, w.LPDWORD)
GetPriorityClass = _fn(_k32, "GetPriorityClass", w.DWORD, w.HANDLE)
SetPriorityClass = _fn(_k32, "SetPriorityClass", w.BOOL, w.HANDLE, w.DWORD)
GetProcessAffinityMask = _fn(_k32, "GetProcessAffinityMask", w.BOOL, w.HANDLE, PDWORD_PTR,
                             PDWORD_PTR)
SetProcessAffinityMask = _fn(_k32, "SetProcessAffinityMask", w.BOOL, w.HANDLE, ctypes.c_size_t)
GetProcessInformation = _fn(_k32, "GetProcessInformation", w.BOOL, w.HANDLE, ctypes.c_int,
                            w.LPVOID, w.DWORD)
GetCurrentProcess = _fn(_k32, "GetCurrentProcess", w.HANDLE)
OpenProcessToken = _fn(_adv, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD,
                       ctypes.POINTER(w.HANDLE))
GetTokenInformation = _fn(_adv, "GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID,
                          w.DWORD, w.LPDWORD)
EqualSid = _fn(_adv, "EqualSid", w.BOOL, w.LPVOID, w.LPVOID)
NtSuspendProcess = _fn(_nt, "NtSuspendProcess", w.LONG, w.HANDLE)
NtResumeProcess = _fn(_nt, "NtResumeProcess", w.LONG, w.HANDLE)
RtlNtStatusToDosError = _fn(_nt, "RtlNtStatusToDosError", w.ULONG, w.LONG)
IsProcessInJob = _fn(_k32, "IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL))
QueryInformationJobObject = _fn(_k32, "QueryInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int,
                                w.LPVOID, w.DWORD, w.LPDWORD)
JOB_OBJECT_BASIC_LIMIT_INFORMATION_CLASS = 2
JOB_OBJECT_LIMIT_PRIORITY_CLASS = 0x00000020


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD)]


class WTS_PROCESS_INFOW(ctypes.Structure):
    _fields_ = [("SessionId", w.DWORD), ("ProcessId", w.DWORD), ("pProcessName", w.LPWSTR),
                ("pUserSid", w.LPVOID)]


WTSEnumerateProcessesW = _fn(_wts, "WTSEnumerateProcessesW", w.BOOL, w.HANDLE, w.DWORD, w.DWORD,
                             ctypes.POINTER(ctypes.POINTER(WTS_PROCESS_INFOW)), w.LPDWORD)
WTSFreeMemory = _fn(_wts, "WTSFreeMemory", None, w.LPVOID)


def job_note(h) -> str:
    """Why Windows may keep a priority class: the process is in a job object. Another
    process's job cannot be opened by its handle, but our own can be queried (NULL), and our
    children share it: so name our job's priority-class limit when it has one."""
    inside = w.BOOL(False)
    if not IsProcessInJob(h, None, ctypes.byref(inside)) or not inside:
        return ""
    mine = w.BOOL(False)
    info = JOBOBJECT_BASIC_LIMIT_INFORMATION()
    if IsProcessInJob(GetCurrentProcess(), None, ctypes.byref(mine)) and mine and \
            QueryInformationJobObject(None, JOB_OBJECT_BASIC_LIMIT_INFORMATION_CLASS,
                                      ctypes.byref(info), ctypes.sizeof(info), None) and \
            info.LimitFlags & JOB_OBJECT_LIMIT_PRIORITY_CLASS:
        return (f"it runs in a job object; py-htop's own job fixes the priority class at "
                f"{win_class_name(info.PriorityClass)}")
    return "it runs in a job object, which may fix its priority class"


class _Failed(Exception):
    """An internal shortcut: carries a Result out of a helper."""

    def __init__(self, result: Result):
        self.result = result


def _err_text(code: int) -> str:
    return f"WinError {code}: {ctypes.FormatError(code).strip()}"


# -- who are we, and is the process protected / ours ----------------------------------------
def _token_info(token, cls: int) -> ctypes.Array | None:
    need = w.DWORD(0)
    GetTokenInformation(token, cls, None, 0, ctypes.byref(need))
    if not need.value:
        return None
    buf = ctypes.create_string_buffer(need.value)
    if not GetTokenInformation(token, cls, buf, need, ctypes.byref(need)):
        return None
    return buf


def _token_of(handle) -> tuple[ctypes.Array | None, bool | None]:
    """(the token's TOKEN_USER buffer, elevated?) of a process handle; None where refused."""
    tok = w.HANDLE()
    if not OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(tok)):
        return None, None
    try:
        user = _token_info(tok, TOKEN_USER_CLASS)
        el = _token_info(tok, TOKEN_ELEVATION_CLASS)
        return user, (bool(w.DWORD.from_buffer(el).value) if el is not None else None)
    finally:
        CloseHandle(tok)


def _sid_ptr(token_user: ctypes.Array) -> int:
    return ctypes.c_void_p.from_buffer(token_user).value   # TOKEN_USER.User.Sid, first field


_ME: tuple[ctypes.Array | None, bool] | None = None


def me() -> tuple[ctypes.Array | None, bool]:
    """Our own TOKEN_USER and whether we run elevated (cached: it never changes)."""
    global _ME
    if _ME is None:
        user, el = _token_of(GetCurrentProcess())
        _ME = (user, bool(el))
    return _ME


def _owner_is_me_wts(pid: int) -> bool | None:
    """Through the terminal services' process list, which carries each process's user SID
    even when its token is closed to us. None: not found or no SID."""
    my_user, _ = me()
    if my_user is None:
        return None
    arr = ctypes.POINTER(WTS_PROCESS_INFOW)()
    n = w.DWORD(0)
    if not WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(arr), ctypes.byref(n)):
        return None
    try:
        for i in range(n.value):
            if arr[i].ProcessId == pid:
                sid = arr[i].pUserSid
                return None if not sid else bool(EqualSid(sid, _sid_ptr(my_user)))
        return None
    finally:
        WTSFreeMemory(arr)


def _protected(handle) -> bool:
    info = w.DWORD(PROTECTION_LEVEL_NONE)
    if GetProcessInformation(handle, PROCESS_PROTECTION_LEVEL_INFO, ctypes.byref(info), 4):
        return info.value != PROTECTION_LEVEL_NONE
    return False


def why_denied(pid: int, detail: str) -> Result:
    """ERROR_ACCESS_DENIED on pid: protected, another user's, or needs admin? Reads only."""
    _, elevated = me()
    if pid in (0, 4):
        return Result(pid, False, Reason.PROTECTED, detail)
    h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        code = ctypes.get_last_error()
        if code == ERROR_INVALID_PARAMETER:
            return Result(pid, False, Reason.GONE, detail)
        return Result(pid, False, Reason.PROTECTED if elevated else Reason.NEEDS_ADMIN, detail)
    try:
        if _protected(h):
            return Result(pid, False, Reason.PROTECTED, detail)
        user, _ = _token_of(h)
    finally:
        CloseHandle(h)
    my_user, _ = me()
    if user is not None and my_user is not None:
        mine = bool(EqualSid(_sid_ptr(user), _sid_ptr(my_user)))
    else:
        mine = _owner_is_me_wts(pid)
    if mine is False:
        return Result(pid, False, Reason.OTHER_USER, detail)
    if elevated:
        return Result(pid, False, Reason.PROTECTED, detail)
    return Result(pid, False, Reason.NEEDS_ADMIN, detail)


# -- opening a process for an operation -------------------------------------------------------
class _Proc:
    """`with _Proc(pid, access, "what") as h:` a handle, or _Failed with the Result."""

    def __init__(self, pid: int, access: int, what: str):
        self.pid, self.access, self.what, self.h = pid, access, what, None

    def __enter__(self):
        if self.pid in (0, 4) or self.pid < 0:
            raise _Failed(Result(self.pid, False, Reason.PROTECTED, f"pid {self.pid}: the system"))
        self.h = OpenProcess(self.access | PROCESS_QUERY_LIMITED_INFORMATION, False, self.pid)
        if not self.h:
            raise _Failed(self.fail(ctypes.get_last_error(), "OpenProcess"))
        return self.h

    def __exit__(self, *exc):
        if self.h:
            CloseHandle(self.h)
        return False

    def fail(self, code: int, call: str | None = None) -> Result:
        detail = f"{call or self.what}: {_err_text(code)}"
        if code == ERROR_INVALID_PARAMETER and call == "OpenProcess":
            return Result(self.pid, False, Reason.GONE, detail)
        if code == ERROR_ACCESS_DENIED:
            if self.h and not _alive(self.h):
                return Result(self.pid, False, Reason.GONE, detail)
            return why_denied(self.pid, detail)
        return Result(self.pid, False, Reason.FAILED, detail)


def _alive(h) -> bool:
    code = w.DWORD(0)
    return not GetExitCodeProcess(h, ctypes.byref(code)) or code.value == STILL_ACTIVE


def _do(pid: int, access: int, what: str, act) -> Result:
    """Open pid with access, run act(handle) -> True or a Win32 error code."""
    p = _Proc(pid, access, what)
    try:
        with p as h:
            got = act(h)
            if got is True:
                return Result(pid, True)
            if isinstance(got, Result):
                return got
            return p.fail(got)
    except _Failed as f:
        return f.result


def _last(ok: int) -> bool | int:
    return True if ok else ctypes.get_last_error()




class WindowsOps:
    """The real operations on Windows."""

    END = Signal("win.end", 0)
    END_TREE = Signal("win.end_tree", -1)

    def signals(self) -> list[Signal]:
        return [self.END, self.END_TREE]

    def send(self, pid: int, sig: Signal) -> Result:
        if sig.number == -1 or sig.key == "win.end_tree":
            res = self.end_tree(pid)
            bad = [r for r in res if not r.ok]
            return bad[0] if bad else res[-1]
        if sig.key in ("win.end", "sig.term", "sig.kill") or sig.number == 0:
            return self.end(pid)
        if sig.key == "sig.stop":
            return self.suspend(pid)
        if sig.key == "sig.cont":
            return self.resume(pid)
        return Result(pid, False, Reason.UNSUPPORTED, f"{sig.key}: no such signal on Windows")

    def end(self, pid: int) -> Result:
        if pid == os.getpid():
            return Result(pid, False, Reason.PROTECTED, "py-htop does not end itself")

        def act(h):
            if not _alive(h):
                return Result(pid, False, Reason.GONE, "it had already ended")
            return _last(TerminateProcess(h, END_EXIT_CODE))
        return _do(pid, PROCESS_TERMINATE, "TerminateProcess", act)

    def end_tree(self, pid: int) -> list[Result]:
        """End pid and its descendants, the deepest first. The tree comes from psutil, which
        drops a "child" whose pid was reused (it started before its parent); each one is
        checked again (is_running compares the start time) just before it is ended."""
        import psutil

        from py_htop.ops_posix import deepest_first
        if pid in (0, 4) or pid < 0:
            return [Result(pid, False, Reason.PROTECTED, f"pid {pid}: the system")]
        try:
            root = psutil.Process(pid)
            kids = root.children(recursive=True)
        except psutil.NoSuchProcess:
            return [Result(pid, False, Reason.GONE, "the tree's root ended")]
        except psutil.AccessDenied:
            return [why_denied(pid, "children: access denied")]
        out = []
        for p in deepest_first(root, kids) + [root]:
            try:
                running = p.is_running()
            except psutil.Error:
                running = False
            out.append(self.end(p.pid) if running
                       else Result(p.pid, False, Reason.GONE, "ended meanwhile"))
        return out

    def set_nice(self, pid: int, nice: int) -> Result:
        def act(h):
            cur = GetPriorityClass(h)
            if not cur:
                return ctypes.get_last_error()
            want = win_class_for(nice, cur)
            if want == cur:
                return True
            if not SetPriorityClass(h, want):
                return ctypes.get_last_error()
            got = GetPriorityClass(h)          # the truth: Windows may say yes and keep it
            if got == want:
                return True
            return win_priority_result(pid, want, got, job_note(h))
        return _do(pid, PROCESS_SET_INFORMATION, "SetPriorityClass", act)

    def _nt(self, pid: int, call, name: str) -> Result:
        if pid == os.getpid():
            return Result(pid, False, Reason.PROTECTED, "py-htop does not suspend itself")

        def act(h):
            st = call(h)
            if st >= 0:
                return True
            return RtlNtStatusToDosError(st) or ERROR_ACCESS_DENIED
        return _do(pid, PROCESS_SUSPEND_RESUME, name, act)

    def suspend(self, pid: int) -> Result:
        return self._nt(pid, NtSuspendProcess, "NtSuspendProcess")

    def resume(self, pid: int) -> Result:
        return self._nt(pid, NtResumeProcess, "NtResumeProcess")

    def get_affinity(self, pid: int) -> list[int] | Result:
        got: list[int] = []

        def act(h):
            proc, system = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if not GetProcessAffinityMask(h, ctypes.byref(proc), ctypes.byref(system)):
                return ctypes.get_last_error()
            got.extend(i for i in range(64) if proc.value >> i & 1)
            return True
        r = _do(pid, 0, "GetProcessAffinityMask", act)
        return got if r.ok else r

    def set_affinity(self, pid: int, cpus: list[int]) -> Result:
        if not cpus:
            return Result(pid, False, Reason.FAILED, "no CPU chosen")
        if max(cpus) >= 64 or min(cpus) < 0:
            return Result(pid, False, Reason.UNSUPPORTED,
                          "CPU index past 63: processor groups are not supported")
        mask = 0
        for c in cpus:
            mask |= 1 << c

        def act(h):
            proc, system = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if GetProcessAffinityMask(h, ctypes.byref(proc), ctypes.byref(system)) \
                    and mask & ~system.value:
                return Result(pid, False, Reason.FAILED, f"no such CPU: mask {mask:#x}, "
                              f"the system has {system.value:#x}")
            return _last(SetProcessAffinityMask(h, mask))
        return _do(pid, PROCESS_SET_INFORMATION, "SetProcessAffinityMask", act)
