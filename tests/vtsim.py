"""A tiny terminal for the tests: applies the bytes our renderers write (CUP CUF CUD CHA CR LF
EL ECH ED SGR, text by grapheme cluster with the same widths, pending wrap at the last column) to a
grid, so a test can check that the terminal ends up showing exactly the Screen."""
from __future__ import annotations

import re

from py_htop.term.text import cluster_width, graphemes

_CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")


class VTSim:
    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.chars = [[" "] * cols for _ in range(rows)]
        self.sgr = [["\x1b[0m"] * cols for _ in range(rows)]
        self.y = self.x = 0
        self.wrap = False
        self.cur = "\x1b[0m"

    def resize(self, cols: int, rows: int) -> None:
        self.__init__(cols, rows)

    def feed(self, data: bytes | str) -> None:
        s = data.decode("utf-8") if isinstance(data, bytes) else data
        i = 0
        while i < len(s):
            c = s[i]
            if c == "\x1b":
                m = _CSI.match(s, i)
                assert m, f"unknown escape at {s[i:i + 12]!r}"
                self._csi(m.group(1), m.group(2), m.group(3), m.group(0))
                i = m.end()
                continue
            if c == "\r":
                self.x, self.wrap = 0, False
                i += 1
                continue
            if c == "\n":
                assert self.y < self.rows - 1, "a line feed on the last row scrolls"
                self.y += 1
                self.wrap = False
                i += 1
                continue
            j = i
            while j < len(s) and s[j] not in "\x1b\r\n":
                j += 1
            for g in graphemes(s[i:j]):
                self._put(g)
            i = j

    def _put(self, g: str) -> None:
        w = cluster_width(g)
        assert w > 0, f"a zero-width cluster written alone: {g!r}"
        if self.wrap:
            assert self.y < self.rows - 1, "a wrap on the last row scrolls"
            self.y, self.x, self.wrap = self.y + 1, 0, False
        assert self.x + w <= self.cols, "a wide character at the last column"
        row = self.chars[self.y]
        x = self.x
        if row[x] == "" and x > 0:
            row[x - 1] = " "
        if x + w < self.cols and row[x + w] == "":
            row[x + w] = " "
        row[x] = g
        self.sgr[self.y][x] = self.cur
        if w == 2:
            row[x + 1] = ""
            self.sgr[self.y][x + 1] = self.cur
        if x + w >= self.cols:
            self.x, self.wrap = self.cols - 1, True
        else:
            self.x = x + w

    def _csi(self, p: str, inter: str, f: str, raw: str) -> None:
        if p.startswith(("?", ">", "<")) or inter:
            return                          # modes, kitty keyboard, DECRQM: no cells
        nums = [int(v) if v else 0 for v in p.split(";")] if p else []
        n = nums[0] if nums and nums[0] else 1
        self.wrap = self.wrap and f == "m"
        if f == "H":
            y = (nums[0] if nums and nums[0] else 1) - 1
            x = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            self.y, self.x = min(y, self.rows - 1), min(x, self.cols - 1)
        elif f == "C":
            self.x = min(self.x + n, self.cols - 1)
        elif f == "B":
            self.y = min(self.y + n, self.rows - 1)
        elif f == "G":
            self.x = min(n - 1, self.cols - 1)
        elif f == "K":
            assert not nums or nums[0] == 0
            for x in range(self.x, self.cols):
                self.chars[self.y][x] = " "
                self.sgr[self.y][x] = self.cur
        elif f == "X":                      # ECH: erase n cells from the cursor, no move
            row, end = self.chars[self.y], min(self.x + n, self.cols)
            if row[self.x] == "" and self.x > 0:
                row[self.x - 1] = " "           # the head of a wide char cut in half
            if end < self.cols and row[end] == "":
                row[end] = " "                  # a tail left without its head
            for x in range(self.x, end):
                row[x] = " "
                self.sgr[self.y][x] = self.cur
        elif f == "J":
            assert nums == [2]
            for y in range(self.rows):
                self.chars[y] = [" "] * self.cols
                self.sgr[y] = [self.cur] * self.cols
        elif f == "m":
            self.cur = raw
        else:
            raise AssertionError(f"unexpected CSI {raw!r}")
