"""Display width in terminal cells: CJK and most emoji take two cells, combining marks none.

FROZEN signatures (interfaces.md). Owner: comp-term. This first version is per code point
(East Asian Width); comp-term makes it grapheme-cluster aware (ZWJ emoji, flags, VS16) to
match terminals with mode 2027, keeping these signatures.
"""
from __future__ import annotations

import unicodedata
from functools import lru_cache


@lru_cache(maxsize=65536)
def char_width(ch: str) -> int:
    o = ord(ch)
    if o < 0x20 or 0x7F <= o < 0xA0:
        return 0
    if o < 0x300:
        return 1
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def width(s: str) -> int:
    """Cells s takes on screen."""
    if s.isascii():
        return len(s)
    return sum(char_width(c) for c in s)


def fit(s: str, cells: int, align: str = "<") -> str:
    """s cut or padded to exactly `cells` cells ('<' left, '>' right). A wide character that
    would straddle the edge becomes a space, so a column never shifts."""
    out, used = [], 0
    for c in s:
        w = char_width(c)
        if used + w > cells:
            break
        out.append(c)
        used += w
    pad = " " * (cells - used)
    return "".join(out) + pad if align == "<" else pad + "".join(out)
