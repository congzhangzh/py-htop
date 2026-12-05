"""The renderer: brings the real terminal from the last frame to this one.

FROZEN (interfaces.md). Owner: comp-term. FullRenderer here repaints every cell (correct,
slow); comp-term writes the diff renderer (only changed cells, synchronized output 2026
when caps allow, 24-bit colour) behind the same Renderer protocol.
"""
from __future__ import annotations

from typing import BinaryIO, Protocol

from py_htop.term.caps import Caps
from py_htop.term.screen import PLAIN, WIDE_TAIL, Screen, Style


class Renderer(Protocol):
    def start(self) -> None: ...                 # alt screen, hide cursor, mouse on, VT mode on Windows
    def present(self, screen: Screen) -> int: ... # draws the frame; returns the bytes written
    def stop(self) -> None: ...                  # everything start() did, undone


def sgr(style: Style, caps: Caps) -> str:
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
        else:  # the 6x6x6 cube of the 256 colours
            parts.append(f"{base};5;{16 + 36 * (r * 6 // 256) + 6 * (g * 6 // 256) + b * 6 // 256}")
    return "\x1b[" + ";".join(parts) + "m"


class FullRenderer:
    def __init__(self, out: BinaryIO, caps: Caps):
        self.out, self.caps = out, caps

    def start(self) -> None:
        self.out.write(b"\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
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
        self.out.write(b"\x1b[0m\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
        self.out.flush()
