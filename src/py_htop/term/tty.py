"""The real terminal: raw mode, the input source, the renderer and the caps, and a close()
that gives the terminal back as it was, also after a crash, Ctrl+C, SIGTERM or SIGHUP.

    with term.open() as t:          # or: inp, ren, caps = t = term.open(); ...; t.close()
        App(collector, ops, t.input, t.renderer, t.caps).run()

open() puts the terminal in raw mode (POSIX: termios, keeping ISIG so Ctrl+C is SIGINT, with
Python's handler even when the start ignored it; Windows: console modes with VT on both sides
and Ctrl+C as a key, UTF-8 code pages), asks the terminal what it
can do (DECRQM 2026 and 2027, the kitty keyboard flags, XTVERSION, with DA1 as the fence: every
terminal answers DA1, so its answer ends the wait early), and picks the width mode. It does not
call renderer.start(): the App owns start() and stop(); close() calls stop() again as a net.

Ctrl+C is KeyboardInterrupt on every OS: SIGINT on POSIX (installed if the start ignored it),
and read() raises it when Ctrl+C arrives as a key (Windows always; the kitty keyboard protocol).
"""
from __future__ import annotations

import atexit
import codecs
import os
import signal
import sys
import time
from dataclasses import replace

from py_htop.term import text
from py_htop.term.caps import Caps, detect
from py_htop.term.input import Event, Key, Resize, VTParser
from py_htop.term.render import DiffRenderer

ESC_TIMEOUT = 0.03     # a lone Esc: no more bytes within this, it was the Esc key
QUERY_TIMEOUT = 1.0    # the caps query: a local terminal answers in ~1 ms, over ssh one RTT (the
                       # mesh: 210-285 ms); DA1 ends the wait, so only a mute terminal waits it all
QUERY = "\x1b[?2026$p\x1b[?2027$p\x1b[?u\x1b[>q\x1b[c"


def caps_from_replies(base: Caps, replies: list[tuple[str, object]]) -> tuple[Caps, bool]:
    """The caps from the terminal's answers, over the environment's guess. Returns the caps
    and whether mode 2027 must be switched on (it is supported but off)."""
    kinds = {k for k, _ in replies}
    if "da1" not in kinds:
        return base, False             # no answer at all: the guess stands
    modes: dict[int, int] = {}
    for k, v in replies:
        if k == "decrpm":
            m, val = v                 # type: ignore[misc]
            modes[m] = val
    c = base
    if 2026 in modes:
        c = replace(c, sync_output=modes[2026] in (1, 2, 3))
    enable_2027 = False
    if 2027 in modes:
        c = replace(c, grapheme_width=modes[2027] in (1, 2, 3))
        enable_2027 = modes[2027] == 2
    c = replace(c, kitty_keyboard="kitty" in kinds)
    for k, v in replies:
        if k == "xtversion" and str(v).strip():
            name = str(v).split()[0].split("(")[0].lower()
            c = replace(c, name=name)
            if name in ("ghostty", "kitty", "wezterm", "iterm2", "foot", "contour", "alacritty"):
                c = replace(c, truecolor=True)
    return c, enable_2027


class Terminal:
    """What open() returns: .input, .renderer, .caps, .close(); unpacks as the three."""

    def __init__(self, backend, input, renderer: DiffRenderer, caps: Caps, replies):
        self._backend = backend
        self.input, self.renderer, self.caps = input, renderer, caps
        self.replies = replies         # the terminal's raw answers, for the check tool
        self.closed = False

    def __iter__(self):
        return iter((self.input, self.renderer, self.caps))

    def __enter__(self) -> "Terminal":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.renderer.stop()
        finally:
            self._backend.restore()


def open(env: dict[str, str] | None = None, *, query: bool = True) -> Terminal:  # noqa: A001
    env = os.environ if env is None else env
    base = detect(env)
    if os.name == "nt":
        from py_htop.term._win import WinBackend
        backend = WinBackend()
    else:
        backend = PosixBackend()
    backend.setup()
    replies: list[tuple[str, object]] = []
    leftover: list[Event] = []
    rest = ""
    try:
        caps, enable_2027 = base, False
        if query and env.get("PY_HTOP_CAPS") not in ("plain", "modern") and env.get("PY_HTOP_NO_QUERY") != "1":
            replies, leftover, rest = _query(backend)
            caps, enable_2027 = caps_from_replies(base, replies)
        text.set_grapheme_mode(caps.grapheme_width or caps.name in ("kitty", "wezterm", "windows-terminal"))
        renderer = DiffRenderer(backend.out, caps, enable_2027=enable_2027)
        source = TermInput(backend, leftover, rest)
    except BaseException:
        backend.restore()
        raise
    t = Terminal(backend, source, renderer, caps, replies)
    backend.terminal = t
    atexit.register(t.close)
    return t


def _query(backend) -> tuple[list[tuple[str, object]], list[Event], str]:
    """Ask, and wait for DA1 (or the timeout). Returns the replies, the keys typed meanwhile,
    and the unparsed rest (half of a late reply): the input parser continues from it, so a
    reply cut by the timeout is never taken for keys."""
    backend.out.write(QUERY.encode())
    backend.out.flush()
    p = VTParser()
    events: list[Event] = []
    deadline = time.monotonic() + QUERY_TIMEOUT
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        data = backend.read_text(left)
        if data:
            events += p.feed(data)
            if any(k == "da1" for k, _ in p.replies):
                break
    return p.replies, events, p.buf


class TermInput:
    """The InputSource of a real terminal (either OS: the backend gives text and the size)."""

    def __init__(self, backend, leftover: list[Event] | None = None, rest: str = ""):
        self.b = backend
        self.parser = VTParser()
        self.queue: list[Event] = list(leftover or [])
        self.queue += self.parser.feed(rest)
        self._pending_since = time.monotonic()
        self._size = backend.size()

    def size(self) -> tuple[int, int]:
        return self._size

    def push(self, *events: Event) -> None:
        self.queue.extend(events)

    def _resized(self) -> None:
        cols, rows = self.b.size()
        if (cols, rows) != self._size:
            self._size = (cols, rows)
            self.queue.append(Resize(cols, rows))

    def read(self, timeout: float) -> list[Event]:
        deadline = time.monotonic() + max(timeout, 0.0)
        polled = False
        run_deferred = getattr(self.b, "run_deferred", None)   # a fake backend may have none
        while True:
            if run_deferred:
                run_deferred()              # Ctrl+Z or SIGTERM that came during a write
            if self.b.take_resize():
                self._resized()
            if self.queue:
                break
            now = time.monotonic()
            wait = deadline - now
            if self.parser.pending():
                esc_left = self._pending_since + ESC_TIMEOUT - now
                if esc_left <= 0:
                    self.queue += self.parser.flush()
                    continue
                wait = min(wait, esc_left)
            if wait <= 0:
                if polled:
                    break
                wait = 0.0
            polled = True
            data = self.b.read_text(wait)
            if data:
                was = self.parser.pending()
                self.queue += self.parser.feed(data)
                if self.parser.pending() and not was:
                    self._pending_since = time.monotonic()
        out, self.queue = self.queue, []
        for ev in out:
            if isinstance(ev, Key) and ev.key == "c" and ev.ctrl and not ev.alt:
                raise KeyboardInterrupt
        return out


# -- POSIX ---------------------------------------------------------------------------------
class _GuardedOut:
    """The terminal's output stream, counting the writes under way. CPython runs signal handlers
    inside BufferedWriter.flush() (between raw writes, its lock held), so a handler that wrote to
    the terminal then (Ctrl+Z, SIGTERM) failed with "reentrant call inside BufferedWriter" and
    left the terminal raw: while a write is under way the backend defers that work to read()."""

    def __init__(self, raw):
        self.raw = raw
        self.busy = 0

    def write(self, data: bytes) -> int:
        self.busy += 1
        try:
            return self.raw.write(data)
        finally:
            self.busy -= 1

    def flush(self) -> None:
        self.busy += 1
        try:
            self.raw.flush()
        finally:
            self.busy -= 1

    def fileno(self) -> int:
        return self.raw.fileno()


class PosixBackend:
    def __init__(self):
        if not (os.isatty(sys.stdin.fileno()) and os.isatty(sys.stdout.fileno())):
            raise RuntimeError("py-htop needs a terminal (stdin and stdout are not one)")
        self.fd = sys.stdin.fileno()
        self.out = _GuardedOut(sys.stdout.buffer)
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self._deferred: list = []           # a signal's work that met a write: done in read()
        self._saved = None
        self._old_handlers: dict[int, object] = {}
        self._rpipe = self._wpipe = -1
        self._resize = False
        self.terminal: Terminal | None = None

    def setup(self) -> None:
        import termios
        self._saved = termios.tcgetattr(self.fd)
        self._raw()
        self._rpipe, self._wpipe = os.pipe()
        os.set_blocking(self._wpipe, False)
        os.set_blocking(self._rpipe, False)
        # Ctrl+C always quits, as htop's does: a start with SIGINT ignored (a job of a shell
        # without job control, `trap '' INT`) gets Python's KeyboardInterrupt for the session.
        # Ctrl+Z suspends only where it may: SIGTSTP ignored stays ignored (nobody would
        # resume us). A handler someone else installed is kept for SIGINT.
        handlers = [(signal.SIGWINCH, self._on_winch), (signal.SIGTERM, self._on_term),
                    (signal.SIGHUP, self._on_term), (signal.SIGQUIT, self._on_term)]
        if signal.getsignal(signal.SIGTSTP) != signal.SIG_IGN:
            handlers.append((signal.SIGTSTP, self._on_tstp))
        if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
            handlers.append((signal.SIGINT, signal.default_int_handler))
        for sig, h in handlers:
            try:
                self._old_handlers[sig] = signal.signal(sig, h)
            except (ValueError, OSError):   # not the main thread: no signals, still raw
                pass

    def _raw(self) -> None:
        import termios
        a = termios.tcgetattr(self.fd)
        a[0] &= ~(termios.BRKINT | termios.ICRNL | termios.INPCK | termios.ISTRIP | termios.IXON)
        a[1] &= ~termios.OPOST
        a[2] |= termios.CS8
        a[3] &= ~(termios.ECHO | termios.ICANON | termios.IEXTEN)   # ISIG kept: Ctrl+C, Ctrl+Z
        a[6][termios.VMIN], a[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, a)

    def restore(self) -> None:
        import termios
        for sig, h in self._old_handlers.items():
            try:
                signal.signal(sig, h)
            except (ValueError, OSError, TypeError):
                pass
        self._old_handlers.clear()
        if self._saved is not None:
            try:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self._saved)
            except termios.error:
                pass
            self._saved = None
        for fd in (self._rpipe, self._wpipe):
            if fd >= 0:
                os.close(fd)
        self._rpipe = self._wpipe = -1

    # signals
    def _on_winch(self, *_):
        self._resize = True
        try:
            os.write(self._wpipe, b"w")
        except OSError:
            pass

    def _defer(self, work) -> bool:
        """In a handler: True if a write is under way, and then `work` waits for read()."""
        if not self.out.busy:
            return False
        self._deferred.append(work)
        self._on_winch()                    # wake read() (take_resize then compares the size)
        return True

    def run_deferred(self) -> None:
        while self._deferred:
            self._deferred.pop(0)()

    def _on_term(self, sig, frame):
        if not self._defer(lambda: self._terminate(sig)):
            self._terminate(sig)

    def _terminate(self, sig) -> None:
        if self.terminal is not None:
            self.terminal.close()
        else:
            self.restore()
        signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)

    def _on_tstp(self, sig, frame):
        if not self._defer(self._suspend):
            self._suspend()

    def _suspend(self) -> None:
        """Ctrl+Z: give the terminal back, stop, and on SIGCONT take it again and repaint."""
        import termios
        t = self.terminal
        started = bool(t and t.renderer.started)
        if t and started:
            t.renderer.stop()
        if self._saved is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._saved)
        signal.signal(signal.SIGTSTP, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTSTP)          # stops here until SIGCONT
        signal.signal(signal.SIGTSTP, self._on_tstp)
        self._raw()
        if t and started:
            t.renderer.start()                         # invalidates: the next frame is full
        self._on_winch()                               # the size may have changed meanwhile

    def take_resize(self) -> bool:
        r, self._resize = self._resize, False
        return r

    def size(self) -> tuple[int, int]:
        try:
            s = os.get_terminal_size(sys.stdout.fileno())
            return s.columns, s.lines
        except OSError:
            return 80, 24

    def read_text(self, timeout: float) -> str:
        import select
        fds = [self.fd] + ([self._rpipe] if self._rpipe >= 0 else [])
        try:
            r, _, _ = select.select(fds, [], [], max(timeout, 0.0))
        except InterruptedError:
            return ""
        if self._rpipe in r:
            try:
                os.read(self._rpipe, 512)
            except BlockingIOError:
                pass
        if self.fd in r:
            data = os.read(self.fd, 4096)
            if not data:
                raise EOFError("the terminal closed")
            return self._dec.decode(data)
        return ""
