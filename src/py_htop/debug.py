"""What the debug overlay shows and the IPC channel serves: the app's own timings.

FROZEN (interfaces.md). Owner: comp-ops (the IPC side); comp-ui draws the overlay from it.

The IPC channel (comp-ops builds it): `py-htop --ipc` listens on a Unix socket (mode 0600, in
$XDG_RUNTIME_DIR or ~/.cache/py-htop) or a Windows named pipe (DACL: the owner only), one
JSON object per line each way. Requests: {"cmd": "screen"} -> {"rows": [...]};
{"cmd": "state"} -> App.state_dict(); {"cmd": "timings"} -> Timings.as_dict();
{"cmd": "keys", "keys": [...]} -> {"ok": true} (each a Key's fields). `py-htop-ctl` is the client.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(slots=True)
class Timings:
    frames: int = 0
    collect_ms: float = 0.0     # the last collection
    draw_ms: float = 0.0        # the last frame drawn into the Screen
    present_ms: float = 0.0     # the last frame turned into bytes and written
    bytes_out: int = 0          # bytes written for the last frame
    own_cpu_pct: float = 0.0    # this process, over the last second
    collector: str = ""
    caps: str = ""              # the terminal's caps, by name

    def as_dict(self) -> dict:
        return asdict(self)
