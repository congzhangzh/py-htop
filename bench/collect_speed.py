#!/usr/bin/env python3
"""What one refresh's collection costs, this OS's own collector against psutil, on this machine.

Usage: python bench/collect_speed.py [--rounds 20] [--collector NAME] [--json] [--no-check]

Reported per collector (the last line with --json is what release/bench_gate.py reads):
  cold_ms      the first collect() (every process new; the extras' inline budget spent)
  wall_ms      the median of the next rounds (steady state)
  cpu_ms       our own CPU per collection (the rounds' total / rounds: Windows' process clock
               ticks in 15.6 ms steps, so a per-round median would read 0)
  us_per_proc  wall_ms / n, in microseconds: what 1000 processes cost, in ms
  n, denied    processes seen; processes whose numbers the OS refused us
  extras_ms    from the first collect() until every user and command line was looked up
               (on the background thread); extras_inline / extras_background: how many where
And `lead` = psutil's wall_ms / the own collector's, both measured here, back to back.
--interval 1.0 paces the own collector's rounds as the app does (a sleeping process's line is
reused, so back to back flatters Linux); psutil always runs back to back.
`check` compares the own collector with psutil, pid by pid (ppid, user, command line, RSS
within 25 %): how many of the pids both saw agree; a mismatch is kept as its pid, field and two
lengths only, never the text (the --json line is committed as a baseline: no user names, command
lines or paths in it).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

# the gate times the process table; the GPU part (optional, and on its own budget: its numbers are in
# the commit that added it) would only add what a runner's GPU happens to be
os.environ.setdefault("PY_HTOP_NO_GPU", "1")

from py_htop.collect import default_collector, own_name  # noqa: E402


def bench(col, rounds: int, interval: float = 0.0) -> dict:
    t = time.perf_counter()
    snap = col.collect()
    cold = (time.perf_counter() - t) * 1000
    ex = getattr(col, "extras", None)
    extras_ms = None
    if ex is not None:
        ex.wait_idle(60.0)
        extras_ms = round((time.perf_counter() - t) * 1000, 2)
    walls = []
    c0 = time.process_time()
    for _ in range(rounds):
        if interval:
            time.sleep(interval)   # paced as the app refreshes: more processes changed since
        t = time.perf_counter()
        snap = col.collect()
        walls.append((time.perf_counter() - t) * 1000)
    cpu = (time.process_time() - c0) * 1000 / rounds   # with --interval: sleep costs no CPU
    wall = statistics.median(walls)
    n = len(snap.procs)
    out = {"cold_ms": round(cold, 2), "wall_ms": round(wall, 3), "wall_min_ms": round(min(walls), 3),
           "cpu_ms": round(cpu, 3), "n": n, "us_per_proc": round(wall * 1000 / max(n, 1), 2),
           "denied": sum(p.denied for p in snap.procs),
           "pending": sum(p.user is None or p.cmdline is None for p in snap.procs)}
    if ex is not None:
        out.update(extras_ms=extras_ms, extras_inline=ex.inline, extras_background=ex.background)
    return out, snap


def check(own, ref) -> dict:
    """pid by pid against psutil, for the pids both saw with the same start time (±1 s).

    Its result is committed (bench/results): it holds counts, and for up to 8 mismatches only
    {pid, field, own_len, psutil_len}, never a user name, a command line or a path (one held
    a Windows laptop's installed app paths once, and history had to be rewritten)."""
    r = {p.pid: p for p in ref.procs}
    both = agree_ppid = agree_user = agree_cmd = agree_rss = 0
    bad: list[dict] = []
    import psutil
    for p in own.procs:
        q = r.get(p.pid)
        if q is None or abs(p.start_time - q.start_time) > 1.0:
            continue
        both += 1
        agree_ppid += p.ppid == q.ppid
        ru = (q.user or "").split("\\")[-1]
        if p.user == ru or (p.user == "?" and not ru):
            agree_user += 1
        elif len(bad) < 8:
            bad.append({"pid": p.pid, "field": "user", "own_len": len(p.user or ""),
                        "psutil_len": len(ru)})
        try:
            rc = " ".join(psutil.Process(p.pid).cmdline())
        except Exception:
            rc = ""
        if (p.cmdline or "").replace('"', "").split() == rc.replace('"', "").split() or (
                not rc and not p.cmdline):
            agree_cmd += 1
        elif len(bad) < 8:
            bad.append({"pid": p.pid, "field": "cmdline", "own_len": len(p.cmdline or ""),
                        "psutil_len": len(rc)})
        if p.denied or q.denied or abs(p.rss - q.rss) <= 0.25 * max(q.rss, 1) + 65536:
            agree_rss += 1
    return {"both": both, "ppid": agree_ppid, "user": agree_user, "cmdline": agree_cmd,
            "rss": agree_rss, "examples": bad}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--collector", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-check", action="store_true")
    ap.add_argument("--interval", type=float, default=0.0,
                    help="seconds between the own collector's rounds (the app's: 1.0); 0 = back to back")
    ap.add_argument("--kw", action="append", default=[], metavar="NAME=INT",
                    help="a keyword for the own collector, e.g. keep_open=0 (Linux)")
    a = ap.parse_args()
    import psutil
    res = {"host_os": platform.platform(), "machine": platform.machine(),
           "python": platform.python_version(), "cpus": os.cpu_count(),
           "psutil_version": psutil.__version__, "rounds": a.rounds,
           "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "commit": os.environ.get("SOURCE_COMMIT", "")}
    t = time.perf_counter()
    if a.kw:
        import importlib
        from py_htop.collect import _registry
        mod, cls = _registry()[a.collector or own_name()].split(":")
        kw = {k: int(v) for k, v in (x.split("=", 1) for x in a.kw)}
        own = getattr(importlib.import_module(mod), cls)(**kw)
        res["own_kw"] = kw
    else:
        own = default_collector(a.collector or own_name())
    res["own_init_ms"] = round((time.perf_counter() - t) * 1000, 2)
    res["own_name"] = own.name
    res["interval"] = a.interval
    res["own"], own_snap = bench(own, a.rounds, a.interval)
    ps = default_collector("psutil")
    res["psutil"], ps_snap = bench(ps, max(3, a.rounds // 4))
    res["lead"] = round(res["psutil"]["wall_ms"] / max(res["own"]["wall_ms"], 1e-6), 1)
    if not a.no_check:
        if getattr(own, "extras", None) is not None:   # the processes born during the rounds:
            own.collect()                              # their extras too, before comparing
            own.extras.wait_idle(30.0)
        own_snap = own.collect()
        res["check"] = check(own_snap, ps_snap)
    own.close()
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        for k, v in res.items():
            print(f"{k:>16}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
