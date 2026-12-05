"""py-htop: a plain htop in the terminal, for Linux, macOS and Windows.

The areas meet at frozen interfaces (docs/interfaces.md): collect (snapshots), ops (process
operations), term (caps, screen, renderer, input), i18n, debug (timings, IPC), app + ui.
"""
from __future__ import annotations

import argparse
import sys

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
    ap.add_argument("--screen", metavar="COLSxROWS", nargs="?", const="120x40",
                    help="draw two frames headless and print the screen as text (no terminal)")
    ap.add_argument("--collector", default=None,
                    help="force a collector by name: fake, psutil, … (default: this OS's fastest)")
    ap.add_argument("--fake", action="store_true",
                    help="fake processes and operations that touch nothing (the UI without data)")
    ap.add_argument("--lang", default=None, help="the language: en, zh, ja, fr")
    a = ap.parse_args(argv)
    if a.version:
        print(version())
        return 0
    from py_htop import i18n
    from py_htop.collect import default_collector
    i18n.set_lang(a.lang)
    col = default_collector("fake" if a.fake else a.collector)
    out = sys.stdout
    if a.once:
        snap = col.collect()
        out.write(f"{'PID':>7} {'PPID':>7} {'USER':<12} {'S':1} {'RES MiB':>8}  COMMAND\n")
        for p in sorted(snap.procs, key=lambda p: p.pid):
            out.write(f"{p.pid:>7} {p.ppid:>7} {(p.user or '')[:12]:<12} {p.state[:1]:1} "
                      f"{p.rss / 1048576:>8.1f}  {p.name}\n")
        out.write(f"# {len(snap.procs)} processes, collected in {snap.collect_ms:.1f} ms "
                  f"by {snap.collector}\n")
        return 0
    if a.screen:
        from py_htop.app import App
        from py_htop.ops import default_ops
        from py_htop.term.caps import PLAIN
        from py_htop.term.input import ScriptedInput
        cols, rows = (int(v) for v in a.screen.lower().split("x"))
        app = App(col, default_ops(fake=True), ScriptedInput(size=(cols, rows)), None, PLAIN,
                  interval=0.0)
        app.step()
        app.step()                       # the second has CPU % from two snapshots
        out.write("\n".join(r.rstrip() for r in app.screen.text()) + "\n")
        return 0
    print("py-htop: the interactive screen is not built yet; try --screen or --once",
          file=sys.stderr)
    return 2
