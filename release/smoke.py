#!/usr/bin/env python3
"""Smoke-test an installed py-htop (the release's wheel, not the checkout), on Linux, macOS and
Windows alike, with no terminal: the version, one listing of the real processes, and one
headless frame of the real collector and of the fake one.

Usage: release/smoke.py [py-htop command...]   (default: py-htop from PATH)
Exit 0 = ok, 1 = failed.
"""
import os, shutil, subprocess, sys

exe = shutil.which(sys.argv[1] if len(sys.argv) > 1 else "py-htop")
if not exe:
    sys.exit(f"smoke: no {sys.argv[1] if len(sys.argv) > 1 else 'py-htop'} found")
cmd = [exe, *sys.argv[2:]]
env = dict(os.environ, PYTHONUTF8="1", PY_HTOP_LANG="en")


def run(*args: str) -> str:
    r = subprocess.run([*cmd, *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=60)
    if r.returncode:
        sys.exit(f"smoke: {' '.join(args)} exited {r.returncode}: {r.stderr.strip()[-500:]}")
    return r.stdout


v = run("--version")
assert v.startswith("py-htop "), v
once = run("--once").splitlines()
assert once[0].split()[0] == "PID" and "processes, collected in" in once[-1], once[-1:]
assert str(os.getpid()) in "\n".join(once) or len(once) > 3
real = run("--screen", "120x40").splitlines()
assert any("PID" in r and "Command" in r for r in real), real[:8]
fake = run("--screen", "100x30", "--fake", "--lang", "zh").splitlines()
assert any("命令" in r for r in fake), fake[:8]
if len(cmd) == 1:  # an installed tool or a bundle: the short command sits beside py-htop
    pht = shutil.which("pht", path=os.path.dirname(exe))
    assert pht, f"smoke: pht is missing beside {exe}"
    r = subprocess.run([pht, "--version"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=60)
    assert r.returncode == 0 and r.stdout == v, (r.returncode, r.stdout, r.stderr)
print(f"smoke ok: {v.strip()}; {once[-1].lstrip('# ')}")
