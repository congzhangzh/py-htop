"""The renderer: brings the real terminal from the last frame to this one.

FROZEN (interfaces.md): the Renderer protocol (start, present -> bytes written, stop). Owner: comp-term.

- `DiffRenderer` (the real one): keeps the frame it last drew and writes only the cells that
  changed, with the shortest cursor move between them (CUP, CUF, CHA, CR, CRLF; a gap of a
  few unchanged cells is rewritten instead of jumped), an erase-to-end-of-line for a blank
  tail, one SGR per style change, the whole frame inside synchronized output (DEC 2026) when
  the terminal has it. A frame with nothing changed writes nothing. After a cluster whose
  width terminals may disagree on (a sequence, an emoji, an East Asian ambiguous character)
  or at the last column, the next move is absolute: a terminal that measures that cluster differently
  smears one cell, never the rest of the row.
- `FullRenderer`: repaints every cell; a reference for the tests.

start() and stop() are idempotent; `term.open()`'s close() calls stop() again as a net.
"""
from __future__ import annotations

from typing import BinaryIO, Protocol

from py_htop.term.caps import Caps
from py_htop.term.screen import PLAIN, WIDE_TAIL, Screen, Style
from py_htop.term.text import uncertain


class Renderer(Protocol):
    def start(self) -> None: ...                 # alt screen, hide cursor, mouse on, VT mode on Windows
    def present(self, screen: Screen) -> int: ... # draws the frame; returns the bytes written
    def stop(self) -> None: ...                  # everything start() did, undone


_CUBE = (0, 95, 135, 175, 215, 255)


def _c256(r: int, g: int, b: int) -> int:
    """The nearest of the 256 colours' 6x6x6 cube and 24-step grey ramp."""
    def near(v: int) -> int:
        return 0 if v < 48 else 1 if v < 115 else (v - 35) // 40
    ci = (near(r), near(g), near(b))
    cr, cg, cb = (_CUBE[i] for i in ci)
    avg = (r + g + b) // 3
    gi = 23 if avg > 238 else max(0, (avg - 3) // 10)
    gv = 8 + 10 * gi
    if (gv - r) ** 2 + (gv - g) ** 2 + (gv - b) ** 2 < (cr - r) ** 2 + (cg - g) ** 2 + (cb - b) ** 2:
        return 232 + gi
    return 16 + 36 * ci[0] + 6 * ci[1] + ci[2]


_sgr_cache: dict[tuple[Style, bool], str] = {}


def sgr(style: Style, caps: Caps) -> str:
    """The SGR that sets exactly this style (it starts from a reset)."""
    key = (style, caps.truecolor)
    s = _sgr_cache.get(key)
    if s is not None:
        return s
    parts = ["0"]
    if style.bold:
        parts.append("1")
    if style.underline:
        parts.append("4")
    if style.reverse:
        parts.append("7")
    for base, c in ((38, style.fg), (48, style.bg)):
        if c is None:
            continue
        r, g, b = c >> 16 & 255, c >> 8 & 255, c & 255
        if caps.truecolor:
            parts.append(f"{base};2;{r};{g};{b}")
        else:
            parts.append(f"{base};5;{_c256(r, g, b)}")
    s = "\x1b[" + ";".join(parts) + "m"
    if len(_sgr_cache) < 4096:
        _sgr_cache[key] = s
    return s


def _modes_on(caps: Caps, enable_2027: bool) -> str:
    s = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h\x1b[?2004h"
    if caps.kitty_keyboard:
        s += "\x1b[>1u"        # push: disambiguate escape codes (real Ctrl/Alt keys)
    if enable_2027:
        s += "\x1b[?2027h"
    return s


def _modes_off(caps: Caps, enable_2027: bool) -> str:
    s = "\x1b[0m"
    if enable_2027:
        s += "\x1b[?2027l"
    if caps.kitty_keyboard:
        s += "\x1b[<u"         # pop what we pushed
    return s + "\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l"


GAP = 4  # unchanged cells between two changes rewritten rather than jumped (a CUF is 4-5 bytes)


class DiffRenderer:
    def __init__(self, out: BinaryIO, caps: Caps, *, enable_2027: bool = False):
        self.out, self.caps, self.enable_2027 = out, caps, enable_2027
        self.started = False
        self._chars: list[list[str]] | None = None   # the frame on the terminal now
        self._styles: list[list[Style]] = []
        self._size = (0, 0)
        self._cy: int | None = None                   # the cursor, None when not known
        self._cx: int | None = None

    def start(self) -> None:
        if self.started:
            return
        self.started = True
        self.invalidate()
        self._write(_modes_on(self.caps, self.enable_2027))

    def stop(self) -> None:
        if not self.started:
            return
        self.started = False
        self._write(_modes_off(self.caps, self.enable_2027))

    def invalidate(self) -> None:
        """Forget what is on the terminal: the next present() repaints it all (after a
        suspend, or anything else that drew on the screen)."""
        self._chars = None

    def _write(self, s: str) -> int:
        data = s.encode("utf-8", "replace")
        self.out.write(data)
        self.out.flush()
        return len(data)

    # -- cursor moves ---------------------------------------------------------------------
    def _move(self, y: int, x: int) -> str:
        cy, cx = self._cy, self._cx
        if cy == y and cx == x:
            return ""
        best = f"\x1b[{y + 1};{x + 1}H" if x else (f"\x1b[{y + 1}H" if y else "\x1b[H")
        if cx is not None and cy is not None:
            if cy == y:
                if x > cx:
                    m = "\x1b[C" if x == cx + 1 else f"\x1b[{x - cx}C"
                else:
                    m = "\r" if x == 0 else f"\x1b[{x + 1}G"
                if len(m) < len(best):
                    best = m
            elif y == cy + 1 and x == 0:
                best = "\r\n"
        return best

    # -- one frame ------------------------------------------------------------------------
    def present(self, screen: Screen) -> int:
        cols, rows = screen.cols, screen.rows
        caps = self.caps
        buf: list[str] = []
        if self._chars is None or self._size != (cols, rows):
            buf.append("\x1b[0m\x1b[H\x1b[2J")
            self._chars = [[" "] * cols for _ in range(rows)]
            self._styles = [[PLAIN] * cols for _ in range(rows)]
            self._size = (cols, rows)
            self._cy, self._cx = 0, 0
        cur = PLAIN      # every frame ends with the style reset
        pchars, pstyles = self._chars, self._styles
        for y in range(rows):
            nc, ns = screen.chars[y], screen.styles[y]
            pc, ps = pchars[y], pstyles[y]
            if nc == pc and ns == ps:
                continue
            # styles by identity: Screen interns them (an equal one not interned only costs bytes)
            diff = [x for x, (a, b, c, d) in enumerate(zip(nc, pc, ns, ps)) if a != b or c is not d]
            # the blank tail: erased with EL instead of written cell by cell
            tail = cols
            while tail > 0 and nc[tail - 1] == " " and ns[tail - 1] is PLAIN:
                tail -= 1
            if cols - tail < 4:
                tail = cols
            i, nd = 0, len(diff)
            while i < nd:
                a = diff[i]
                b = a
                while i + 1 < nd and diff[i + 1] - b <= GAP + 1:
                    i += 1
                    b = diff[i]
                i += 1
                if nc[a] == WIDE_TAIL and a > 0:
                    a -= 1
                if b >= tail:              # this run reaches the blank tail: erase it
                    b = tail - 1
                    erase = True
                else:
                    erase = False
                if a <= b:
                    buf.append(self._move(y, a))
                    self._cy, self._cx = y, a
                    x = a
                    while x <= b:
                        ch = nc[x]
                        if ch == WIDE_TAIL:   # its head is outside the run: cannot be
                            x += 1
                            continue
                        if self._cx is None:  # after a cluster: an absolute move
                            buf.append(f"\x1b[{y + 1};{x + 1}H")
                            self._cy, self._cx = y, x
                        st = ns[x]
                        if st is not cur:
                            code = sgr(st, caps)
                            if code != sgr(cur, caps):   # two colours may share a 256 code
                                buf.append(code)
                            cur = st
                        buf.append(ch)
                        w = 2 if x + 1 < cols and nc[x + 1] == WIDE_TAIL else 1
                        x += w
                        if x >= cols or (not ch.isascii() and uncertain(ch)):
                            self._cy = self._cx = None  # pending wrap, or a cluster measured its own way
                        else:
                            self._cx = x
                if erase:
                    buf.append(self._move(y, tail))
                    self._cy, self._cx = y, tail
                    if sgr(cur, caps) != "\x1b[0m":
                        buf.append("\x1b[0m")
                        cur = PLAIN
                    buf.append("\x1b[K")
                    break                  # the rest of the row is the tail
            pchars[y] = nc[:]
            pstyles[y] = ns[:]
        if not buf:
            return 0
        if sgr(cur, caps) != "\x1b[0m":
            buf.append("\x1b[0m")
        if caps.sync_output:
            buf.insert(0, "\x1b[?2026h")
            buf.append("\x1b[?2026l")
        return self._write("".join(buf))


class FullRenderer:
    """Repaints every cell, every frame: correct and slow; a reference for the tests."""

    def __init__(self, out: BinaryIO, caps: Caps):
        self.out, self.caps = out, caps
        self.started = False

    def start(self) -> None:
        if not self.started:
            self.started = True
            self.out.write(_modes_on(self.caps, False).encode())
            self.out.flush()

    def present(self, screen: Screen) -> int:
        buf = ["\x1b[?2026h" if self.caps.sync_output else "", "\x1b[H"]
        last = None
        for y in range(screen.rows):
            buf.append(f"\x1b[{y + 1};1H")
            for ch, st in zip(screen.chars[y], screen.styles[y]):
                if ch == WIDE_TAIL:
                    continue
                if st != last:
                    buf.append(sgr(st, self.caps))
                    last = st
                buf.append(ch)
        buf.append(sgr(PLAIN, self.caps))
        if self.caps.sync_output:
            buf.append("\x1b[?2026l")
        data = "".join(buf).encode("utf-8")
        self.out.write(data)
        self.out.flush()
        return len(data)

    def stop(self) -> None:
        if self.started:
            self.started = False
            self.out.write(_modes_off(self.caps, False).encode())
            self.out.flush()
