import os
import subprocess
import sys

from py_htop import main
from py_htop.collect import default_collector


def test_collect_finds_ourselves():
    procs = default_collector().collect()
    me = [p for p in procs if p.pid == os.getpid()]
    assert me, "our own process is missing"
    assert me[0].rss > 0
    assert len(procs) > 1


def test_once_prints_a_listing(capsys):
    assert main(["--once"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[0] == "PID"
    assert "processes, collected in" in out


def test_version_runs_as_a_module():
    r = subprocess.run([sys.executable, "-m", "py_htop", "--version"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("py-htop ")
