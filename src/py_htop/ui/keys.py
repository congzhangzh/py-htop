"""Keys and mouse, htop's bindings. A first set over the frozen interfaces; comp-ui owns it."""
from __future__ import annotations

from typing import TYPE_CHECKING

from py_htop.term.input import Key, Mouse

if TYPE_CHECKING:
    from py_htop.app import App


def handle(app: "App", ev: Key | Mouse) -> None:
    st = app.state
    st.message = ""
    if isinstance(ev, Mouse):
        if ev.kind == "wheel_down":
            st.selected += 3
        elif ev.kind == "wheel_up":
            st.selected = max(0, st.selected - 3)
        return
    k = ev.key
    sel = app.visible[st.selected] if app.visible and st.selected < len(app.visible) else None
    targets = sorted(st.tagged) or ([sel.pid] if sel else [])
    if k in ("q", "f10"):
        st.quit = True
    elif k == "down":
        st.selected += 1
    elif k == "up":
        st.selected = max(0, st.selected - 1)
    elif k == "pgdn":
        st.selected += app.screen.rows - 6
    elif k == "pgup":
        st.selected = max(0, st.selected - (app.screen.rows - 6))
    elif k == "home":
        st.selected = 0
    elif k == "end":
        st.selected = max(len(app.visible) - 1, 0)
    elif k == "space" and sel:
        st.tagged ^= {sel.pid}
    elif k in ("P", "M", "T", "N"):
        st.sort = {"P": "cpu", "M": "mem", "T": "time", "N": "pid"}[k]
        st.reverse = k != "N"
    elif k == "I":
        st.reverse = not st.reverse
    elif k in ("t", "f5"):
        st.tree = not st.tree
    elif k == "f7":
        app.report([app.ops.set_nice(p, -1) for p in targets])
    elif k == "f8":
        app.report([app.ops.set_nice(p, 1) for p in targets])
    elif k in ("k", "f9"):
        term = app.ops.signals()[0]
        app.report([app.ops.send(p, term) for p in targets])
    elif k in ("D", "f12") or (k == "d" and ev.ctrl):
        st.overlay = not st.overlay
