"""The terminal: what it can do (caps), a grid of cells (screen), the bytes that bring the
real terminal to that grid (render), and the keys and mouse it sends (input).

FROZEN (interfaces.md). Owner: comp-term. `open()` (tty.py) is the real terminal: raw mode,
the input source, the diff renderer and the queried caps, with a close() that restores it.
`python -m py_htop.term` checks a real terminal by hand (`--selftest` without hands).
"""
from __future__ import annotations


def open(env=None, *, query: bool = True):  # noqa: A001 - term.open() as the brief names it
    """The real terminal in raw mode: a Terminal with .input .renderer .caps .close()."""
    from py_htop.term.tty import open as _open
    return _open(env, query=query)
