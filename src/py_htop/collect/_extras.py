"""The per-process extras (user, command line), off the refresh's path. Owner: comp-collect.

A refresh must not wait on them (interfaces.md): on Windows through psutil they cost ~15 ms a
process (spike v2), natively still one OpenProcess + token + PEB read each. So each collector
hands its new processes to one `Extras`:

- a looked-up value is cached by (pid, start key), so a reused pid is a new process;
- each refresh spends at most `budget_ms` looking up new ones inline (most refreshes have none
  or a few), the first refresh `first_budget_ms`, so the first screen has them;
- the rest go to one daemon thread in one batch at the refresh's end (seen()), and a later
  refresh picks them up (until then they stay
  None, which the UI shows as pending);
- keys of processes no longer seen are dropped every `prune_every` refreshes.

`lookup(pid, key, hint) -> (user, cmdline)` is the collector's; it returns "?" / "" for what
the OS refused (never None, which means "not looked up yet") and must not raise.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Hashable, Iterable

Key = Hashable
Lookup = Callable[[int, Key, object], tuple[str, str]]


class Extras:
    def __init__(self, lookup: Lookup, budget_ms: float = 3.0, thread: bool = True,
                 prune_every: int = 30, idle_exit: float = 1.0, first_budget_ms: float = 25.0,
                 clock: Callable[[], float] = time.perf_counter):
        self.lookup = lookup
        self.clock = clock   # seconds; the tests give one of their own (no wall time in a test)
        self.budget = budget_ms / 1000.0
        # the first refresh may spend more, so the first screen has users and commands: its
        # first lookup alone is cold (the user database loads) and overran 3 ms in the demo box,
        # leaving every row pending; 25 ms keeps the start well inside its 300 ms
        self.first_budget = max(first_budget_ms, budget_ms) / 1000.0
        self.prune_every = prune_every
        self.idle_exit = idle_exit
        self._done: dict[Key, tuple[str, str]] = {}
        self._queued: set[Key] = set()
        self._todo: deque[tuple[int, Key, object]] = deque()
        self._batch: list[tuple[int, Key, object]] = []
        self._cv = threading.Condition()
        self._closed = False
        self._rounds = 0
        self._thread: threading.Thread | None = None
        self._use_thread = thread
        self.inline = 0      # looked up inside a refresh (for the tests and the bench)
        self.background = 0  # looked up on the thread

    # -- the refresh side ------------------------------------------------------------------
    def get(self, pid: int, key: Key, hint: object, deadline: float) -> tuple[str, str] | None:
        """The extras if known; else looked up now while before `deadline`, else queued for
        the thread (handed over in one batch by seen(), never one lock per process: on Windows
        a lock handoff per process cost a 15.6 ms timer tick each, 4 s for 357; measured)."""
        v = self._done.get(key)
        if v is not None:
            return v
        if self.clock() < deadline:
            v = self._lookup(pid, key, hint)
            self._done[key] = v
            self.inline += 1
            return v
        if key not in self._queued:
            self._batch.append((pid, key, hint))
        return None

    def deadline(self) -> float:
        """Call once per refresh, before the first get()."""
        return self.clock() + (self.first_budget if self._rounds == 0 else self.budget)

    def seen(self, keys: Iterable[Key]) -> None:
        """Call once per refresh, after the last get(), with every key it saw: hands the
        refresh's misses to the thread at once, and drops the dead keys now and then."""
        if self._batch:
            batch, self._batch = self._batch, []
            with self._cv:
                for item in batch:
                    if item[1] not in self._queued:
                        self._queued.add(item[1])
                        self._todo.append(item)
                self._cv.notify()
            self._start()
        self._rounds += 1
        if self._rounds % self.prune_every:
            return
        alive = set(keys)
        with self._cv:
            for k in [k for k in self._done if k not in alive]:
                del self._done[k]

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Block until the thread has nothing queued (tests, the bench)."""
        end = time.monotonic() + timeout
        with self._cv:
            while self._queued and not self._closed:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()
            t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(1.0)   # its lookup in flight finishes first (tens of microseconds)

    # -- the thread side -------------------------------------------------------------------
    def _lookup(self, pid: int, key: Key, hint: object) -> tuple[str, str]:
        try:
            return self.lookup(pid, key, hint)
        except Exception:  # a lookup must not raise; if one does, it is a refusal
            return ("?", "")

    def _start(self) -> None:
        if not self._use_thread:
            self._drain()
            return
        with self._cv:
            if self._thread is None and not self._closed:
                self._thread = threading.Thread(target=self._run, name="py-htop-extras",
                                                daemon=True)
                self._thread.start()

    def _drain(self) -> None:
        while self._todo:
            pid, key, hint = self._todo.popleft()
            self._done[key] = self._lookup(pid, key, hint)
            self._queued.discard(key)
            self.background += 1

    def _run(self) -> None:
        """Look up what is queued; after `idle_exit` s with nothing to do the thread ends (the
        next batch starts another), so an idle py-htop has no second thread: a fork in a
        threaded process is unsafe (Python warns on forkpty()), and it costs nothing."""
        while True:
            with self._cv:
                if not self._todo and not self._closed:
                    self._cv.wait(self.idle_exit)
                if self._closed or not self._todo:
                    self._thread = None
                    self._cv.notify_all()
                    return
                pid, key, hint = self._todo.popleft()
            v = self._lookup(pid, key, hint)   # outside the lock: ctypes calls drop the GIL
            with self._cv:
                self._done[key] = v
                self._queued.discard(key)
                self.background += 1
                if not self._queued:
                    self._cv.notify_all()
