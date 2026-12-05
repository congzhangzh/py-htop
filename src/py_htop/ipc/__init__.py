"""The debug IPC channel of a running py-htop (`py-htop --ipc`), owner-only. Owner: comp-ops.

    handle = ipc.serve(app)      # once, after the App is made
    ...  handle.poll()           # in the app's loop, every turn: answers what has come in
    handle.close()               # at the end (also removes the socket)

The channel: a Unix socket `<pid>.sock`, mode 0600, in a 0700 folder ($XDG_RUNTIME_DIR/py-htop,
else ~/.cache/py-htop); on Windows a named pipe `\\\\.\\pipe\\py-htop-<user SID>-<pid>` whose DACL
lets in only this user, and no remote client. The protocol is in proto.py (JSON lines).

Threads only move bytes: a listener thread accepts, one thread per client reads its lines and
waits for the answer. Every answer that reads the app's state or changes it (screen, state,
keys, resize) is made by poll(), on the app's thread, so the state is never touched from two
threads and a frame is never blocked: poll() takes what is queued and returns (a microsecond
when nothing came). `hello` and `timings` only read plain numbers and are answered at once on
the client's thread, so a slow frame (a cold collection) still shows as alive, with its
timings. A client gets {"error": ...} when the app has not polled for ANSWER_WAIT seconds.
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from py_htop.ipc.proto import MAX_LINE, Answerer, decode, encode

ANSWER_WAIT = 30.0                # a cold first collection on Windows takes > 10 s
WIN = sys.platform == "win32"
OFF_THREAD = ("hello", "timings")   # read only plain numbers: answered without the app's thread


# -- where the channels are ---------------------------------------------------------------------
def channel_dir(create: bool = False) -> str:
    """The folder of this user's sockets: 0700, ours, not a link (POSIX only)."""
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not (base and os.path.isdir(base) and os.stat(base).st_uid == os.getuid()):
        base = os.path.join(os.path.expanduser("~"), ".cache")
    d = os.path.join(base, "py-htop")
    if create:
        os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    import stat
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{d}: not a folder of ours")
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


@dataclass(slots=True)
class Channel:
    pid: int
    address: str                  # the socket's path, or the pipe's name
    started: float                # the process's start time (epoch seconds), 0 if unknown


def channels() -> list[Channel]:
    """This user's live channels, the newest process first."""
    import psutil
    found: list[Channel] = []
    if WIN:
        from py_htop.ipc import _win
        prefix = _win.pipe_prefix()
        try:
            names = os.listdir("\\\\.\\pipe\\")
        except OSError:
            names = []
        cands = [(n[len(prefix):], "\\\\.\\pipe\\" + n) for n in names if n.startswith(prefix)]
    else:
        try:
            d = channel_dir()
            cands = [(n[:-5], os.path.join(d, n)) for n in os.listdir(d) if n.endswith(".sock")]
        except OSError:
            cands = []
    for spid, addr in cands:
        if not spid.isdigit():
            continue
        try:
            started = psutil.Process(int(spid)).create_time()
        except psutil.Error:
            continue                                   # stale: its process has ended
        found.append(Channel(int(spid), addr, started))
    found.sort(key=lambda c: -c.started)
    return found


def _clean_stale(d: str) -> None:
    import psutil
    for n in os.listdir(d):
        if n.endswith(".sock") and n[:-5].isdigit() and not psutil.pid_exists(int(n[:-5])):
            try:
                os.unlink(os.path.join(d, n))
            except OSError:
                pass


# -- the POSIX transport ------------------------------------------------------------------------
class _SockConn:
    def __init__(self, s) -> None:
        self.s = s

    def recv(self, n: int) -> bytes:
        return self.s.recv(n)

    def sendall(self, b: bytes) -> None:
        self.s.sendall(b)

    def close(self) -> None:
        import socket
        try:
            self.s.shutdown(socket.SHUT_RDWR)          # wakes a thread blocked in recv
        except OSError:
            pass
        self.s.close()


class _SockListener:
    def __init__(self, path: str | None) -> None:
        import socket
        d = channel_dir(create=True)
        _clean_stale(d)
        self.address = path or os.path.join(d, f"{os.getpid()}.sock")
        if os.path.lexists(self.address):
            os.unlink(self.address)
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.bind(self.address)                    # in a 0700 folder: nobody else meanwhile
        os.chmod(self.address, 0o600)
        self.s.listen(8)
        self.s.settimeout(0.25)                      # the accept loop sees close() within this

    def accept(self) -> _SockConn | None:
        import socket
        try:
            c, _ = self.s.accept()
        except socket.timeout:
            return None
        c.settimeout(None)
        return _SockConn(c)

    def close(self) -> None:
        self.s.close()
        try:
            os.unlink(self.address)
        except OSError:
            pass


# -- the server ---------------------------------------------------------------------------------
@dataclass(slots=True)
class _Req:
    req: Any
    t0: float = field(default_factory=time.monotonic)
    reply: dict | None = None
    done: threading.Event = field(default_factory=threading.Event)
    dropped: bool = False         # the client's thread gave up (under Server._lock)
    claimed: bool = False         # poll() is answering it (under Server._lock)


class Server:
    """What serve() returns: poll() from the app's loop, close() at the end."""

    def __init__(self, app, listener) -> None:
        self.answerer = Answerer(app)
        self.listener = listener
        self.address: str = listener.address
        self._q: queue.SimpleQueue[_Req] = queue.SimpleQueue()
        self._waiting: list[_Req] = []
        self._conns: set = set()
        self._threads: list[threading.Thread] = []   # the clients' threads, joined at close
        self._lock = threading.Lock()
        self._unsent = 0                  # answers made by poll(), not yet written by their thread
        self._sent = threading.Condition(self._lock)
        self.closed = False
        self.served = 0
        self._t = threading.Thread(target=self._accept_loop, name="py-htop-ipc", daemon=True)
        self._t.start()

    # the app's side ----------------------------------------------------------------------------
    def poll(self) -> int:
        """Answer every request that has come in and may be answered now; never waits."""
        if self._q.empty() and not self._waiting:
            return 0
        while True:
            try:
                self._waiting.append(self._q.get_nowait())
            except queue.Empty:
                break
        now, n, keep = time.monotonic(), 0, []
        for r in self._waiting:
            if r.dropped:
                continue
            if self.answerer.ready(r.req, now - r.t0):
                with self._lock:
                    if r.dropped:
                        continue
                    r.claimed = True
                    self._unsent += 1
                r.reply = self.answerer.answer(r.req)
                r.done.set()
                n += 1
            else:
                keep.append(r)
        self._waiting = keep
        self.served += n
        return n

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.listener.close()
        with self._lock:                  # the answer to `q` still reaches its client
            self._sent.wait_for(lambda: self._unsent <= 0, timeout=1.0)
            conns = list(self._conns)
        for c in conns:
            c.close()
        # join them, so no thread of ours outlives close() (a fork after it, e.g. a pty,
        # would otherwise copy a threaded process): bounded, the accept loop wakes in 0.25 s
        end = time.monotonic() + 1.5
        for t in [self._t, *self._threads]:
            if t is not threading.current_thread():
                t.join(max(0.0, end - time.monotonic()))

    def __enter__(self) -> "Server":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # the threads' side -------------------------------------------------------------------------
    def _accept_loop(self) -> None:
        while not self.closed:
            try:
                c = self.listener.accept()
            except OSError:
                if self.closed:
                    return
                time.sleep(0.1)
                continue
            if c is None:
                continue
            if self.closed:
                c.close()
                return
            with self._lock:
                self._conns.add(c)
            t = threading.Thread(target=self._serve_conn, args=(c,), name="py-htop-ipc-conn",
                                 daemon=True)
            with self._lock:
                self._threads = [x for x in self._threads if x.is_alive()] + [t]
            t.start()

    def _serve_conn(self, c) -> None:
        buf = b""
        try:
            while not self.closed:
                try:
                    data = c.recv(65536)
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        self._reply(c, line)
                if len(buf) > MAX_LINE:
                    c.sendall(encode({"error": f"a request longer than {MAX_LINE} bytes"}))
                    break
        except OSError:
            pass
        finally:
            with self._lock:
                self._conns.discard(c)
            c.close()

    def _reply(self, c, line: bytes) -> None:
        answered = False
        try:
            out, answered = self._ask(line)
            c.sendall(encode(out))
        finally:
            if answered:
                with self._lock:
                    self._unsent -= 1
                    self._sent.notify_all()

    def _ask(self, line: bytes) -> tuple[dict, bool]:
        """The answer, and whether poll() made it (counted in _unsent until written)."""
        try:
            req = decode(line)
        except ValueError as e:
            return {"error": f"not JSON: {e}"}, False
        if isinstance(req, dict) and req.get("cmd") in OFF_THREAD:
            return self.answerer.answer(req), False
        r = _Req(req)
        self._q.put(r)
        if not r.done.wait(ANSWER_WAIT):
            with self._lock:
                if not r.claimed:
                    r.dropped = True
                    return {"error": f"the app did not answer within {ANSWER_WAIT:.0f} s "
                                     "(not polling?)"}, False
            r.done.wait()                 # poll() is answering it right now
        return r.reply or {"error": "no answer"}, True


def serve(app, address: str | None = None) -> Server:
    """Open this process's channel for app and return the handle (poll() / close())."""
    if WIN:
        from py_htop.ipc import _win
        return Server(app, _win.PipeListener(address))
    return Server(app, _SockListener(address))


# -- the client side (py-htop-ctl) --------------------------------------------------------------
class Client:
    """One connection to a channel: request(obj) -> the answer (a dict)."""

    def __init__(self, address: str, timeout: float = ANSWER_WAIT + 5) -> None:
        self.address = address
        if WIN:
            from py_htop.ipc import _win
            self.c = _win.connect(address, timeout)
        else:
            import socket
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(address)
            self.c = _SockConn(s)
        self.buf = b""

    def request(self, obj: Any) -> dict:
        self.c.sendall(encode(obj))
        while b"\n" not in self.buf:
            data = self.c.recv(65536)
            if not data:
                raise ConnectionError("the channel closed")
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        return decode(line)

    def close(self) -> None:
        self.c.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def run_headless(app, server: Server, frame: float = 0.05,
                 until: float | None = None) -> None:
    """A loop without a terminal (App with ScriptedInput, no renderer): poll, step, sleep;
    until the app quits (the `q` key through the channel) or `until` (monotonic) passes.
    For the mesh and the tests: `python -m py_htop.ipc --headless 120x40`."""
    while until is None or time.monotonic() < until:
        server.poll()
        if app.state.quit:                 # `q` came through the channel: no slow last frame
            break
        app.step()
        time.sleep(frame)
    server.poll()
