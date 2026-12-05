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
