"""A grid of cells the UI draws into, one frame at a time. The renderer turns the difference
between two frames into bytes; the IPC reads it back as text.

FROZEN (interfaces.md). Owner: comp-term.
"""
from __future__ import annotations

from dataclasses import dataclass

from py_htop.term.text import _clusters, cluster_width, grapheme_mode, is_control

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

_STYLES: dict[Style, Style] = {PLAIN: PLAIN}


def intern(style: Style) -> Style:
    """The one shared Style equal to this one: cells hold shared styles, so the renderer
    compares them by identity (a Style made fresh per row costs a Python __eq__ per cell)."""
    s = _STYLES.get(style)
    if s is None:
        s = style
        if len(_STYLES) < 4096:
            _STYLES[style] = style
    return s


class Screen:
    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.chars: list[list[str]] = [[" "] * cols for _ in range(rows)]
        self.styles: list[list[Style]] = [[PLAIN] * cols for _ in range(rows)]

    def clear(self, style: Style = PLAIN) -> None:
        style = intern(style)
        for y in range(self.rows):
            self.chars[y] = [" "] * self.cols
            self.styles[y] = [style] * self.cols

    def put(self, x: int, y: int, text: str, style: Style = PLAIN) -> int:
        """Write text at (x, y), clipped at the right edge; returns the x after it. One cell
        holds one grapheme cluster; a wide one takes its cell and the next (WIDE_TAIL); one
        that does not fit is a space. A combining mark at the start rides on the cell before;
        control characters are dropped. Half of a wide character overwritten becomes a space."""
        if not 0 <= y < self.rows or x >= self.cols:
            return x
        row, srow = self.chars[y], self.styles[y]
        cols = self.cols
        style = intern(style)
        if text.isascii() and text.isprintable() and x >= 0:   # the hot path: column text
            n = min(len(text), cols - x)
            if n <= 0:
                return x
            self._unsplit(row, srow, x, x + n)
            row[x:x + n] = text[:n]
            srow[x:x + n] = [style] * n
            return x + len(text) if x + len(text) <= cols else cols
        x0 = max(x, 0)
        for g in (list(text) if text.isascii() else _clusters(text, grapheme_mode())):
            w = cluster_width(g)
            if w == 0:
                if is_control(g):
                    continue
                px = x - 1                               # a lone combining mark
                if 0 <= px < cols:
                    if row[px] == WIDE_TAIL and px > 0:
                        px -= 1
                    row[px] += g
                continue
            if x + w > cols:
                if 0 <= x < cols:
                    self._unsplit(row, srow, x, cols)
                    row[x], srow[x] = " ", style
                return cols
            if x >= 0:
                if x == x0 or w == 2:
                    self._unsplit(row, srow, x, x + w)
                row[x], srow[x] = g, style
                if w == 2:
                    row[x + 1], srow[x + 1] = WIDE_TAIL, style
            elif x + w > 0:                              # a wide one cut by the left edge
                row[0], srow[0] = " ", style
            x += w
        if x0 < x < cols and row[x] == WIDE_TAIL:
            row[x] = " "
        return x

    def _unsplit(self, row: list[str], srow: list[Style], a: int, b: int) -> None:
        """Before cells a..b-1 are overwritten: a wide character half inside becomes a space."""
        if row[a] == WIDE_TAIL and a > 0:
            row[a - 1] = " "
        if b < self.cols and row[b] == WIDE_TAIL:
            row[b] = " "

    def text(self) -> list[str]:
        """The screen as text, one string per row, trailing spaces kept (for IPC and tests)."""
        return ["".join(r) for r in self.chars]
