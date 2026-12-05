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


# Windows' priority classes on the nice scale (-20..19), one table for the collectors (Proc.nice)
# and the operations (set_nice picks the nearest class, one class per F7 / F8 step).
WIN_CLASS_NICE: dict[int, int] = {
    0x100: -20,    # REALTIME_PRIORITY_CLASS (needs administrator, else Windows gives HIGH)
    0x80: -10,     # HIGH_PRIORITY_CLASS
    0x8000: -5,    # ABOVE_NORMAL_PRIORITY_CLASS
    0x20: 0,       # NORMAL_PRIORITY_CLASS
    0x4000: 10,    # BELOW_NORMAL_PRIORITY_CLASS
    0x40: 19,      # IDLE_PRIORITY_CLASS
}

_BY_NICE = sorted(WIN_CLASS_NICE.items(), key=lambda kv: kv[1])     # REALTIME (-20) … IDLE (19)


def win_class_for(nice: int, current: int | None = None) -> int:
    """The Windows priority class for a nice value. The nearest class wins; but when that is
    the class it has now and the nice asked differs from that class's own, move one class
    that way, so F7 / F8 (nice -1 / +1 from the shown value) always change something."""
    nice = max(-20, min(19, int(nice)))
    best = min(_BY_NICE, key=lambda kv: (abs(kv[1] - nice), kv[1]))
    if current in WIN_CLASS_NICE and best[0] == current and nice != WIN_CLASS_NICE[current]:
        i = _BY_NICE.index(best)
        j = i - 1 if nice < WIN_CLASS_NICE[current] else i + 1
        if 0 <= j < len(_BY_NICE):
            best = _BY_NICE[j]
    return best[0]

WIN_CLASS_NAMES: dict[int, str] = {0x100: "Realtime", 0x80: "High", 0x8000: "Above normal",
                                   0x20: "Normal", 0x4000: "Below normal", 0x40: "Idle"}
REALTIME_PRIORITY_CLASS = 0x100


def win_class_name(cls: int) -> str:
    return WIN_CLASS_NAMES.get(cls, f"{cls:#x}")


def win_priority_result(pid: int, want: int, got: int, why: str = "") -> "Result":
    """Judge SetPriorityClass by what Windows reads back, never by its return value alone:
    Windows may keep another class and still say yes (REALTIME without the privilege becomes
    HIGH; a job object with a priority-class limit keeps its own). why: the cause, if known."""
    if got == want:
        return Result(pid, True)
    tail = f"; {why}" if why else ""
    if want == REALTIME_PRIORITY_CLASS:
        return Result(pid, False, Reason.NEEDS_ADMIN,
                      f"Realtime needs administrator; Windows set {win_class_name(got)}{tail}")
    return Result(pid, False, Reason.FAILED,
                  f"Windows kept the priority at {win_class_name(got)} "
                  f"(asked {win_class_name(want)}){tail}")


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
    """The real operations of this OS (FakeOps with fake=True: touches nothing)."""
    if fake:
        return FakeOps()
    import sys
    if sys.platform == "win32":
        from py_htop.ops_windows import WindowsOps
        return WindowsOps()
    from py_htop.ops_posix import PosixOps
    return PosixOps()
