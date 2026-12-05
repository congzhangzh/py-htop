"""`python -m py_htop.ipc --headless 120x40 [--fake] [--seconds N]`: a py-htop with no terminal,
driven only through its IPC channel (py-htop-ctl). For the mesh over ssh and the tests; the
interactive `py-htop --ipc` serves the same channel from the real loop."""
from __future__ import annotations

import argparse
import os
import sys
import time


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m py_htop.ipc")
    ap.add_argument("--headless", metavar="COLSxROWS", default="120x40")
    ap.add_argument("--fake", action="store_true", help="fake processes and operations")
    ap.add_argument("--seconds", type=float, default=None, help="stop after this long")
    ap.add_argument("--lang", default=None)
    a = ap.parse_args(argv)
    from py_htop import i18n, ipc
    from py_htop.app import App
    from py_htop.collect import default_collector
    from py_htop.ops import default_ops
    from py_htop.term.caps import PLAIN
    from py_htop.term.input import ScriptedInput
    i18n.set_lang(a.lang)
    cols, rows = (int(v) for v in a.headless.lower().split("x"))
    app = App(default_collector("fake" if a.fake else None), default_ops(fake=a.fake),
              ScriptedInput(size=(cols, rows)), None, PLAIN)
    app.load_settings()
    with ipc.serve(app) as server:
        # its own pid: on Windows a venv's python.exe is a launcher, the pid a parent sees is not it
        print(f"py-htop ipc {os.getpid()} {server.address}", flush=True)
        until = time.monotonic() + a.seconds if a.seconds else None
        ipc.run_headless(app, server, until=until)
    return 0


if __name__ == "__main__":
    sys.exit(main())
