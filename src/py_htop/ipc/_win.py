"""The IPC channel's Windows transport: a named pipe only this user may open. Owner: comp-ops.

The pipe `\\\\.\\pipe\\py-htop-<user SID>-<pid>` is made with a DACL that allows this user's SID
alone (`D:P(A;;GA;;;<SID>)`, protected: nothing inherited), PIPE_REJECT_REMOTE_CLIENTS (no SMB),
and FILE_FLAG_FIRST_PIPE_INSTANCE on the first instance, so a pipe of that name made before us
by someone else makes serve() fail instead of sharing a name with it.
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes as w

PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_TYPE_BYTE, PIPE_READMODE_BYTE, PIPE_WAIT = 0, 0, 0
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
INVALID_HANDLE_VALUE = w.HANDLE(-1).value
ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED = 109, 232, 233
ERROR_PIPE_BUSY, ERROR_PIPE_CONNECTED = 231, 535

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)


def _fn(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = res, list(args)
    return f


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", w.LPVOID),
                ("bInheritHandle", w.BOOL)]


CreateNamedPipeW = _fn(_k32, "CreateNamedPipeW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD,
                       w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES))
ConnectNamedPipe = _fn(_k32, "ConnectNamedPipe", w.BOOL, w.HANDLE, w.LPVOID)
DisconnectNamedPipe = _fn(_k32, "DisconnectNamedPipe", w.BOOL, w.HANDLE)
ReadFile = _fn(_k32, "ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, w.LPDWORD, w.LPVOID)
WriteFile = _fn(_k32, "WriteFile", w.BOOL, w.HANDLE, w.LPCVOID, w.DWORD, w.LPDWORD, w.LPVOID)
CloseHandle = _fn(_k32, "CloseHandle", w.BOOL, w.HANDLE)
CancelIoEx = _fn(_k32, "CancelIoEx", w.BOOL, w.HANDLE, w.LPVOID)
CreateFileW = _fn(_k32, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD,
                  w.DWORD, w.HANDLE)
WaitNamedPipeW = _fn(_k32, "WaitNamedPipeW", w.BOOL, w.LPCWSTR, w.DWORD)
LocalFree = _fn(_k32, "LocalFree", w.HLOCAL, w.HLOCAL)
ConvertSidToStringSidW = _fn(_adv, "ConvertSidToStringSidW", w.BOOL, w.LPVOID,
                             ctypes.POINTER(w.LPWSTR))
ConvertSD = _fn(_adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL, w.LPCWSTR,
                w.DWORD, ctypes.POINTER(w.LPVOID), w.PULONG)

GENERIC_READ, GENERIC_WRITE, OPEN_EXISTING = 0x80000000, 0x40000000, 3
_SID: str | None = None


def my_sid() -> str:
    global _SID
    if _SID is None:
        from py_htop.ops_windows import _sid_ptr, me
        user, _ = me()
        if user is None:
            raise OSError("cannot read this process's user SID")
        s = w.LPWSTR()
        if not ConvertSidToStringSidW(_sid_ptr(user), ctypes.byref(s)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            _SID = s.value
        finally:
            LocalFree(ctypes.cast(s, w.HLOCAL))
    return _SID


def pipe_prefix() -> str:
    return f"py-htop-{my_sid()}-"


def _check(ok) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


class PipeConn:
    def __init__(self, h) -> None:
        self.h, self.closed = h, False

    def recv(self, n: int) -> bytes:
        buf = ctypes.create_string_buffer(n)
        got = w.DWORD(0)
        if not ReadFile(self.h, buf, n, ctypes.byref(got), None):
            code = ctypes.get_last_error()
            if code in (ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED, 995):
                return b""                         # 995: cancelled by close()
            raise ctypes.WinError(code)
        return buf.raw[:got.value]

    def sendall(self, b: bytes) -> None:
        view = memoryview(b)
        while view:
            done = w.DWORD(0)
            _check(WriteFile(self.h, bytes(view[:65536]), min(len(view), 65536),
                             ctypes.byref(done), None))
            view = view[done.value:]

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        CancelIoEx(self.h, None)                   # wakes a thread blocked in ReadFile
        CloseHandle(self.h)


class _ServerConn(PipeConn):
    def close(self) -> None:
        if not self.closed:
            CancelIoEx(self.h, None)
            DisconnectNamedPipe(self.h)
        super().close()


class PipeListener:
    def __init__(self, name: str | None = None) -> None:
        self.address = name or f"\\\\.\\pipe\\{pipe_prefix()}{os.getpid()}"
        sd = w.LPVOID()
        _check(ConvertSD(f"D:P(A;;GA;;;{my_sid()})", 1, ctypes.byref(sd), None))
        self._sd = sd
        self._sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
        self.closed = False
        self._next = self._instance(first=True)    # fails here if the name is taken

    def _instance(self, first: bool = False):
        h = CreateNamedPipeW(self.address,
                             PIPE_ACCESS_DUPLEX | (FILE_FLAG_FIRST_PIPE_INSTANCE if first else 0),
                             PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT
                             | PIPE_REJECT_REMOTE_CLIENTS,
                             PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, ctypes.byref(self._sa))
        if h == INVALID_HANDLE_VALUE or not h:
            raise ctypes.WinError(ctypes.get_last_error())
        return h

    def accept(self) -> _ServerConn | None:
        h = self._next
        ok = ConnectNamedPipe(h, None) or ctypes.get_last_error() == ERROR_PIPE_CONNECTED
        code = ctypes.get_last_error()
        if self.closed:                            # woken by close(): the name goes with h
            CloseHandle(h)
            return None
        self._next = self._instance()             # the next client has an instance waiting
        if not ok:
            CloseHandle(h)
            raise ctypes.WinError(code)
        return _ServerConn(h)

    def close(self) -> None:
        """Wake the accept thread by connecting once; it closes the last instance. (The
        security descriptor stays: a few bytes, once per process.)"""
        if self.closed:
            return
        self.closed = True
        try:
            connect(self.address, 1.0).close()
        except OSError:
            pass


def connect(address: str, timeout: float) -> PipeConn:
    end = time.monotonic() + timeout
    while True:
        h = CreateFileW(address, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if h != INVALID_HANDLE_VALUE and h:
            return PipeConn(h)
        code = ctypes.get_last_error()
        if code != ERROR_PIPE_BUSY or time.monotonic() >= end:
            raise ctypes.WinError(code)
        WaitNamedPipeW(address, max(1, int((end - time.monotonic()) * 1000)))
