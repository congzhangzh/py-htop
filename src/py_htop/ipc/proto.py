"""The IPC protocol: one JSON object per line each way (debug.py's docstring is the contract).

Requests and answers:
  {"cmd": "hello"}                         -> {"pid", "version", "frames", "cols", "rows", "cpus"}
                                              cpus: the cores in the last snapshot (null before)
                                              version: null before the first frame (it costs
                                              ~60 ms of importlib.metadata: never in a start)
  {"cmd": "screen"}                        -> {"rows": [...]}          (the screen as text)
  {"cmd": "state"}                         -> App.state_dict() + "menu_targets" (whom an open
                                              menu acts on; [] when none is open)
  {"cmd": "timings"}                       -> Timings.as_dict()
  {"cmd": "keys", "keys": [{"key": "down"}, {"key": "d", "ctrl": true}, "C-d", ...]}
                                           -> {"ok": true, "n": <keys handled>}
  {"cmd": "keys", "select": <pid>, "keys": [...]}  first selects that process's row, then the
                                           keys, in the same poll: no refresh can move the
                                           row between (F9 on exactly that pid). Not shown:
                                           {"error"} and no key handled.
  {"cmd": "save"}                          -> {"paths": [...]}  what `w` / `W` write: one dated folder
                                           with screen.txt, screen.ans, processes.json, processes.csv
                                           (ui/shots.py). "screenshot" and "snapshot" are aliases.
  {"cmd": "resize", "cols": 120, "rows": 40} -> {"ok": true}
Anything wrong -> {"error": "<what>"}; the app never stops for a bad request.
`screen` and `state` asked after `keys` or `resize` wait for the next frame drawn, so a client
reads what its keys did (read-after-write), at most FRESH_WAIT seconds.
"""
from __future__ import annotations

import json
from typing import Any

from py_htop.term.input import Key, Resize

FRESH_WAIT = 2.0                  # seconds a screen/state waits for the frame after keys
MAX_LINE = 1 << 20                # a request longer than this is refused

_MODS = {"C": "ctrl", "M": "alt", "A": "alt", "S": "shift"}


def parse_key(k: Any) -> Key:
    """A Key from its fields ({"key": "d", "ctrl": true}) or from a short form: "down", "q",
    "C-d" (ctrl), "M-x" (alt), "S-tab" (shift), "C-M-x". A typed space is "space"."""
    if isinstance(k, dict):
        name = k.get("key")
        if not isinstance(name, str) or not name:
            raise ValueError(f"a key needs a name: {k!r}")
        return Key(name, bool(k.get("ctrl")), bool(k.get("alt")), bool(k.get("shift")))
    if not isinstance(k, str) or not k:
        raise ValueError(f"not a key: {k!r}")
    mods = {"ctrl": False, "alt": False, "shift": False}
    while len(k) > 2 and k[1] == "-" and k[0] in _MODS:
        mods[_MODS[k[0]]] = True
        k = k[2:]
    if k == " ":
        k = "space"
    return Key(k, **mods)


def key_fields(k: Key) -> dict:
    d: dict[str, Any] = {"key": k.key}
    for m in ("ctrl", "alt", "shift"):
        if getattr(k, m):
            d[m] = True
    return d


def encode(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":")).encode(
        "utf-8") + b"\n"


def decode(line: bytes) -> Any:
    return json.loads(line.decode("utf-8"))


class Answerer:
    """Answers requests against an App, on the app's own thread (from Server.poll)."""

    def __init__(self, app) -> None:
        self.app = app
        self.fresh_after: int | None = None     # the frame count a reader must wait for
        self._version: str | None = None        # py_htop.version(), once, after frame 1

    def ready(self, req: Any, waited: float) -> bool:
        """False while a screen/state must wait for the frame after the last keys."""
        if not isinstance(req, dict) or req.get("cmd") not in ("screen", "state") \
                or self.fresh_after is None:
            return True
        return self.app.timings.frames >= self.fresh_after or waited >= FRESH_WAIT

    def answer(self, req: Any) -> dict:
        try:
            return self._answer(req)
        except Exception as e:                       # never let a request stop the app
            return {"error": f"{type(e).__name__}: {e}"}

    def _answer(self, req: Any) -> dict:
        if not isinstance(req, dict):
            return {"error": "a request is a JSON object"}
        app, cmd = self.app, req.get("cmd")
        if cmd == "hello":
            import os
            frames = app.timings.frames
            if self._version is None and frames >= 1:
                from py_htop import version     # importlib.metadata: ~60 ms cold, so only
                self._version = version()       # once the start (the first frame) is over
            snap = app.snap
            return {"pid": os.getpid(), "version": self._version, "frames": frames,
                    "cols": app.screen.cols, "rows": app.screen.rows,
                    "cpus": len(snap.system.cpu_pct) if snap is not None else None}
        if cmd == "screen":
            return {"rows": [r.rstrip() for r in app.screen.text()]}
        if cmd == "state":
            d = app.state_dict()
            if "menu_targets" not in d and hasattr(app, "menu_targets"):
                # whom an open menu acts on (fixed when it opened; the selected row may move)
                d["menu_targets"] = sorted(app.menu_targets) if d.get("mode") not in (
                    None, "list") else []
            return d
        if cmd == "timings":
            return app.timings.as_dict()
        if cmd == "keys":
            keys = req.get("keys")
            if not isinstance(keys, list):
                return {"error": "keys: a list of keys"}
            evs = [parse_key(k) for k in keys]       # all parsed before any is handled
            if "select" in req:
                pid = req["select"]
                if not isinstance(pid, int) or isinstance(pid, bool):
                    return {"error": "select: a pid"}
                rows = [i for i, p in enumerate(app.visible) if p.pid == pid]
                if not rows:
                    return {"error": f"select: pid {pid} is not in the list"}
                app.state.selected = rows[0]
            for ev in evs:
                app.handle(ev)
            self.fresh_after = app.timings.frames + 1
            return {"ok": True, "n": len(evs)}
        if cmd in ("save", "screenshot", "snapshot"):
            from py_htop.ui import shots
            try:
                return {"paths": shots.save(app)}
            except (OSError, ValueError) as e:
                return {"error": f"{cmd}: {e}"}
        if cmd == "resize":
            cols, rows = int(req.get("cols", 0)), int(req.get("rows", 0))
            if not (1 <= cols <= 1000 and 1 <= rows <= 1000):
                return {"error": "resize: cols and rows in 1..1000"}
            app.handle(Resize(cols, rows))
            self.fresh_after = app.timings.frames + 1
            return {"ok": True}
        return {"error": f"unknown cmd: {cmd!r}"}
