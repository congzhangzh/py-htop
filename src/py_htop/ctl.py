"""py-htop-ctl: drive a running py-htop through its debug IPC channel (`py-htop --ipc`), as
`pys capture` / `pys send` drive a window: read the screen as text, the state, the timings;
send keys. Owner: comp-ops.

    py-htop-ctl screen                  the screen as text
    py-htop-ctl state | timings | hello JSON
    py-htop-ctl keys down down f9       keys: a name, a character, C-x (ctrl) M-x (alt) S-x (shift)
    py-htop-ctl type "firefox"          each character a key
    py-htop-ctl select 1234 space f9    select the row of pid 1234, then the keys, in one step
    py-htop-ctl headless 120x40 [--fake] [--seconds N] [--lang L]
                                        run a py-htop with no terminal, served on its channel
    py-htop-ctl save                    save the screen and the whole table into one dated folder
                                        (screen.txt .ans, processes.json .csv); prints the paths
                                        (screenshot and snapshot do the same)
    py-htop-ctl resize 100x30
    py-htop-ctl list                    this user's channels, the newest first
It talks to the newest py-htop of this user unless --pid or --address says which.
Exit: 0 done, 1 the app answered with an error, 2 no channel / bad use.
"""
from __future__ import annotations

import argparse
import json
import sys


def _out(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1, default=str) + "\n")


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):              # CJK process names on any console code page
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="py-htop-ctl", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pid", type=int, help="the py-htop with this pid")
    ap.add_argument("--address", help="a socket path or pipe name")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("cmd", choices=["screen", "state", "timings", "hello", "keys", "type",
                                    "select", "resize", "list", "save", "screenshot", "snapshot"])
    ap.add_argument("args", nargs="*")
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["headless"]:                    # the server side, from any install form
        from py_htop.ipc.__main__ import main as headless
        rest = args[1:]
        size = [rest.pop(0)] if rest and not rest[0].startswith("-") else []
        return headless(["--headless", *size, *rest] if size else rest)
    a = ap.parse_args(args)
    from py_htop import ipc
    if a.cmd == "list":
        for c in ipc.channels():
            print(f"{c.pid}\t{c.started:.0f}\t{c.address}")
        return 0
    address = a.address
    if not address:
        chans = ipc.channels()
        if a.pid is not None:
            chans = [c for c in chans if c.pid == a.pid]
        if not chans:
            who = f"with pid {a.pid}" if a.pid is not None else "of this user"
            print(f"py-htop-ctl: no py-htop --ipc running {who}", file=sys.stderr)
            return 2
        address = chans[0].address
    if a.cmd == "keys":
        if not a.args:
            print("py-htop-ctl: keys needs at least one key", file=sys.stderr)
            return 2
        req = {"cmd": "keys", "keys": a.args}
    elif a.cmd == "select":
        if not a.args or not a.args[0].isdigit():
            print("py-htop-ctl: select PID [keys...]", file=sys.stderr)
            return 2
        req = {"cmd": "keys", "select": int(a.args[0]), "keys": a.args[1:]}
    elif a.cmd == "type":
        req = {"cmd": "keys", "keys": [ch for ch in " ".join(a.args)]}
    elif a.cmd == "resize":
        try:
            cols, rows = (int(v) for v in a.args[0].lower().split("x"))
        except (IndexError, ValueError):
            print("py-htop-ctl: resize COLSxROWS", file=sys.stderr)
            return 2
        req = {"cmd": "resize", "cols": cols, "rows": rows}
    else:
        req = {"cmd": a.cmd}
    try:
        with ipc.Client(address, timeout=a.timeout) as c:
            got = c.request(req)
    except OSError as e:
        print(f"py-htop-ctl: {address}: {e}", file=sys.stderr)
        return 2
    if "error" in got:
        print(f"py-htop-ctl: {got['error']}", file=sys.stderr)
        return 1
    if a.cmd == "screen":
        sys.stdout.write("\n".join(got.get("rows", [])) + "\n")
    elif a.cmd in ("keys", "type", "select", "resize"):
        pass
    elif a.cmd in ("save", "screenshot", "snapshot"):
        print("\n".join(got.get("paths", [])))
    else:
        _out(got)
    return 0


if __name__ == "__main__":
    sys.exit(main())
