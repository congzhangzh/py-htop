"""What the terminal can do. Built for Ghostty-like terminals (ghostty, ghostty-for-windows,
Windows Terminal, kitty, WezTerm, pys); an older one gets a plainer screen, never a broken one.

FROZEN fields (interfaces.md). Owner: comp-term. detect() here guesses from the environment
only; comp-term adds the real queries (DECRQM for 2026 and 2027, the kitty keyboard query
CSI ? u, DA1) with a short timeout, and keeps this function as the no-query fallback.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Caps:
    truecolor: bool = False      # 24-bit SGR 38;2 / 48;2
    sync_output: bool = False    # DEC mode 2026: no tearing
    sgr_mouse: bool = True       # mode 1006
    kitty_keyboard: bool = False # CSI > 1 u: real Ctrl/Alt/Shift keys
    grapheme_width: bool = False # DEC mode 2027: the terminal measures grapheme clusters
    osc8_links: bool = False
    name: str = "unknown"        # for the debug overlay


MODERN = Caps(True, True, True, True, True, True, "modern")
PLAIN = Caps(name="plain")


def detect(env: dict[str, str] | None = None) -> Caps:
    """A guess from the environment alone (no query): the modern set for the terminals we
    target, the plain set otherwise."""
    env = os.environ if env is None else env
    prog = env.get("TERM_PROGRAM", "").lower()
    term = env.get("TERM", "").lower()
    if env.get("PY_HTOP_CAPS") == "plain":
        return PLAIN
    if env.get("PY_HTOP_CAPS") == "modern":
        return MODERN
    for marker, name in (("ghostty", "ghostty"), ("wezterm", "wezterm"), ("kitty", "kitty")):
        if marker in prog or marker in term:
            return Caps(True, True, True, True, name != "wezterm", True, name)
    if env.get("WT_SESSION"):
        return Caps(True, True, True, False, False, True, "windows-terminal")
    if env.get("PYS_WINDOW"):
        return Caps(True, False, True, False, False, False, "pys")
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return Caps(truecolor=True, name="truecolor")
    return PLAIN
