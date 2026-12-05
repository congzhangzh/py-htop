#!/usr/bin/env python3
"""The integrated check for "ready to test": a real py-htop (the real collector and the real
operations), headless, driven only through its IPC channel by py-htop-ctl, as the mesh drives
one over ssh. On Linux, macOS and Windows alike; any Python 3 runs it (it imports no py_htop).

Usage: release/mesh_check.py [py-htop command...]   (default: py-htop from PATH)
  e.g. `python -m py_htop`, `.venv/bin/py-htop`, `bundle/bin/py-htop`, `py-htop.exe`; the
  py-htop-ctl beside it (or `-m py_htop.ctl`) runs the server (`py-htop-ctl headless`) and
  every check.
Checks: the collector sees every logical CPU (os.cpu_count() here) and the screen has a meter
for each (labelled bars `17[`, or the compact rows `0-63[`); the screen has the header and
>= 10 process rows; P / M / N re-sort (the state says
so, and N's rows go up by PID); a tagged row survives a refresh; F9 on a child this script
started ends it; F9 on a process it may not touch (PID 1 on POSIX, not run as root; the
System process, PID 4, on Windows) puts the reason in the footer and the app goes on;
the timings show collect and draw ms; q ends it and its channel is gone.
Safety: F9 opens htop's signal menu, whose targets are fixed when it opens; it is only ever
opened with `select <pid>` in the same request (the row cannot move in between) and only
while nothing is tagged, and Enter is pressed only when the state shows that menu open on
that pid alone (the IPC's menu_targets): so the signal reaches exactly the pid named. The
default (the menu's first) is TERM on POSIX and End on Windows, checked by the exit code.
Output: one JSON line of results. Exit 0 = every check passed, 1 = not.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

WIN = sys.platform == "win32"
ENV = dict(os.environ, PYTHONUTF8="1", PY_HTOP_LANG="en")
T0 = time.monotonic()
checks: dict[str, dict] = {}


class Stop(Exception):
    """A check failed that later ones depend on."""


def check(name: str, ok: bool, detail: str = "", fatal: bool = False) -> bool:
    checks[name] = {"ok": bool(ok), "detail": detail[:500]}
    if not ok and fatal:
        raise Stop(name)
    return bool(ok)


def ctl_command(argv: list[str]) -> list[str]:
    """py-htop-ctl for this py-htop command."""
    if "-m" in argv and argv[argv.index("-m") + 1:][:1] == ["py_htop"]:
        i = argv.index("-m")
        return [*argv[:i], "-m", "py_htop.ctl"]
    exe = shutil.which(argv[0] if argv else "py-htop")
    if not exe:
        sys.exit(f"mesh_check: no {argv[0] if argv else 'py-htop'} found")
    d = os.path.dirname(exe)
    ext = ".exe" if exe.lower().endswith(".exe") else ""
    ctl = shutil.which("py-htop-ctl" + ext, path=d) or shutil.which("py-htop-ctl", path=d)
    if not ctl:
        sys.exit(f"mesh_check: no py-htop-ctl beside {exe}")
    return [ctl]


CTL: list[str] = []                                  # set by main(): importable for tests
SERVER_PID = 0
# A CPU label stands alone: the line start, a `]` or two spaces before it, never a word: "NVIDIA RTX 5070["
# (a GPU row labelled by its card name) is not core 5070, nor is "GPU0[".
_RANGE = re.compile(r"(?:^|\]|\s\s|^\s)\s*(\d+)-(\d+)\[")
_ONE = re.compile(r"(?:^|\]|\s\s|^\s)\s*(\d+)\[")


def meter_cores(rows: list[str]) -> list[int]:
    """The core numbers the CPU meters show, above the process header: `17[` is one core,
    `0-63[` (the compact form) cores 0 to 63; `GPU0[` is a GPU meter, not a core. Sorted, repeats kept (so a double shows)."""
    head = next((i for i, r in enumerate(rows) if "PID" in r and "Command" in r), len(rows))
    cores: list[int] = []
    for r in rows[:head]:
        for a, b in _RANGE.findall(r):
            cores.extend(range(int(a), int(b) + 1))
        cores.extend(int(n) for n in _ONE.findall(_RANGE.sub("", r)))
    return sorted(cores)


def ctl(*args: str, timeout: float = 60) -> tuple[int, str, str]:
    r = subprocess.run([*CTL, "--pid", str(SERVER_PID), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV, timeout=timeout)
    return r.returncode, r.stdout, r.stderr.strip()


def ctl_json(*args: str) -> dict:
    rc, out, err = ctl(*args)
    if rc:
        raise Stop(f"ctl {' '.join(args)}: rc {rc}: {err}")
    return json.loads(out)


def ctl_ok(*args: str) -> str:
    rc, out, err = ctl(*args)
    return "" if rc == 0 else f"rc {rc}: {err}"


def process_rows(rows: list[str]) -> list[int]:
    """The PIDs of the process rows, in screen order (the rows below the header)."""
    head = next((i for i, r in enumerate(rows) if "PID" in r and "Command" in r), None)
    if head is None:
        return []
    out = []
    for r in rows[head + 1:]:
        first = r.split()[:1]
        if first and first[0].isdigit():
            out.append(int(first[0]))
    return out


def screen() -> list[str]:
    rc, out, err = ctl("screen")
    if rc:
        raise Stop(f"ctl screen: rc {rc}: {err}")
    return out.splitlines()


def tagged() -> list[int]:
    return ctl_json("state").get("tagged", [])


def f9_enter(pid: int) -> str:
    """F9 on exactly pid: open the signal menu on its row (one request), check the state shows
    that menu, that row, nothing tagged; then Enter sends the menu's first signal. '' = sent."""
    if tagged():
        return "something is tagged: F9 would reach it"
    err = ctl_ok("select", str(pid), "f9")
    if err:
        return f"select {pid} f9: {err}"
    st = ctl_json("state")
    # menu_targets, not selected_pid: the menu's targets are fixed when it opens, while a
    # refresh may move the selected row to a neighbour meanwhile
    if st.get("mode") != "signal" or st.get("menu_targets") != [pid] or st.get("tagged"):
        ctl_ok("keys", "esc")
        return (f"no signal menu on {pid}: mode {st.get('mode')!r}, "
                f"targets {st.get('menu_targets')}, tagged {st.get('tagged')}")
    if st.get("menu", 0) != 0:
        ctl_ok("keys", "home")                    # the first signal: TERM / End
    return ctl_ok("keys", "enter")


def main() -> int:
    global SERVER_PID, CTL
    CTL = ctl_command(sys.argv[1:])
    base_py = getattr(sys, "_base_executable", None) or sys.executable  # not a venv launcher
    child = subprocess.Popen([base_py, "-c", "import time\nwhile True: time.sleep(0.5)"])
    server = subprocess.Popen([*CTL, "headless", "120x40", "--lang", "en", "--seconds", "300"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              encoding="utf-8", errors="replace", env=ENV)
    address, version = "", ""
    try:
        # -- the server is up, on a channel of its own ---------------------------------------
        box: dict = {}
        t = threading.Thread(target=lambda: box.update(line=server.stdout.readline()),
                             daemon=True)
        t.start()
        t.join(60)
        line = box.get("line", "")
        check("starts", line.startswith("py-htop ipc "),
              line.strip() or (server.stderr.read() if server.poll() is not None else "no line"),
              fatal=True)
        _, _, spid, address = line.strip().split(" ", 3)
        SERVER_PID = int(spid)
        hello = ctl_json("hello")                    # answered even while a frame is slow
        version = hello.get("version", "")
        check("hello", hello.get("pid") == SERVER_PID, json.dumps(hello))
        t_up, end = time.monotonic(), time.monotonic() + 90
        while hello.get("frames", 0) < 1 and time.monotonic() < end:
            time.sleep(0.25)
            hello = ctl_json("hello")
        check("first frame", hello.get("frames", 0) >= 1,
              f"{time.monotonic() - t_up:.1f} s after the channel opened", fatal=True)
        version = ctl_json("hello").get("version") or ""   # known once the first frame is drawn

        # -- wait for the child to be in the list (the first collections) ---------------------
        end, err = time.monotonic() + 30, ""
        while time.monotonic() < end:
            err = ctl_ok("select", str(child.pid))
            if not err:
                break
            time.sleep(0.3)
        check("child listed", not err, err or f"pid {child.pid}", fatal=True)

        # -- every CPU: the collector sees them, the screen has a meter for each ---------------
        n = os.cpu_count() or 0
        cpus = ctl_json("hello").get("cpus")
        cores = meter_cores(screen())
        check("cpu meters", n > 0 and cpus == n and cores == list(range(n)),
              f"os.cpu_count() {n}; the collector {cpus}; the screen's meters {len(cores)}: "
              f"{cores[:3]}...{cores[-3:]}")

        # -- the screen --------------------------------------------------------------------
        rows = screen()
        pids = process_rows(rows)
        check("screen", any("PID" in r and "Command" in r for r in rows) and len(pids) >= 10,
              f"{len(rows)} rows, {len(pids)} process rows")

        # -- sorting -----------------------------------------------------------------------
        got = {}
        for key in ("P", "M", "N"):
            err = ctl_ok("keys", key)
            st = ctl_json("state")
            got[key] = (st.get("sort"), st.get("reverse"), err)
        pids = process_rows(screen())
        sorted_ok = (got["P"][0] == "cpu" and got["M"][0] == "mem" and got["N"][0] == "pid"
                     and got["N"][1] is False and pids == sorted(pids) and len(pids) >= 10)
        check("sort P M N", sorted_ok, f"{got}; N rows {pids[:5]}...")

        # -- a tag survives a refresh --------------------------------------------------------
        check("nothing tagged", tagged() == [], fatal=True)
        err = ctl_ok("select", str(child.pid), "space")
        first = tagged()
        f0 = ctl_json("timings").get("frames", 0)
        t1, end = time.monotonic(), time.monotonic() + 60
        f1 = f0                                      # a refresh: >= 1.5 s (the interval is 1 s)
        while time.monotonic() < end and (f1 < f0 + 2 or time.monotonic() - t1 < 1.5):
            time.sleep(0.25)                         # and two frames (a Windows frame: ~4 s)
            f1 = ctl_json("timings").get("frames", 0)
        after = tagged()
        check("tag survives refresh", first == after == [child.pid] and f1 > f0,
              f"{err} tagged {first} -> {after}, frames {f0} -> {f1}")
        ctl_ok("select", str(child.pid), "space")    # untag (Space also moves down a row)
        check("untagged", tagged() == [], fatal=True)

        # -- F9 on our own child ends it -----------------------------------------------------
        err = f9_enter(child.pid)
        try:
            code = child.wait(15)
            ended = True
        except subprocess.TimeoutExpired:
            code, ended = None, False
        msg = ctl_json("state").get("message", "")
        default_sig = code == (1 if WIN else -15)    # End's exit code 1 / killed by SIGTERM
        check("F9 ends own child", not err and ended and not msg and default_sig,
              f"{err} exit {code} (want {'1: End' if WIN else '-15: TERM'}); footer {msg!r}")

        # -- F9 on a process it may not touch: the reason, and the app goes on ----------------
        target = 4 if WIN else 1
        if not WIN and os.geteuid() == 0:
            check("F9 refused with reason", True, "skipped: running as root, PID 1 would be hit")
        else:
            check("nothing tagged before refusal", tagged() == [], fatal=True)
            err = f9_enter(target)
            st = ctl_json("state")
            msg = st.get("message", "")
            rows = screen()
            alive = ctl_json("hello").get("pid") == SERVER_PID
            check("F9 refused with reason",
                  not err and bool(msg) and any(msg[:40] in r for r in rows) and alive
                  and "Error" not in msg and "Traceback" not in msg,
                  f"{err} pid {target}: footer {msg!r}")

        # -- timings -----------------------------------------------------------------------
        tim = ctl_json("timings")
        check("timings", tim.get("collect_ms", 0) > 0 and tim.get("draw_ms", 0) > 0
              and tim.get("frames", 0) > 0,
              f"collect {tim.get('collect_ms', 0):.1f} ms, draw {tim.get('draw_ms', 0):.2f} ms, "
              f"{tim.get('frames')} frames, {tim.get('collector')}")

        # -- q ends it, the channel goes with it ---------------------------------------------
        err = ctl_ok("keys", "esc", "q")             # Esc: q only closes an open menu
        try:
            rc = server.wait(30)
        except subprocess.TimeoutExpired:
            rc = None
        rc2, _, err2 = ctl("hello")
        gone = rc2 == 2 and (WIN or not os.path.exists(address))
        check("q exits, channel gone", not err and rc == 0 and gone,
              f"{err} exit {rc}; hello after: rc {rc2} {err2}")
    except Stop as e:
        checks.setdefault("stopped", {"ok": False, "detail": str(e)[:500]})
    except Exception as e:                           # report it, as a check, in the one line
        checks["stopped"] = {"ok": False, "detail": f"{type(e).__name__}: {e}"[:500]}
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        if server.poll() is None:
            if SERVER_PID:
                try:
                    ctl("keys", "esc", "q", timeout=15)
                except Exception:
                    pass
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    ok = bool(checks) and all(c["ok"] for c in checks.values())
    print(json.dumps({"ok": ok, "os": sys.platform, "version": version, "pid": SERVER_PID,
                      "seconds": round(time.monotonic() - T0, 1), "checks": checks},
                     ensure_ascii=True))         # ASCII: the same bytes in any console code page
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
