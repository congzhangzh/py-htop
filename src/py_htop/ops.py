"""Process operations: act on processes, and say why when the user may not.

FROZEN (interfaces.md). Owner: comp-ops.

Every operation returns a Result and never raises for a refusal: the UI shows
i18n.t(result.reason) (with result.detail) and the operation never fails silently.
On Windows, "signals" are the operations Windows has (end, end the tree); priority is the
priority class; suspend/resume are NtSuspendProcess/NtResumeProcess.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Reason(StrEnum):
    """Why an operation did not happen: each value is an i18n key (catalog: ops.*)."""
    OTHER_USER = "ops.other_user"        # another user's process
    NEEDS_ADMIN = "ops.needs_admin"      # needs root / Administrator
    GONE = "ops.gone"                    # the process ended meanwhile
    PROTECTED = "ops.protected"          # the OS protects it (Windows protected process, PID 1…)
    UNSUPPORTED = "ops.unsupported"      # this OS has no such operation
    FAILED = "ops.failed"                # anything else: detail says what


@dataclass(slots=True, frozen=True)
class Result:
    pid: int
    ok: bool
    reason: Reason | None = None
    detail: str = ""                     # the OS's own words (errno, Win32 error), for the overlay


@dataclass(slots=True, frozen=True)
class Signal:
    key: str                             # i18n key: "sig.term", "sig.kill", "win.end", "win.end_tree"
    number: int                          # the signal number (Windows: 0 for end, -1 for end tree)


class Ops(Protocol):
    def signals(self) -> list[Signal]: ...                         # what F9 offers on this OS
    def send(self, pid: int, sig: Signal) -> Result: ...
    def end_tree(self, pid: int) -> list[Result]: ...              # children first
    def set_nice(self, pid: int, nice: int) -> Result: ...         # -20..19; Windows: a class
    def suspend(self, pid: int) -> Result: ...
    def resume(self, pid: int) -> Result: ...
    def get_affinity(self, pid: int) -> list[int] | Result: ...    # CPU indexes, or why not
    def set_affinity(self, pid: int, cpus: list[int]) -> Result: ...


class FakeOps:
    """Records what was asked; refuses pids divisible by 7 as another user's, so the UI's
    "not allowed" path is exercised without touching a real process."""

    def __init__(self) -> None:
        self.log: list[tuple[str, int, object]] = []

    def _do(self, what: str, pid: int, arg: object = None) -> Result:
        self.log.append((what, pid, arg))
        if pid % 7 == 0:
            return Result(pid, False, Reason.OTHER_USER, "fake: EPERM")
        return Result(pid, True)

    def signals(self) -> list[Signal]:
        return [Signal("sig.term", 15), Signal("sig.kill", 9), Signal("sig.hup", 1),
                Signal("sig.int", 2), Signal("sig.stop", 19), Signal("sig.cont", 18)]

    def send(self, pid: int, sig: Signal) -> Result:
        return self._do("send", pid, sig.number)

    def end_tree(self, pid: int) -> list[Result]:
        return [self._do("end_tree", pid)]

    def set_nice(self, pid: int, nice: int) -> Result:
        return self._do("nice", pid, nice)

    def suspend(self, pid: int) -> Result:
        return self._do("suspend", pid)

    def resume(self, pid: int) -> Result:
        return self._do("resume", pid)

    def get_affinity(self, pid: int) -> list[int] | Result:
        return [0, 1, 2, 3]

    def set_affinity(self, pid: int, cpus: list[int]) -> Result:
        return self._do("affinity", pid, tuple(cpus))


def default_ops(fake: bool = False) -> Ops:
    if fake:
        return FakeOps()
    # comp-ops replaces this with the real one per OS (psutil + native where needed)
    return FakeOps()
