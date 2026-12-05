"""A grid of cells the UI draws into, one frame at a time. The renderer turns the difference
between two frames into bytes; the IPC reads it back as text.

FROZEN (interfaces.md). Owner: comp-term.
"""
from __future__ import annotations

from dataclasses import dataclass

from py_htop.term.text import char_width

Color = int | None  # 0xRRGGBB, or None for the terminal's default


@dataclass(slots=True, frozen=True)
class Style:
    fg: Color = None
    bg: Color = None
    bold: bool = False
    reverse: bool = False
    underline: bool = False


PLAIN = Style()
WIDE_TAIL = ""  # the cell right of a wide character holds this


class Screen:
    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.chars: list[list[str]] = [[" "] * cols for _ in range(rows)]
        self.styles: list[list[Style]] = [[PLAIN] * cols for _ in range(rows)]

    def clear(self, style: Style = PLAIN) -> None:
        for y in range(self.rows):
            self.chars[y] = [" "] * self.cols
            self.styles[y] = [style] * self.cols

    def put(self, x: int, y: int, text: str, style: Style = PLAIN) -> int:
        """Write text at (x, y), clipped at the right edge; returns the x after it. A wide
        character takes its cell and the next (WIDE_TAIL); one that does not fit is a space."""
        if not 0 <= y < self.rows:
            return x
        row, srow = self.chars[y], self.styles[y]
        for ch in text:
            w = char_width(ch)
            if w == 0:
                continue  # comp-term: attach combining marks to the cell before
            if x + w > self.cols:
                if x < self.cols:
                    row[x], srow[x] = " ", style
                return self.cols
            if x >= 0:
                row[x], srow[x] = ch, style
                if w == 2:
                    row[x + 1], srow[x + 1] = WIDE_TAIL, style
            x += w
        return x

    def text(self) -> list[str]:
        """The screen as text, one string per row, trailing spaces kept (for IPC and tests)."""
        return ["".join(r) for r in self.chars]
