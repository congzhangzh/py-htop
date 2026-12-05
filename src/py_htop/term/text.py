"""Display width in terminal cells, by grapheme cluster: CJK and emoji take two cells, a
combining mark rides on the character before it.

FROZEN signatures (interfaces.md): char_width(ch), width(s), fit(s, cells, align). Owner: comp-term.

Two ways a terminal measures text, and we must measure the same way or the row shifts:
- **grapheme mode** (DEC mode 2027: ghostty; kitty, WezTerm and Windows Terminal ≥ 1.22 too): one
  cluster ("👨‍👩‍👧", "🇯🇵", "❤️", "é" as e + U+0301) is one character, two cells when it is an
  emoji or a wide CJK character.
- **legacy mode** (wcwidth, xterm era): every code point by itself; a ZWJ family is 6 cells.
`term.open()` picks the mode from the caps with `set_grapheme_mode()`; the default is grapheme
mode (the terminals we build for, and the headless screen). Either way the renderer moves the
cursor itself after a multi-code-point cluster, so a terminal that measures one differently
smears that cell only, never the rest of the row.

The segmentation is UAX #29's extended grapheme clusters without the rare parts (Prepend,
the Indic conjunct rule GB9c); Extended_Pictographic, which `unicodedata` lacks, is by range.
"""
from __future__ import annotations

import unicodedata
from functools import lru_cache

ZWJ = "‍"
VS15, VS16 = "︎", "️"

_grapheme = True


def set_grapheme_mode(on: bool) -> None:
    """True: measure by cluster (mode 2027 terminals); False: per code point (legacy)."""
    global _grapheme
    if on != _grapheme:
        _grapheme = on
        cluster_width.cache_clear()


def grapheme_mode() -> bool:
    return _grapheme


@lru_cache(maxsize=65536)
def char_width(ch: str) -> int:
    """One code point by itself: 0 (control, combining, format), 1 or 2."""
    o = ord(ch)
    if o < 0x20 or 0x7F <= o < 0xA0:
        return 0
    if o < 0x300:
        return 0 if o == 0xAD else 1
    if 0x1F1E6 <= o <= 0x1F1FF:
        return 2  # a regional indicator: emoji presentation, two cells on every terminal we target
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf") or unicodedata.combining(ch):
        return 0
    if 0x1160 <= o <= 0x11FF or 0xD7B0 <= o <= 0xD7FF:
        return 0  # Hangul medial vowels and final consonants join the syllable
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


# -- grapheme cluster break properties (the parts of UAX #29 that occur in process names) ----
_CR, _LF, _CONTROL, _EXTEND, _ZWJ, _RI, _SPACING, _L, _V, _T, _LV, _LVT, _PICT, _OTHER = range(14)

_PICT_RANGES = (
    (0x00A9, 0x00A9), (0x00AE, 0x00AE), (0x203C, 0x203C), (0x2049, 0x2049), (0x2122, 0x2122),
    (0x2139, 0x2139), (0x2194, 0x2199), (0x21A9, 0x21AA), (0x231A, 0x231B), (0x2328, 0x2328),
    (0x2388, 0x2388), (0x23CF, 0x23CF), (0x23E9, 0x23F3), (0x23F8, 0x23FA), (0x24C2, 0x24C2),
    (0x25AA, 0x25AB), (0x25B6, 0x25B6), (0x25C0, 0x25C0), (0x25FB, 0x25FE), (0x2600, 0x27BF),
    (0x2934, 0x2935), (0x2B05, 0x2B07), (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55),
    (0x3030, 0x3030), (0x303D, 0x303D), (0x3297, 0x3297), (0x3299, 0x3299),
    (0x1F000, 0x1F0FF), (0x1F10D, 0x1F10F), (0x1F12F, 0x1F12F), (0x1F16C, 0x1F171),
    (0x1F17E, 0x1F17F), (0x1F18E, 0x1F18E), (0x1F191, 0x1F19A), (0x1F1AD, 0x1F1E5),
    (0x1F201, 0x1F20F), (0x1F21A, 0x1F21A), (0x1F22F, 0x1F22F), (0x1F232, 0x1F23A),
    (0x1F23C, 0x1F23F), (0x1F249, 0x1F3FA), (0x1F400, 0x1F53D), (0x1F546, 0x1F64F),
    (0x1F680, 0x1F6FF), (0x1F774, 0x1F77F), (0x1F7D5, 0x1F7FF), (0x1F80C, 0x1F80F),
    (0x1F848, 0x1F84F), (0x1F85A, 0x1F85F), (0x1F888, 0x1F88F), (0x1F8AE, 0x1F8FF),
    (0x1F90C, 0x1F93A), (0x1F93C, 0x1F945), (0x1F947, 0x1FAFF), (0x1FC00, 0x1FFFD),
)


def _is_pict(o: int) -> bool:
    if o < 0xA9:
        return False
    for lo, hi in _PICT_RANGES:
        if o < lo:
            return False
        if o <= hi:
            return True
    return False


@lru_cache(maxsize=65536)
def _prop(ch: str) -> int:
    o = ord(ch)
    if o == 0x0D:
        return _CR
    if o == 0x0A:
        return _LF
    if o == 0x200D:
        return _ZWJ
    if 0x1F1E6 <= o <= 0x1F1FF:
        return _RI
    if 0x1F3FB <= o <= 0x1F3FF or 0xE0020 <= o <= 0xE007F or o == 0x200C:
        return _EXTEND  # skin tones, emoji tag sequences, ZWNJ
    if 0x1100 <= o <= 0x115F or 0xA960 <= o <= 0xA97C:
        return _L
    if 0x1160 <= o <= 0x11A7 or 0xD7B0 <= o <= 0xD7C6:
        return _V
    if 0x11A8 <= o <= 0x11FF or 0xD7CB <= o <= 0xD7FB:
        return _T
    if 0xAC00 <= o <= 0xD7A3:
        return _LV if (o - 0xAC00) % 28 == 0 else _LVT
    if _is_pict(o):
        return _PICT
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me"):
        return _EXTEND
    if cat == "Mc":
        return _SPACING
    if cat in ("Cc", "Zl", "Zp", "Cf"):
        return _CONTROL
    return _OTHER


def graphemes(s: str) -> list[str]:
    """s split into the units a terminal gives a cell each: extended grapheme clusters in
    grapheme mode; in legacy mode each code point with the zero-width ones after it attached
    (as a wcwidth terminal draws them: a ZWJ family is three emoji, six cells)."""
    if s.isascii() and "\r\n" not in s:
        return list(s)
    return list(_clusters(s, _grapheme))


@lru_cache(maxsize=8192)
def _clusters(s: str, grapheme: bool) -> tuple[str, ...]:
    """graphemes(), cached: the same names and command lines come back every frame."""
    return tuple(_split(s, grapheme))


def _split(s: str, grapheme: bool) -> list[str]:
    if not grapheme:
        out: list[str] = []
        for ch in s:
            if out and char_width(ch) == 0 and not is_control(ch) and not is_control(out[-1]):
                out[-1] += ch
            else:
                out.append(ch)
        return out
    out: list[str] = []
    start = 0
    prev = -1
    ri_run = 0          # regional indicators in a row: a pair is one flag
    pict_zwj = False    # GB11: ExtPict Extend* ZWJ × ExtPict
    pict_seen = False
    for i, ch in enumerate(s):
        p = _prop(ch)
        if i == 0:
            brk = False
        elif prev == _CR and p == _LF:
            brk = False
        elif prev in (_CR, _LF, _CONTROL) or p in (_CR, _LF, _CONTROL):
            brk = True
        elif prev == _L and p in (_L, _V, _LV, _LVT):
            brk = False
        elif prev in (_LV, _V) and p in (_V, _T):
            brk = False
        elif prev in (_LVT, _T) and p == _T:
            brk = False
        elif p in (_EXTEND, _ZWJ, _SPACING):
            brk = False
        elif p == _PICT and prev == _ZWJ and pict_zwj:
            brk = False
        elif p == _RI and prev == _RI and ri_run % 2 == 1:
            brk = False
        else:
            brk = True
        if brk:
            out.append(s[start:i])
            start = i
            pict_seen = False
        # the state for the rules that look further back
        if p == _RI:
            ri_run = ri_run + 1 if prev == _RI else 1
        else:
            ri_run = 0
        if p == _PICT:
            pict_seen, pict_zwj = True, False
        elif p == _ZWJ:
            pict_zwj = pict_seen and prev in (_PICT, _EXTEND)
        elif p != _EXTEND:
            pict_seen = pict_zwj = False
        prev = p
    if start < len(s):
        out.append(s[start:])
    return out


@lru_cache(maxsize=65536)
def cluster_width(g: str) -> int:
    """Cells one grapheme cluster takes, the way the terminal (in the current mode) measures it."""
    if len(g) == 1:
        return char_width(g)
    if not _grapheme:
        return sum(char_width(c) for c in g)
    w = char_width(g[0])
    if w == 0:
        return 0
    if VS16 in g and (_is_pict(ord(g[0])) or g[0] in "#*0123456789"):
        return 2  # emoji presentation asked for: ❤️ ✔️ 1️⃣
    if _prop(g[0]) == _RI:
        return 2
    return min(w, 2)


def is_control(g: str) -> bool:
    """A cluster that is not text (C0/C1 controls, line breaks): never drawn."""
    return _prop(g[0]) in (_CR, _LF, _CONTROL) and g[0] not in (ZWJ, "\u200c")


@lru_cache(maxsize=65536)
def uncertain(g: str) -> bool:
    """Terminals may disagree on this cluster's width (a sequence of code points; an emoji or
    flag letter beyond the BMP, which pre-Unicode-9 tables call narrow): the renderer moves the
    cursor itself after it. East Asian ambiguous characters (é, ─, ★) are not on the list:
    the terminals we build for draw them one cell, and a move after each would double a
    French row's bytes."""
    return len(g) > 1 or ord(g) >= 0x1F000


def width(s: str) -> int:
    """Cells s takes on screen."""
    if s.isascii():
        return len(s) if s.isprintable() else sum(1 for c in s if " " <= c < "\x7f")
    return sum(cluster_width(g) for g in _clusters(s, _grapheme))


def fit(s: str, cells: int, align: str = "<") -> str:
    """s cut or padded to exactly `cells` cells ('<' left, '>' right). A wide character that
    would straddle the edge becomes a space, so a column never shifts."""
    if s.isascii() and s.isprintable():
        s = s[:cells]
        pad = " " * (cells - len(s))
        return s + pad if align == "<" else pad + s
    out, used = [], 0
    for g in _clusters(s, _grapheme):
        w = cluster_width(g)
        if w == 0 and is_control(g):
            continue
        if used + w > cells:
            break
        out.append(g)
        used += w
    pad = " " * (cells - used)
    return "".join(out) + pad if align == "<" else pad + "".join(out)
