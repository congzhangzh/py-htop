"""Input events: keys, mouse, resize, as the app sees them on every OS.

FROZEN (interfaces.md). Owner: comp-term. The real sources (POSIX raw mode + the escape
parser with SGR mouse and the kitty keyboard protocol; Windows console input in VT mode)
are comp-term's; ScriptedInput feeds events in tests and through the IPC's send-keys.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Protocol


@dataclass(slots=True, frozen=True)
class Key:
    key: str            # a character ("q", "中") or a name: up down left right home end
                        # pgup pgdn enter esc tab backspace delete space f1..f12
    ctrl: bool = False
    alt: bool = False
    shift: bool = False


@dataclass(slots=True, frozen=True)
class Mouse:
    x: int              # cell column, 0-based
    y: int              # cell row, 0-based
    kind: str           # press release wheel_up wheel_down move
    button: int = 0     # 0 left, 1 middle, 2 right


@dataclass(slots=True, frozen=True)
class Resize:
    cols: int
    rows: int


Event = Key | Mouse | Resize


class InputSource(Protocol):
    def read(self, timeout: float) -> list[Event]: ...  # waits at most timeout seconds
    def size(self) -> tuple[int, int]: ...               # (cols, rows) now


class ScriptedInput:
    def __init__(self, events: list[Event] | None = None, size: tuple[int, int] = (120, 40)):
        self.queue: deque[Event] = deque(events or [])
        self._size = size

    def push(self, *events: Event) -> None:
        self.queue.extend(events)

    def read(self, timeout: float) -> list[Event]:
        out = list(self.queue)
        self.queue.clear()
        return out

    def size(self) -> tuple[int, int]:
        return self._size


# -- the escape parser: one for every OS (POSIX raw bytes decoded, Windows VT input) --------
_TILDE = {1: "home", 2: "insert", 3: "delete", 4: "end", 5: "pgup", 6: "pgdn", 7: "home", 8: "end",
          11: "f1", 12: "f2", 13: "f3", 14: "f4", 15: "f5", 17: "f6", 18: "f7", 19: "f8",
          20: "f9", 21: "f10", 23: "f11", 24: "f12"}
_LETTER = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end",
           "P": "f1", "Q": "f2", "R": "f3", "S": "f4", "E": "begin"}
_KITTY = {27: "esc", 13: "enter", 9: "tab", 127: "backspace", 8: "backspace", 32: "space",
          57399: "0", 57400: "1", 57401: "2", 57402: "3", 57403: "4", 57404: "5", 57405: "6",
          57406: "7", 57407: "8", 57408: "9", 57409: ".", 57410: "/", 57411: "*", 57412: "-",
          57413: "+", 57414: "enter", 57415: "=", 57417: "left", 57418: "right", 57419: "up",
          57420: "down", 57421: "pgup", 57422: "pgdn", 57423: "home", 57424: "end",
          57425: "insert", 57426: "delete"}
_MAX_SEQ = 256        # an escape sequence longer than this is garbage: dropped
PASTE_END = "\x1b[201~"


def _mods(p: str) -> tuple[bool, bool, bool]:
    """(ctrl, alt, shift) from an xterm modifier parameter ("5" = 1 + ctrl 4)."""
    try:
        m = int(p.split(":")[0]) - 1
    except ValueError:
        return False, False, False
    if m < 0:
        return False, False, False
    return bool(m & 4), bool(m & 2), bool(m & 1)


def _control(c: str, alt: bool = False) -> Key:
    o = ord(c)
    if o == 0x0D:
        return Key("enter", alt=alt)
    if o == 0x09:
        return Key("tab", alt=alt)
    if o in (0x7F, 0x08):
        return Key("backspace", alt=alt)
    if o == 0x1B:
        return Key("esc", alt=alt)
    if o == 0x00:
        return Key("space", ctrl=True, alt=alt)
    if o < 0x1B:
        return Key(chr(0x60 + o), ctrl=True, alt=alt)
    return Key(chr(0x40 + o), ctrl=True, alt=alt)   # 1c-1f: Ctrl+\ ] ^ _


class VTParser:
    """Turns what the terminal sends into events. feed() parses what is complete and keeps
    an unfinished sequence for the next feed; flush() (after the Esc timeout) takes what is
    left as typed: a lone Esc is the Esc key. Terminal replies (DECRPM, DA1, the kitty
    keyboard flags, XTVERSION) are collected in `replies`, never returned as keys; bracketed
    paste is swallowed whole."""

    def __init__(self) -> None:
        self.buf = ""
        self.paste = False
        self.replies: list[tuple[str, object]] = []

    def pending(self) -> bool:
        return bool(self.buf) and not self.paste

    def feed(self, text: str) -> list[Event]:
        self.buf += text
        out: list[Event] = []
        self._parse(out, final=False)
        return out

    def flush(self) -> list[Event]:
        out: list[Event] = []
        self._parse(out, final=True)
        return out

    def _parse(self, out: list[Event], final: bool) -> None:
        s = self.buf
        i, n = 0, len(s)
        while i < n:
            if self.paste:
                j = s.find(PASTE_END, i)
                if j < 0:   # drop the pasted text; keep what could start the end marker
                    keep = next((m for m in range(min(n - i, len(PASTE_END) - 1), 0, -1)
                                 if PASTE_END.startswith(s[n - m:])), 0)
                    i = n - keep
                    break
                i = j + len(PASTE_END)
                self.paste = False
                continue
            c = s[i]
            if c != "\x1b":
                if c < " " or c == "\x7f":
                    out.append(_control(c))
                else:
                    out.append(Key("space") if c == " " else Key(c))
                i += 1
                continue
            if i + 1 >= n:
                if final:
                    out.append(Key("esc"))
                    i += 1
                break
            d = s[i + 1]
            if d == "[":
                j = i + 2
                while j < n and "\x30" <= s[j] <= "\x3f":
                    j += 1
                k = j
                while k < n and "\x20" <= s[k] <= "\x2f":
                    k += 1
                if k >= n:
                    if final or n - i > _MAX_SEQ:
                        out.append(Key("[", alt=True))   # Alt+[ really was typed
                        i += 2
                        continue
                    break
                fin = s[k]
                if not "\x40" <= fin <= "\x7e":
                    i = k              # broken: drop the ESC [ and its parameters
                    continue
                self._csi(s[i + 2:j], s[j:k], fin, out)
                i = k + 1
            elif d == "O":
                if i + 2 >= n:
                    if final:
                        out.append(Key("O", alt=True))
                        i += 2
                        continue
                    break
                name = _LETTER.get(s[i + 2])
                if name:
                    out.append(Key(name))
                i += 3
            elif d in "P]_^X":         # DCS, OSC, APC, PM, SOS: up to ST (ESC \) or BEL
                j = i + 2
                end = -1
                while j < n:
                    if s[j] == "\x07":
                        end, stop = j, j + 1
                        break
                    if s[j] == "\x1b" and j + 1 < n and s[j + 1] == "\\":
                        end, stop = j, j + 2
                        break
                    j += 1
                if end < 0:
                    if final or n - i > _MAX_SEQ:
                        out.append(Key(d, alt=True) if d >= " " else _control(d, alt=True))
                        i += 2
                        continue
                    break
                body = s[i + 2:end]
                if d == "P" and body.startswith(">|"):
                    self.replies.append(("xtversion", body[2:]))
                i = stop
            elif d == "\x1b":
                out.append(Key("esc"))     # Esc Esc: the first is the key; the second starts over
                i += 1
            elif d < " " or d == "\x7f":
                out.append(_control(d, alt=True))
                i += 2
            else:
                out.append(Key("space", alt=True) if d == " " else Key(d, alt=True))
                i += 2
        self.buf = s[i:]

    def _csi(self, params: str, inter: str, fin: str, out: list[Event]) -> None:
        if params[:1] == "<" and fin in "Mm":
            self._mouse(params[1:], fin, out)
            return
        if params[:1] == "?":
            if fin == "y" and inter == "$":
                try:
                    mode, val = (int(v) for v in params[1:].split(";")[:2])
                    self.replies.append(("decrpm", (mode, val)))
                except ValueError:
                    pass
            elif fin == "c":
                self.replies.append(("da1", params[1:]))
            elif fin == "u":
                self.replies.append(("kitty", params[1:]))
            return
        if params[:1] in ("<", ">", "=") or inter:
            return                      # replies we did not ask for
        parts = params.split(";") if params else []
        if fin == "~":
            try:
                code = int(parts[0].split(":")[0]) if parts else 0
            except ValueError:
                return
            if code == 200:
                self.paste = True
                return
            name = _TILDE.get(code)
            if name:
                ctrl, alt, shift = _mods(parts[1]) if len(parts) > 1 else (False, False, False)
                out.append(Key(name, ctrl, alt, shift))
        elif fin in _LETTER:
            if fin == "R" and parts and parts[0] != "1":
                return                  # a cursor position report, not F3
            ctrl, alt, shift = _mods(parts[1]) if len(parts) > 1 else (False, False, False)
            out.append(Key(_LETTER[fin], ctrl, alt, shift))
        elif fin == "Z":
            out.append(Key("tab", shift=True))
        elif fin == "u":
            self._kitty(parts, out)
        # I / O (focus) and anything else: ignored

    def _kitty(self, parts: list[str], out: list[Event]) -> None:
        try:
            code = int(parts[0].split(":")[0]) if parts and parts[0] else 0
        except ValueError:
            return
        ctrl, alt, shift = _mods(parts[1]) if len(parts) > 1 else (False, False, False)
        if len(parts) > 1 and parts[1].split(":")[1:2] == ["3"]:
            return                      # a key release (only with flag 2, which we never ask)
        name = _KITTY.get(code)
        if name is None:
            if 57344 <= code <= 63743 or code < 32:
                return                  # modifier keys alone, media keys: nothing for us
            name = chr(code)
            if shift and len(name) == 1 and name.isalpha():
                name, shift = name.upper(), False   # "N" as the legacy terminal sends it
        out.append(Key(name, ctrl, alt, shift))

    def _mouse(self, p: str, fin: str, out: list[Event]) -> None:
        try:
            b, x, y = (int(v) for v in p.split(";")[:3])
        except ValueError:
            return
        x, y = x - 1, y - 1
        if b & 64:
            if b & 3 in (0, 1):
                out.append(Mouse(x, y, "wheel_up" if b & 3 == 0 else "wheel_down"))
            return                      # horizontal wheel: ignored
        if b & 32:
            out.append(Mouse(x, y, "move", b & 3))
            return
        out.append(Mouse(x, y, "press" if fin == "M" else "release", b & 3))
