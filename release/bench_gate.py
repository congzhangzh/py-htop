#!/usr/bin/env python3
"""Fail a release whose own collector got slow, on this runner's OS.

Usage: release/bench_gate.py <run.json> [<results dir>] [--floor 0.3] [--max-us 100]
                             [--max-cold-ms 500]
  <run.json>     the last line of `bench/collect_speed.py --json`, made on this runner
  <results dir>  where recorded runs live (default bench/results); the baseline is the newest
                 collect-<os>-*.json for this run's OS (linux, macos, windows), by the
                 YYYYMMDD-HHMM stamp in its name

Recorded runs come from our own machines and CI runners are other, shared machines, so raw
milliseconds from two machines can't be compared. Checked:
1. the lead: psutil's wall / the own collector's, both measured in the same run on the same
   machine, must be at least floor x the baseline's lead (default 0.3: the leads of our own
   machines already differ 2x to 3x, so only a large drop counts);
2. two ceilings that hold on any machine: the steady collection at most --max-us per process
   (the targets: 30 ms for ~1000 processes; 100 us is 3x that, a slow shared runner's room),
   and the first collection at most --max-cold-ms (start to first screen <= 300 ms; a bug once
   made it 1.6 s on Windows).
Exit 0 = fast enough, 1 = too slow, 2 = no baseline or a malformed run.
"""
import argparse
import json
import re
import sys
from pathlib import Path

OS_OF = {"linux": "linux", "windows": "windows", "macos": "macos"}

ap = argparse.ArgumentParser(usage=__doc__)
ap.add_argument("run")
ap.add_argument("results", nargs="?", default="bench/results")
ap.add_argument("--floor", type=float, default=0.3)
ap.add_argument("--max-us", type=float, default=100.0)
ap.add_argument("--max-cold-ms", type=float, default=500.0)
a = ap.parse_args()


def last_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])


def stamp(path: Path) -> str:
    m = re.search(r"(\d{8}-\d{4})", path.name)
    return m.group(1) if m else ""


try:
    run = last_json(Path(a.run))
    osname = OS_OF[run["own_name"]]
    own, lead = run["own"], float(run["lead"])
except (OSError, ValueError, KeyError) as e:
    print(f"bench gate: a malformed run {a.run}: {e!r}", file=sys.stderr)
    sys.exit(2)
recorded = sorted(Path(a.results).glob(f"collect-{osname}-*.json"), key=stamp)
if not recorded:
    print(f"bench gate: no collect-{osname}-*.json in {a.results}", file=sys.stderr)
    sys.exit(2)
base_file = recorded[-1]
base = last_json(base_file)

checks = [
    ("lead over psutil", f"{lead:.1f}x", f">= {a.floor * base['lead']:.1f}x "
     f"({a.floor:.0%} of {base['lead']:.1f}x)", lead >= a.floor * base["lead"]),
    ("steady, per process", f"{own['us_per_proc']:.1f} us", f"<= {a.max_us:.0f} us",
     own["us_per_proc"] <= a.max_us),
    ("first collection", f"{own['cold_ms']:.1f} ms", f"<= {a.max_cold_ms:.0f} ms",
     own["cold_ms"] <= a.max_cold_ms),
]
print(f"{osname}: {own['n']} processes, own {own['wall_ms']:.2f} ms, psutil "
      f"{run['psutil']['wall_ms']:.1f} ms; baseline {base_file.name} "
      f"(commit {base.get('commit') or '?'}, lead {base['lead']:.1f}x)")
for name, got, want, ok in checks:
    print(f"  {name:<20} {got:>10}  {want}{'' if ok else '  <- too slow'}")
bad = [name for name, _, _, ok in checks if not ok]
if bad:
    print(f"bench gate: too slow: {', '.join(bad)}")
    sys.exit(1)
print("bench gate: ok")
