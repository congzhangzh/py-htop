"""The diff renderer on the app's own view: bytes and present time at 200x50, 1000 fake processes.

    uv run python bench/render.py [--frames 30] [--json] [--label <what changed>]

The app (FakeCollector, deterministic: a virtual clock, one second a round) draws into a Screen;
DiffRenderer turns it into bytes for a modern terminal (24-bit colour, synchronized output).
Three kinds of frame, each the median over --frames:
- changed: a refresh (a new collection: CPU, memory, times move) plus a key every 5th frame;
- unchanged: the same screen again (nothing collected, no key): the target is 0 bytes;
- full: a repaint of everything (after a resize or a suspend).

    {"commit": "7b13f40", "dirty": false, "os": "linux", "python": "3.14.10", "size": [200, 50],
     "procs": 1000, "changed": {"bytes": 3361, "present_ms": 1.2}, "unchanged": {"bytes": 0,
     "present_ms": 0.3}, "full": {"bytes": 4755, "present_ms": 1.9}, "draw_ms": 1.4}

Bytes are exact and the same on every machine for one commit (they move when the view changes;
the PID column is pinned to 7 digits, as a Linux pid_max of 4194304 gives);
times are this machine's. With --label the result is kept as
bench/results/render-<label>-<YYYYMMDD-HHMM>.json (never over an existing file); add its row to
bench/README.md. A CI job compares against the newest recorded run, relatively.
"""
from __future__ import annotations

import argparse
import io
import json
import platform
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from startup import commit  # noqa: E402

from py_htop.app import App  # noqa: E402
from py_htop.collect.fake import FakeCollector  # noqa: E402
from py_htop.ops import FakeOps  # noqa: E402
from py_htop.term.caps import MODERN  # noqa: E402
from py_htop.term.input import Key, ScriptedInput  # noqa: E402
from py_htop.term.render import DiffRenderer  # noqa: E402
from py_htop.ui import columns  # noqa: E402

COLS, ROWS, PROCS = 200, 50, 1000
# The PID column is as wide as this OS's widest pid (Linux pid_max: 7 digits here, macOS and
# Windows 5): pinned, so one commit draws the same screen, and writes the same bytes, everywhere.
PID_DIGITS = 7
columns.os_pid_digits = lambda: PID_DIGITS


def measure(frames: int) -> dict:
    out = io.BytesIO()
    r = DiffRenderer(out, MODERN)
    inp = ScriptedInput(size=(COLS, ROWS))
    app = App(FakeCollector(n=PROCS), FakeOps(), inp, r, MODERN, interval=0.0)
    app.step()
    app.step()                                     # CPU % needs two collections
    changed, unchanged, full, draw = [], [], [], []
    for i in range(frames):
        if i % 5 == 4:
            inp.push(Key("down"))
        app.step()                                 # interval 0: a collection every step
        changed.append((app.timings.bytes_out, app.timings.present_ms))
        draw.append(app.timings.draw_ms)
        t0 = time.perf_counter()
        n = r.present(app.screen)                  # the same screen: nothing to write
        unchanged.append((n, (time.perf_counter() - t0) * 1000))
        r.invalidate()
        t0 = time.perf_counter()
        n = r.present(app.screen)                  # everything again
        full.append((n, (time.perf_counter() - t0) * 1000))

    def med(xs: list[tuple[int, float]]) -> dict:
        return {"bytes": int(statistics.median(b for b, _ in xs)),
                "present_ms": round(statistics.median(t for _, t in xs), 2)}
    return {"changed": med(changed), "unchanged": med(unchanged), "full": med(full),
            "draw_ms": round(statistics.median(draw), 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=30)
    ap.add_argument("--json", action="store_true", help="print one JSON line")
    ap.add_argument("--label", help="keep the result under bench/results with this name")
    a = ap.parse_args()
    m = measure(a.frames)
    sha, dirty = commit()
    out = {"commit": sha, "dirty": dirty, "os": sys.platform, "machine": platform.machine(),
           "python": platform.python_version(), "size": [COLS, ROWS], "procs": PROCS,
           "frames": a.frames, **m}
    line = json.dumps(out)
    if a.json:
        print(line)
    else:
        for k in ("changed", "unchanged", "full"):
            print(f"{k:9} {m[k]['bytes']:7} B  {m[k]['present_ms']:6.2f} ms")
        print(f"draw      {m['draw_ms']:15.2f} ms   ({COLS}x{ROWS}, {PROCS} procs, median of "
              f"{a.frames}; {out['os']} {out['machine']}, python {out['python']}, {sha}"
              f"{' dirty' if dirty else ''})")
    if a.label:
        f = HERE / "results" / f"render-{a.label}-{datetime.now():%Y%m%d-%H%M}.json"
        f.parent.mkdir(exist_ok=True)
        with open(f, "x", encoding="utf-8") as fh:   # never over an existing run
            fh.write(line + "\n")
        print(f"kept: {f.relative_to(HERE.parent)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
