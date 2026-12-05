#!/usr/bin/env python3
"""Fail a commit whose drawing writes other bytes than the recorded run, or got slow.

Usage: release/render_gate.py <run.json> [<results dir>] [--max-changed 1.2] [--max-unchanged 0.25]
  <run.json>     the last line of `bench/render.py --json`, made on this runner
  <results dir>  where recorded runs live (default bench/results); the baseline is the newest
                 render-*.json, by the YYYYMMDD-HHMM stamp in its name

Checked:
1. the bytes, exactly: the fake collector runs on a virtual clock, so one commit writes the
   same bytes on every machine (changed / unchanged / full: 4042 / 0 / 7493 at 200x50, 1000
   processes, at 9b31d2f, ui's real screen, on Linux, the Mac and Windows; 3400 / 0 / 4847 on
   the first view at 8a9fe45). Other bytes mean the view or the
   renderer changed: if that is meant, record a new run (`bench/render.py --label <what>`)
   and its row in bench/README.md in the same change. An unchanged frame writes 0 bytes, always.
2. the times, only relatively, all measured in this run on this runner (CI runners are other,
   shared machines: raw milliseconds from two machines can't be compared): a changed frame's
   present at most --max-changed x a full repaint's (0.80 to 0.84 on our four machines), an
   unchanged frame's at most --max-unchanged x a full repaint's (~0.03).
Exit 0 = the same bytes and fast enough, 1 = other bytes or too slow, 2 = no baseline or a
malformed run.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ap = argparse.ArgumentParser(usage=__doc__)
ap.add_argument("run")
ap.add_argument("results", nargs="?", default="bench/results")
ap.add_argument("--max-changed", type=float, default=1.2)
ap.add_argument("--max-unchanged", type=float, default=0.25)
a = ap.parse_args()


def last_json(path: Path) -> dict:
    """The last line, as JSON. Read by its BOM: PowerShell 5's `>` writes UTF-16 LE with one,
    bash's writes UTF-8 bytes as they came."""
    raw = path.read_bytes()
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return json.loads(raw.decode(enc).strip().splitlines()[-1])


def stamp(path: Path) -> str:
    m = re.search(r"(\d{8}-\d{4})", path.name)
    return m.group(1) if m else ""


KINDS = ("changed", "unchanged", "full")
try:
    run = last_json(Path(a.run))
    got = {k: (int(run[k]["bytes"]), float(run[k]["present_ms"])) for k in KINDS}
    shape = (run["size"], run["procs"])
except (OSError, ValueError, KeyError, TypeError) as e:
    print(f"render gate: a malformed run {a.run}: {e!r}", file=sys.stderr)
    sys.exit(2)
recorded = sorted(Path(a.results).glob("render-*.json"), key=stamp)
if not recorded:
    print(f"render gate: no render-*.json in {a.results}", file=sys.stderr)
    sys.exit(2)
base_file = recorded[-1]
base = last_json(base_file)
if (base["size"], base["procs"]) != shape:
    print(f"render gate: the run ({shape}) and {base_file.name} ({base['size']}, {base['procs']}) "
          f"measure different screens", file=sys.stderr)
    sys.exit(2)

full_ms = max(got["full"][1], 1e-6)
checks = [(f"{k} bytes", f"{got[k][0]} B", f"== {base[k]['bytes']} B", got[k][0] == base[k]["bytes"])
          for k in KINDS]
checks += [
    ("unchanged writes 0", f"{got['unchanged'][0]} B", "== 0 B", got["unchanged"][0] == 0),
    ("changed / full ms", f"{got['changed'][1] / full_ms:.2f}x", f"<= {a.max_changed:.2f}x",
     got["changed"][1] <= a.max_changed * full_ms),
    ("unchanged / full ms", f"{got['unchanged'][1] / full_ms:.2f}x", f"<= {a.max_unchanged:.2f}x",
     got["unchanged"][1] <= a.max_unchanged * full_ms),
]
print(f"{run.get('os', '?')}: {shape[0][0]}x{shape[0][1]}, {shape[1]} processes, full repaint "
      f"{got['full'][1]:.2f} ms; baseline {base_file.name} (commit {base.get('commit') or '?'})")
for name, g, want, ok in checks:
    print(f"  {name:<20} {g:>10}  {want}{'' if ok else '  <- differs'}")
bad = [name for name, _, _, ok in checks if not ok]
if bad:
    print(f"render gate: failed: {', '.join(bad)}"
          + ("; if the drawing changed on purpose, record a new run: bench/render.py --label <what>"
             if any("bytes" in b for b in bad) else ""))
    sys.exit(1)
print("render gate: ok")
