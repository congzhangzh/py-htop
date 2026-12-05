"""The app: state, one step at a time, wired from the areas' interfaces.

FROZEN shape (interfaces.md): App(collector, ops, input, renderer, caps), step(), state_dict().
Owner: comp-ui. step() needs no terminal: tests and the IPC drive it with ScriptedInput and
read App.screen, so every area can be checked headless, on any machine over ssh.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

from py_htop.collect import Collector, rates
from py_htop.debug import Timings
from py_htop.model import Snapshot
from py_htop.ops import Ops, Result
from py_htop.term.caps import Caps
from py_htop.term.input import InputSource, Key, Mouse, Resize
from py_htop.term.render import Renderer
from py_htop.term.screen import Screen


@dataclass(slots=True)
class State:
    sort: str = "cpu"            # a column key: cpu mem pid user time command
    reverse: bool = True
    tree: bool = False
    filter: str = ""
    search: str = ""
    user: str | None = None      # `u`: only this user's processes
    selected: int = 0            # the row index in the visible list
    top: int = 0                 # the first visible row
    tagged: set[int] = field(default_factory=set)
    overlay: bool = False        # the debug overlay
    message: str = ""            # the last operation's result, shown in the footer
    quit: bool = False


class App:
    def __init__(self, collector: Collector, ops: Ops, input: InputSource,
                 renderer: Renderer | None, caps: Caps, interval: float = 1.0):
        self.collector, self.ops, self.input, self.renderer = collector, ops, input, renderer
        self.caps, self.interval = caps, interval
        cols, rows = input.size()
        self.screen = Screen(cols, rows)
        self.state = State()
        self.timings = Timings(collector=collector.name, caps=caps.name)
        self.snap: Snapshot | None = None
        self.visible: list = []      # the processes in the order drawn (view.py fills it)
        self._next_collect = 0.0

    # -- one step: collect when due, handle events, draw, present --------------------------
    def step(self, timeout: float = 0.0) -> None:
        now = time.monotonic()
        if now >= self._next_collect:
            snap = self.collector.collect()
            rates(self.snap, snap)
            self.snap = snap
            self.timings.collect_ms = snap.collect_ms
            self._next_collect = now + self.interval
        for ev in self.input.read(timeout):
            self.handle(ev)
        from py_htop.ui import view
        t0 = time.perf_counter()
        view.draw(self)
        self.timings.draw_ms = (time.perf_counter() - t0) * 1000
        if self.renderer is not None:
            t0 = time.perf_counter()
            self.timings.bytes_out = self.renderer.present(self.screen)
            self.timings.present_ms = (time.perf_counter() - t0) * 1000
        self.timings.frames += 1

    def handle(self, ev: Key | Mouse | Resize) -> None:
        from py_htop.ui import keys
        if isinstance(ev, Resize):
            self.screen = Screen(ev.cols, ev.rows)
        else:
            keys.handle(self, ev)

    def report(self, results: list[Result]) -> None:
        from py_htop.i18n import t
        bad = [r for r in results if not r.ok]
        self.state.message = "" if not bad else t(bad[0].reason or "ops.failed", detail=bad[0].detail)

    def state_dict(self) -> dict:
        d = asdict(self.state)
        d["tagged"] = sorted(self.state.tagged)
        d["selected_pid"] = self.visible[self.state.selected].pid if self.visible else None
        return d

    def run(self) -> None:
        """The real loop (comp-ui refines: wake on input or the next collection, never spin)."""
        if self.renderer:
            self.renderer.start()
        try:
            while not self.state.quit:
                self.step(timeout=min(self.interval, 0.05))
        finally:
            if self.renderer:
                self.renderer.stop()
