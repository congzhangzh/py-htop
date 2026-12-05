"""The Windows console for term.open(): VT on both sides, UTF-8 code pages, input records read
as text (with ENABLE_VIRTUAL_TERMINAL_INPUT the console turns keys and SGR mouse into the same
escape sequences a POSIX terminal sends, so one parser serves both), and the size from the
screen buffer info (the window, not the scrollback). Ctrl+C is a key (processed input off):
TermInput.read() raises KeyboardInterrupt for it."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

STD_INPUT_HANDLE, STD_OUTPUT_HANDLE = -10, -11
ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_WINDOW_INPUT = 0x0008
ENABLE_EXTENDED_FLAGS = 0x0080      # with QUICK_EDIT left out: a mouse drag is ours, not a selection
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
ENABLE_PROCESSED_OUTPUT = 0x0001
ENABLE_WRAP_AT_EOL_OUTPUT = 0x0002
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
DISABLE_NEWLINE_AUTO_RETURN = 0x0008
KEY_EVENT, WINDOW_BUFFER_SIZE_EVENT = 0x0001, 0x0004
# keys that only modify: ConPTY wraps a char it types with their presses (Shift down, 'A', Shift up),
# each a record whose char is zero (VK_SHIFT CONTROL MENU CAPITAL, L/R WIN, NUMLOCK SCROLL, L/R SHIFT CONTROL MENU)
_MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0x90, 0x91, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})
WAIT_OBJECT_0 = 0
CP_UTF8 = 65001


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT),
                ("Right", wintypes.SHORT), ("Bottom", wintypes.SHORT)]


class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", SMALL_RECT), ("dwMaximumWindowSize", COORD)]


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("UnicodeChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


def key_text(ke: KEY_EVENT_RECORD) -> str:
    """The text one key record adds to the input: its char on a key-down, repeated. A modifier
    key's own press has a zero char (a ctypes WCHAR reads as '\x00', which is truthy): nothing.
    A zero char from any other key is a real NUL (Ctrl+Space, Ctrl+@: vk '2' with Ctrl) and is
    kept, as a POSIX terminal sends it."""
    if not ke.bKeyDown:
        return ""
    c = ke.UnicodeChar
    if c == "\x00" and ke.wVirtualKeyCode in _MODIFIER_VKS:
        return ""
    return c * max(1, ke.wRepeatCount)


class _EVENT(ctypes.Union):
    _fields_ = [("KeyEvent", KEY_EVENT_RECORD), ("_pad", ctypes.c_byte * 16)]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("Event", _EVENT)]


def _k32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetStdHandle.restype = wintypes.HANDLE
    k.GetStdHandle.argtypes = [wintypes.DWORD]
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(CONSOLE_SCREEN_BUFFER_INFO)]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.GetNumberOfConsoleInputEvents.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.ReadConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(INPUT_RECORD), wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleCP.argtypes = k.SetConsoleOutputCP.argtypes = [wintypes.UINT]
    return k


class WinBackend:
    def __init__(self):
        self.k = _k32()
        self.hin = self.k.GetStdHandle(STD_INPUT_HANDLE & 0xFFFFFFFF)
        self.hout = self.k.GetStdHandle(STD_OUTPUT_HANDLE & 0xFFFFFFFF)
        m = wintypes.DWORD()
        if not (self.k.GetConsoleMode(self.hin, ctypes.byref(m)) and
                self.k.GetConsoleMode(self.hout, ctypes.byref(m))):
            raise RuntimeError("py-htop needs a console (stdin or stdout is redirected)")
        self.out = sys.stdout.buffer
        self._saved: tuple[int, int, int, int] | None = None
        self._surrogate = ""
        self._resize = False
        self.terminal = None

    def _mode(self, h) -> int:
        m = wintypes.DWORD()
        self.k.GetConsoleMode(h, ctypes.byref(m))
        return m.value

    def setup(self) -> None:
        k = self.k
        in_mode, out_mode = self._mode(self.hin), self._mode(self.hout)
        self._saved = (in_mode, out_mode, k.GetConsoleCP(), k.GetConsoleOutputCP())
        new_out = (out_mode | ENABLE_PROCESSED_OUTPUT | ENABLE_WRAP_AT_EOL_OUTPUT
                   | ENABLE_VIRTUAL_TERMINAL_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN)
        if not k.SetConsoleMode(self.hout, new_out):
            # an old console without DISABLE_NEWLINE_AUTO_RETURN: VT alone
            if not k.SetConsoleMode(self.hout, out_mode | ENABLE_PROCESSED_OUTPUT
                                    | ENABLE_VIRTUAL_TERMINAL_PROCESSING):
                self._saved = None
                raise RuntimeError("this console has no VT mode (Windows 10 1809 or newer, "
                                   "or Windows Terminal, is needed)")
        # no ENABLE_PROCESSED_INPUT: Ctrl+C comes as the byte 0x03 and read() raises
        # KeyboardInterrupt, whatever the console's Ctrl+C state (CREATE_NEW_PROCESS_GROUP or
        # SetConsoleCtrlHandler(NULL, TRUE) in a parent switch the signal off)
        new_in = ENABLE_WINDOW_INPUT | ENABLE_EXTENDED_FLAGS | ENABLE_VIRTUAL_TERMINAL_INPUT
        if not k.SetConsoleMode(self.hin, new_in):
            self.restore()
            raise RuntimeError("this console has no VT input mode")
        k.SetConsoleCP(CP_UTF8)
        k.SetConsoleOutputCP(CP_UTF8)
        self._size = self.size()

    def restore(self) -> None:
        if self._saved is None:
            return
        in_mode, out_mode, cp, ocp = self._saved
        self._saved = None
        try:
            self.out.flush()
        except (OSError, ValueError):
            pass
        k = self.k
        k.SetConsoleMode(self.hin, in_mode)
        k.SetConsoleMode(self.hout, out_mode)
        k.SetConsoleCP(cp)
        k.SetConsoleOutputCP(ocp)

    def size(self) -> tuple[int, int]:
        info = CONSOLE_SCREEN_BUFFER_INFO()
        if not self.k.GetConsoleScreenBufferInfo(self.hout, ctypes.byref(info)):
            return 80, 24
        w = info.srWindow
        return w.Right - w.Left + 1, w.Bottom - w.Top + 1

    def run_deferred(self) -> None:     # no signal handlers on Windows: nothing waits
        pass

    def take_resize(self) -> bool:
        r, self._resize = self._resize, False
        if not r:                       # a resize can come without a record: compare
            s = self.size()
            if s != self._size:
                r = True
        if r:
            self._size = self.size()
        return r

    def read_text(self, timeout: float) -> str:
        k = self.k
        ms = max(0, int(timeout * 1000 + 0.999))
        if k.WaitForSingleObject(self.hin, ms) != WAIT_OBJECT_0:
            return ""
        n = wintypes.DWORD()
        if not k.GetNumberOfConsoleInputEvents(self.hin, ctypes.byref(n)) or n.value == 0:
            return ""
        recs = (INPUT_RECORD * min(n.value, 512))()
        got = wintypes.DWORD()
        if not k.ReadConsoleInputW(self.hin, recs, len(recs), ctypes.byref(got)):
            return ""
        units: list[str] = [self._surrogate] if self._surrogate else []
        self._surrogate = ""
        for r in recs[:got.value]:
            if r.EventType == KEY_EVENT:
                t = key_text(r.Event.KeyEvent)
                if t:
                    units.append(t)
            elif r.EventType == WINDOW_BUFFER_SIZE_EVENT:
                self._resize = True
        s = "".join(units)
        if s and "\ud800" <= s[-1] <= "\udbff":      # half of a surrogate pair: wait for the rest
            s, self._surrogate = s[:-1], s[-1]
        return s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
