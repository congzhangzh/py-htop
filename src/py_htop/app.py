"""The app: state, one step at a time, wired from the areas' interfaces.

FROZEN shape (interfaces.md): App(collector, ops, input, renderer, caps), step(), state_dict().
Owner: comp-ui. step() needs no terminal: tests and the IPC drive it with ScriptedInput and
read App.screen, so every area can be checked headless, on any machine over ssh.

The loop (run): each step waits in input.read() until a key, the mouse, a resize or the next
collection is due, whichever comes first, so it never spins; a frame is drawn only when
something changed (an event or a new snapshot).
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
    sort: str = "cpu"            # a column key (ui/columns.py): pid user pri ni virt res s cpu mem time command
    reverse: bool = True
    tree: bool = False
    threads: bool = False        # H: user threads under their process (the Processes tab only)
    filter: str = ""
    search: str = ""
    user: str | None = None      # `u`: only this user's processes
    selected: int = 0            # the row index in the visible list
    top: int = 0                 # the first visible row
    tagged: set[int] = field(default_factory=set)
    overlay: bool = False        # the debug overlay
    message: str = ""            # the last operation's result, shown in the footer
    quit: bool = False
    mode: str = "list"           # list search filter sort signal user affinity help
    menu: int = 0                # the highlighted entry of the open menu
    folded: set[int] = field(default_factory=set)  # tree: pids whose children are hidden
    follow: int | None = None    # F: this pid stays selected as the list moves, until a move
    hscroll: int = 0             # cells the list and its header are scrolled left (htop's scrollH)
    paused: bool = False         # Z: the list and the meters stay as they are (no collection)
    columns: tuple = ()          # the column keys shown, in table order; () = all (settings file)
    tab: str = "processes"       # processes | io | conns (labelled Network) | network (labelled Adapters);
                                 # Tab cycles, Y saves it. "network" is the per-interface tab since before
                                 # the connections view existed, so a saved `tab = "network"` still opens it
    io_sort: str = "rrate"       # the I/O tab's own sort (column key) and direction
    io_reverse: bool = True
    conn_sort: str = "local"     # the Network (connections) tab's own sort (column key) and direction
    conn_reverse: bool = False
    conn_columns: tuple = ()     # its column keys shown; () = proto local remote state pid process
    net_selected: int = 0        # the Network tab's own selection (a row of the nics) and top row
    net_top: int = 0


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
        self.layout: dict = {}       # where view.py drew things, for the mouse (view.py fills it)
        self.menu_items: list = []   # the open menu's entries (keys.py fills it)
        self.menu_targets: list[int] = []  # the pids a menu acts on, fixed when it opened
        self.affinity: list[bool] = []
        self.pid_cells = 7           # the PID column's width (view.py sizes it per frame)
        self.shots_dir = ""          # where screenshots and snapshots go ("" = the current directory)
        self._next_collect = 0.0
        self._dirty = False          # handle() was called (keys from the input or the IPC)
        self._cpu_mark = (time.monotonic(), time.process_time())

    # -- one step: collect when due, handle events, draw, present --------------------------
    def step(self, timeout: float = 0.0) -> bool:
        """One frame: wait at most `timeout` for input, collect if due, draw and present if
        anything changed (always on the first frame). Returns whether a frame was drawn."""
        changed = self.timings.frames == 0
        if self.snap is None or (time.monotonic() >= self._next_collect and not self.state.paused):
            self._collect()
            changed = True
        elif not self.state.paused:
            timeout = min(timeout, max(self._next_collect - time.monotonic(), 0.0))
        for ev in self.input.read(timeout):
            self.handle(ev)
        changed = changed or self._dirty
        if not changed and time.monotonic() >= self._next_collect and not self.state.paused:
            self._collect()
            changed = True
        if changed:
            self._dirty = False
            self.draw()
        return changed

    def _collect(self) -> None:
        # the collectors read thread data only while it is shown (a collector without the flag, a
        # test's double, just gets the attribute)
        self.collector.want_threads = self.state.threads and self.state.tab == "processes"
        self.collector.want_conns = self.state.tab == "conns"
        snap = self.collector.collect()
        rates(self.snap, snap)
        self.snap = snap
        self.timings.collect_ms = snap.collect_ms
        self._next_collect = time.monotonic() + self.interval
        self._own_cpu()

    def _own_cpu(self) -> None:
        wall, cpu = time.monotonic(), time.process_time()
        w0, c0 = self._cpu_mark
        if wall - w0 >= 1.0:
            self.timings.own_cpu_pct = (cpu - c0) / (wall - w0) * 100.0
            self._cpu_mark = (wall, cpu)

    def draw(self) -> None:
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
        self._dirty = True
        if isinstance(ev, Resize):
            self.screen = Screen(ev.cols, ev.rows)
        else:
            keys.handle(self, ev)

    def report(self, results: list[Result]) -> None:
        """Show why an operation did not happen, never silently: the first refusal's reason,
        and how many of the targets were refused when there were several."""
        from py_htop.i18n import t
        bad = [r for r in results if not r.ok]
        if not bad:
            self.state.message = ""
            return
        msg = t(bad[0].reason or "ops.failed", detail=bad[0].detail)
        if len(results) > 1:
            msg += " " + t("ops.n_refused", n=len(bad), total=len(results))
        self.state.message = msg

    def load_settings(self, data: dict | None = None) -> None:
        """Apply the settings file (ui/settings.py); a bad entry is named in the footer."""
        from py_htop.ui import settings
        broken = False
        if data is None:
            data, broken = settings.load_checked()
        bad = ["settings.toml"] if broken else settings.apply(self, data)
        if bad:
            from py_htop.i18n import t
            self.state.message = t("msg.settings_bad", keys=", ".join(bad))

    def state_dict(self) -> dict:
        d = asdict(self.state)
        d["tagged"] = sorted(self.state.tagged)
        d["folded"] = sorted(self.state.folded)
        d["selected_pid"] = (self.visible[self.state.selected].pid
                             if 0 <= self.state.selected < len(self.visible) else None)
        nics = self.snap.system.nics if self.snap else []
        d["selected_nic"] = (nics[self.state.net_selected].name
                             if self.state.tab == "network" and 0 <= self.state.net_selected < len(nics)
                             else None)
        return d

    def run(self, server=None) -> None:
        """The real loop: wake on input or the next collection, never spin. The renderer's
        start()/stop() bracket it, so the terminal is restored on every exit path.

        server: the debug IPC channel (ipc.serve(self)), polled every turn; while it serves,
        a turn waits at most 0.1 s so a client's request is answered within that."""
        if self.renderer:
            self.renderer.start()
        try:
            while not self.state.quit:
                wait = 1.0 if self.state.paused else max(self._next_collect - time.monotonic(), 0.0)
                if server is not None:
                    server.poll()
                    if self.state.quit:            # q came through the channel
                        break
                    wait = min(wait, 0.1)
                self.step(timeout=wait)
            if server is not None:
                server.poll()                      # the answer to the last request
        finally:
            if self.renderer:
                self.renderer.stop()
