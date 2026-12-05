"""py-htop: a plain htop in the terminal, for Linux, macOS and Windows.

The areas meet at frozen interfaces (docs/interfaces.md): collect (snapshots), ops (process
operations), term (caps, screen, renderer, input), i18n, debug (timings, IPC), app + ui.
"""
from __future__ import annotations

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


def _argparse() -> "argparse.ArgumentParser":
    """The full parser: --help, errors and anything the fast path does not take."""
    import argparse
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
    ap.add_argument("-d", "--delay", type=int, default=None, metavar="TENTHS",
                    help="the refresh interval in tenths of a second (as htop; default 15)")
    ap.add_argument("--debug", action="store_true", help="open with the debug overlay shown")
    ap.add_argument("--ipc", action="store_true",
                    help="serve the debug channel (owner-only) that py-htop-ctl reads and drives")
    return ap


_FLAGS = ("version", "once", "fake", "debug", "ipc")
_VALUES = {"--collector": "collector", "--lang": "lang", "--delay": "delay", "-d": "delay"}


def _fast(argv: list[str]):
    """The common command lines without argparse, which costs ~85 ms of the start on Windows
    (its help formatter imports shutil and _colorize even when nothing is printed). Returns
    None for anything else (-h, an unknown flag, a missing or bad value): argparse then
    parses it, so its errors and help stay the reference. tests/test_ui.py checks both agree."""
    from types import SimpleNamespace
    a = SimpleNamespace(**{f: False for f in _FLAGS}, screen=None, collector=None, lang=None,
                        delay=None)
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, eq, val = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if not eq and arg.startswith("-d") and len(arg) > 2 and not arg.startswith("--"):
            name, eq, val = "-d", "=", arg[2:]                   # -d10, as argparse takes it
        if name.startswith("--") and name[2:] in _FLAGS and not eq:
            setattr(a, name[2:], True)
        elif name == "--screen":
            if eq:
                a.screen = val
            elif i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
                a.screen = argv[i]
            else:
                a.screen = "120x40"
        elif name in _VALUES:
            if not eq:
                if i + 1 >= len(argv) or argv[i + 1].startswith("-"):
                    return None
                i += 1
                val = argv[i]
            if _VALUES[name] == "delay":
                if not val.isdigit():
                    return None
                val = int(val)
            setattr(a, _VALUES[name], val)
        else:
            return None
        i += 1
    return a


def _utf8_out() -> None:
    """Text to a pipe or a file is UTF-8 whatever the system's code page (a Chinese Windows:
    GBK, which cannot hold every process name); a console is written in UTF-16 by Python."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    a = _fast(argv) or _argparse().parse_args(argv)
    if a.version:
        print(version())
        return 0
    from py_htop import i18n
    from py_htop.collect import default_collector
    i18n.set_lang(a.lang)
    col = default_collector("fake" if a.fake else a.collector)
    if a.once or a.screen:
        _utf8_out()
        try:
            return _once(col, a) if a.once else _screen(col, a)
        finally:
            col.close()                  # its lookup thread too, before the process ends
    return _interactive(col, a)


def _once(col, a) -> int:
    out = sys.stdout
    snap = col.collect()
    out.write(f"{'PID':>7} {'PPID':>7} {'USER':<12} {'S':1} {'RES MiB':>8}  COMMAND\n")
    for p in sorted(snap.procs, key=lambda p: p.pid):
        out.write(f"{p.pid:>7} {p.ppid:>7} {(p.user or '')[:12]:<12} {p.state[:1]:1} "
                  f"{p.rss / 1048576:>8.1f}  {p.name}\n")
    out.write(f"# {len(snap.procs)} processes, collected in {snap.collect_ms:.1f} ms "
              f"by {snap.collector}\n")
    return 0


def _screen(col, a) -> int:
    """Two frames headless, the second printed: CPU % over at least half a second (two frames
    10 ms apart read noise), users and command lines looked up meanwhile where the collector
    can say when it is done (extras.wait_idle, the OS collectors; not in the frozen protocol)."""
    import time
    from py_htop.app import App
    from py_htop.ops import default_ops
    from py_htop.term.caps import PLAIN
    from py_htop.term.input import ScriptedInput
    cols, rows = (int(v) for v in a.screen.lower().split("x"))
    app = App(col, default_ops(fake=True), ScriptedInput(size=(cols, rows)), None, PLAIN,
              interval=0.0)
    app.state.overlay = a.debug
    t0 = time.monotonic()
    app.step()
    extras = getattr(col, "extras", None)
    if extras is not None and hasattr(extras, "wait_idle"):
        extras.wait_idle(1.0)
    if col.name != "fake":               # the fake's clock is virtual: no need to wait
        time.sleep(max(0.0, 0.5 - (time.monotonic() - t0)))
    app.step()
    sys.stdout.write("\n".join(r.rstrip() for r in app.screen.text()) + "\n")
    return 0


def _interactive(col, a) -> int:
    """The terminal app: term.open() (comp-term) gives the input, the renderer and the caps;
    the App owns renderer.start()/stop(); Terminal.close() restores the rest on every path."""
    from py_htop import term
    from py_htop.app import App
    from py_htop.ops import default_ops
    if not hasattr(term, "open"):
        print("py-htop: this build has no terminal backend yet; try --screen or --once",
              file=sys.stderr)
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("py-htop: needs a terminal (stdin and stdout); try --once or --screen",
              file=sys.stderr)
        return 2
    tm = term.open()
    server = None
    try:
        app = App(col, default_ops(fake=a.fake), tm.input, tm.renderer, tm.caps,
                  interval=max(15 if a.delay is None else a.delay, 1) / 10.0)
        app.load_settings()
        if a.delay is not None:
            app.interval = max(a.delay, 1) / 10.0       # -d wins over the settings file
        app.state.overlay = a.debug
        if a.ipc:
            from py_htop import ipc
            server = ipc.serve(app)
        app.run(server)
    except KeyboardInterrupt:          # Ctrl+C: read() raises it (comp-term); leave quietly
        return 130
    finally:
        if server is not None:
            server.close()
        tm.close()
        col.close()
    return 0
