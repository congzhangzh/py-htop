"""py-htop: a plain htop in the terminal, for Linux, macOS and Windows.

The skeleton: the command line and a one-shot text listing (`--once`) over the collector
interface. The TUI, the per-OS collectors, the languages, the debug overlay and the IPC
channel are the components' work (see README, "Layout").
"""
from __future__ import annotations

import argparse
import sys
import time

from py_htop.collect import default_collector

try:
    from py_htop._build import COMMIT  # written by release.yml
except ImportError:
    COMMIT = ""


def version() -> str:
    from importlib.metadata import PackageNotFoundError, version as v
    try:
        ver = v("py-htop")
    except PackageNotFoundError:
        ver = "0+checkout"
    return f"py-htop {ver}" + (f" ({COMMIT[:12]})" if COMMIT else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="py-htop", description="A plain htop in the terminal.")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    ap.add_argument("--once", action="store_true",
                    help="print one listing of every process as text and exit")
    ap.add_argument("--collector", default=None,
                    help="force a collector by name (default: the fastest for this OS)")
    ap.add_argument("--lang", default=None, help="the language (en, zh, ja, fr)")
    a = ap.parse_args(argv)
    if a.version:
        print(version())
        return 0
    col = default_collector(a.collector)
    if a.once:
        t0 = time.perf_counter()
        procs = col.collect()
        ms = (time.perf_counter() - t0) * 1000
        out = sys.stdout
        out.write(f"{'PID':>7} {'PPID':>7} {'USER':<12} {'S':1} {'RES MiB':>8}  COMMAND\n")
        for p in sorted(procs, key=lambda p: p.pid):
            out.write(f"{p.pid:>7} {p.ppid:>7} {p.user[:12]:<12} {p.state[:1]:1} "
                      f"{p.rss / 1048576:>8.1f}  {p.name}\n")
        out.write(f"# {len(procs)} processes, collected in {ms:.1f} ms by {col.name}\n")
        return 0
    print("py-htop: the TUI is not built yet; try --once", file=sys.stderr)
    return 2
