"""Start to first screen: process spawn -> the first frame on the terminal, warm, N runs, median.

    uv run python bench/startup.py [--runs 9] [--json] [--label <what changed>]

The child is `python -m py_htop.term --selftest`: term.open() with the caps query, the first
present, close. (When the app's interactive start lands, point CHILD at it.)
- POSIX: the child runs in a pty that this script plays as a modern terminal (it answers the
  caps query at once, like ghostty); the times are this script's clock: spawn -> the first
  frame's bytes read from the pty.
- Windows: no pty; the child gets a console of its own (CREATE_NEW_CONSOLE, as a terminal would
  give it); the time is the child's: process creation (psutil, precise there) -> first frame.
One warm-up run first (it compiles the .pyc files), then --runs runs; the median is reported.

    {"commit": "7b13f40", "dirty": false, "os": "linux", "python": "3.14.10", "runs": 9,
     "ms": 41.2, "open_ms": 2.6, "import_ms": 24.8, "python_ms": 16.0, "all_ms": [...]}

ms = spawn -> first frame; open_ms = term.open() incl. the query; import_ms = the imports of
an interactive start (app, view, collectors, ops, the terminal): a child's wall clock minus a bare one;
python_ms = a bare `python -c pass`. With --label the result is kept as
bench/results/startup-<label>-<YYYYMMDD-HHMM>.json (never over an existing file); add its row
to bench/README.md. A CI job compares against the newest recorded run, relatively.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHILD = [sys.executable, "-m", "py_htop.term", "--selftest"]
ANSWER = b"\x1b[?2026;2$y\x1b[?2027;2$y\x1b[?0u\x1bP>|ghostty 1.2.0\x1b\\\x1b[?62;22c"
IMPORTS = "import py_htop.app, py_htop.ui.view, py_htop.collect, py_htop.ops, py_htop.term.tty"
TIMEOUT = 30.0


def _env() -> dict[str, str]:
    env = dict(os.environ, PYTHONUTF8="1", TERM="xterm-256color")
    for k in ("PY_HTOP_CAPS", "PY_HTOP_NO_QUERY", "TERM_PROGRAM", "WT_SESSION", "PYS_WINDOW"):
        env.pop(k, None)
    return env


def run_posix() -> tuple[float, dict]:
    import fcntl
    import pty
    import select
    import struct
    import termios
    t0 = time.perf_counter()
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        os.execvpe(CHILD[0], CHILD, _env())
    got = b""
    t_frame = None
    answered = False
    end = time.perf_counter() + TIMEOUT
    while time.perf_counter() < end:
        r, _, _ = select.select([fd], [], [], 0.5)
        if not r:
            continue
        try:
            c = os.read(fd, 65536)
        except OSError:
            break
        if not c:
            break
        got += c
        if not answered and b"\x1b[c" in got:
            os.write(fd, ANSWER)
            answered = True
        if t_frame is None and b"\x1b[2J" in got:
            t_frame = time.perf_counter()
    os.close(fd)
    os.waitpid(pid, 0)
    m = re.search(rb'\{"caps".*\}', got)
    if t_frame is None or not m:
        raise RuntimeError(f"no frame from the child: {got[-300:]!r}")
    return (t_frame - t0) * 1000, json.loads(m.group(0))


def run_windows() -> tuple[float, dict]:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "res.json"
        p = subprocess.Popen(CHILD + ["--out", str(out)], env=_env(),
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        p.wait(TIMEOUT)
        res = json.loads(out.read_text(encoding="utf-8"))
    if res.get("process_start_to_frame_ms") is None:
        raise RuntimeError(f"no time from the child: {res}")
    return res["process_start_to_frame_ms"], res


def wall_ms(code: str) -> float:
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-c", code], check=True, env=_env())
    return (time.perf_counter() - t0) * 1000


def commit() -> tuple[str, bool]:
    def git(*a: str) -> str:
        r = subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return r.stdout.strip()
    return git("rev-parse", "--short", "HEAD"), bool(git("status", "--porcelain", "--", "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=9)
    ap.add_argument("--json", action="store_true", help="print one JSON line")
    ap.add_argument("--label", help="keep the result under bench/results with this name")
    a = ap.parse_args()
    run = run_windows if os.name == "nt" else run_posix
    run()                                         # warm-up: .pyc files, the OS caches
    ms, opens = [], []
    for _ in range(a.runs):
        t, res = run()
        ms.append(round(t, 1))
        opens.append(res["open_ms"])
    imp = [wall_ms(IMPORTS) for _ in range(a.runs)]
    bare = [wall_ms("pass") for _ in range(a.runs)]
    sha, dirty = commit()
    out = {"commit": sha, "dirty": dirty, "os": sys.platform, "machine": platform.machine(),
           "python": platform.python_version(), "runs": a.runs,
           "ms": round(statistics.median(ms), 1), "open_ms": round(statistics.median(opens), 1),
           "import_ms": round(statistics.median(imp) - statistics.median(bare), 1),
           "python_ms": round(statistics.median(bare), 1), "all_ms": ms}
    line = json.dumps(out)
    if a.json:
        print(line)
    else:
        print(f"spawn -> first frame {out['ms']} ms (median of {a.runs}; open {out['open_ms']} ms, "
              f"imports {out['import_ms']} ms, bare python {out['python_ms']} ms) "
              f"on {out['os']} {out['machine']}, python {out['python']}, {sha}{' dirty' if dirty else ''}")
    if a.label:
        f = HERE / "results" / f"startup-{a.label}-{datetime.now():%Y%m%d-%H%M}.json"
        f.parent.mkdir(exist_ok=True)
        with open(f, "x", encoding="utf-8") as fh:   # never over an existing run
            fh.write(line + "\n")
        print(f"kept: {f.relative_to(HERE.parent)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
