"""Keys and mouse, htop's bindings, by mode: the list, the search and filter lines, the menus
(sort F6, signal F9/k, user u, affinity a) and the help (F1).

Every operation goes through app.ops and every refusal reaches the footer (app.report), so
nothing fails silently.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from py_htop.i18n import t
from py_htop.term.input import Key, Mouse
from py_htop.ui import listing
from py_htop.ui.columns import ALL_BY_KEY, COLUMNS, IO_COLUMNS

if TYPE_CHECKING:
    from py_htop.app import App

MENUS = ("sort", "signal", "user", "affinity")
_CTRL_KEYS = {"n", "p", "b", "f", "a", "e"}   # the Ctrl keys we bind (Emacs keys, as htop);
                                              # others are ignored


def hscroll_step() -> int:
    """htop's CRT_scrollHAmount: 20 cells on the Linux console (TERM=linux), else 5."""
    return 20 if os.environ.get("TERM") == "linux" else 5


def handle(app: "App", ev: Key | Mouse) -> None:
    if isinstance(ev, Mouse):
        _mouse(app, ev)
        return
    if ev.ctrl and ev.key not in _CTRL_KEYS:
        return                 # Ctrl+<key> we don't bind is not <key> (ConPTY sends a Ctrl+Space)
    st = app.state
    if st.mode == "help":
        st.mode = "list"
        return
    st.message = ""
    if st.mode in ("search", "filter"):
        _line(app, ev)
    elif st.mode in MENUS:
        _menu(app, ev)
    else:
        _list(app, ev)


# -- helpers ---------------------------------------------------------------------------------
def _sel(app: "App"):
    st = app.state
    return app.visible[st.selected] if 0 <= st.selected < len(app.visible) else None


def _targets(app: "App") -> list[int]:
    """The tagged processes, else the selected one (htop); a socket row acts on its owner, and one with
    no known owner on nothing."""
    sel = _sel(app)
    return sorted(app.state.tagged) or ([sel.pid] if sel is not None and sel.pid is not None else [])


def _no_owner(app: "App", force: bool = False) -> bool:
    """On the Network tab a selected socket with no known owner refuses an operation, with the reason in
    the footer (and nothing is sent). True when it did."""
    st, sel = app.state, _sel(app)
    if st.tab == "conns" and sel is not None and sel.pid is None and (force or not st.tagged):
        from py_htop.ui.view import conn_reason
        st.message = t("msg.conn_nopid", why=conn_reason(app))
        return True
    return False


def _move(app: "App", to: int) -> None:
    st = app.state
    if st.tab == "network":
        n = len(app.snap.system.nics) if app.snap else 0
        st.net_selected = max(0, min(to, n - 1))
        return
    st.selected = max(0, min(to, len(app.visible) - 1))
    st.follow = None                      # moving ends F's follow, as htop


def _page(app: "App") -> int:
    return max(app.layout.get("list_rows", app.screen.rows - 6), 1)


def _printable(ev: Key) -> str:
    if ev.ctrl or ev.alt:
        return ""
    if ev.key == "space":
        return " "
    return ev.key if len(ev.key) == 1 and ev.key.isprintable() else ""


TAB_ORDER = ("processes", "io", "conns", "network")     # labels: Processes, I/O, Network, Adapters
# keys that make no sense on the sockets' list: the tree, threads, folding, follow, the user, CPU/MEM/TIME sorts
_NOT_CONNS = {"H", "f5", "t", "F", "-", "+", "=", "*", "u", "P", "M", "T"}
# keys that act on the process list: ignored on the Adapters tab, with a note in the footer
_PROCESS_KEYS = {"space", "H", "U", "f3", "/", "f4", "\\", "f5", "t", "F", "-", "+", "=", "*", "f6",
                 "<", ">", ".", "P", "M", "T", "N", "I", "u", "f7", "]", "f8", "[", "f9", "k", "a"}


def _go_tab(app: "App", tab: str) -> None:
    st = app.state
    if tab != st.tab:
        st.tab = tab
        st.follow = None
        st.hscroll = 0
        if (tab == "conns" or tab == "processes" and st.threads) and not st.paused:
            app._collect()                 # the sockets / the threads were not read on the other tabs


def _sort_names(st) -> tuple[str, str]:
    """The State fields holding the current list tab's sort column and direction."""
    if st.tab == "conns":
        return "conn_sort", "conn_reverse"
    return ("io_sort", "io_reverse") if st.tab == "io" else ("sort", "reverse")


def _set_sort(app: "App", key: str, toggle: bool = False) -> None:
    st = app.state
    sk, rv = _sort_names(st)
    if toggle and getattr(st, sk) == key:
        setattr(st, rv, not getattr(st, rv))
    else:
        setattr(st, sk, key)
        setattr(st, rv, ALL_BY_KEY[key].numeric)


def _open_menu(app: "App", mode: str) -> None:
    st = app.state
    if mode == "sort":
        from py_htop.ui.view import active
        app.menu_items = [c.key for c in (IO_COLUMNS if st.tab == "io" else
                                          active(st, app.snap) if st.tab == "conns" else COLUMNS)]
        cur = getattr(st, _sort_names(st)[0])
        st.menu = app.menu_items.index(cur) if cur in app.menu_items else 0
    elif mode == "signal":
        if _no_owner(app) or not _targets(app):
            return
        app.menu_targets = _targets(app)  # fixed now: the list may move before Enter
        app.menu_items = list(app.ops.signals())
        st.menu = 0
    elif mode == "user":
        users = sorted({p.user for p in (app.snap.procs if app.snap else []) if p.user is not None})
        app.menu_items = [None, *users]
        st.menu = app.menu_items.index(st.user) if st.user in app.menu_items else 0
    elif mode == "affinity":
        sel = _sel(app)
        if sel is None or _no_owner(app):
            return
        if sel.pid is None:
            return
        got = app.ops.get_affinity(sel.pid)
        if not isinstance(got, list):     # a Result: why we may not read it
            app.report([got])
            return
        n = len(app.snap.system.cpu_pct) if app.snap and app.snap.system.cpu_pct else 0
        n = max(n, max(got, default=-1) + 1, 1)
        app.affinity = [i in got for i in range(n)]
        app.menu_targets = _targets(app)
        app.menu_items = list(range(n))
        st.menu = 0
    st.mode = mode


def _nice(app: "App", delta: int) -> None:
    if _no_owner(app):
        return
    procs = {p.pid: p for p in (app.snap.procs if app.snap else [])}
    results = []
    for pid in _targets(app):
        p = procs.get(pid)
        if p is None:
            from py_htop.ops import Reason, Result
            results.append(Result(pid, False, Reason.GONE))
            continue
        results.append(app.ops.set_nice(pid, max(-20, min(19, p.nice + delta))))
    app.report(results)


def _search_from(app: "App", start: int) -> None:
    """Select the first match of the search at or after row `start`, wrapping around."""
    st, vis = app.state, app.visible
    if not st.search or not vis:
        return
    n = len(vis)
    for i in range(n):
        j = (start + i) % n
        if not isinstance(vis[j], listing.ThreadRow) and listing.matches(vis[j], st.search):
            _move(app, j)
            return
    st.message = t("msg.no_match", text=st.search)


def _fold(app: "App", how: str) -> None:
    st, sel = app.state, _sel(app)
    if not st.tree:
        return
    if how == "*":                        # all folded <-> none
        if st.folded:
            st.folded.clear()
        else:
            parents = {p.ppid for p in (app.snap.procs if app.snap else [])}
            st.folded = {p.pid for p in app.visible if p.pid in parents}
    elif sel is not None:
        if how == "-":
            st.folded.add(sel.pid)
        else:
            st.folded.discard(sel.pid)


def _save_files(app: "App") -> None:
    """w and W: one dated folder with the screen and the whole process table."""
    from py_htop.ui import shots
    try:
        app.state.message = shots.message(shots.save(app))
    except (OSError, ValueError) as e:
        app.state.message = t("msg.save_failed", detail=str(e))


def _save_settings(app: "App") -> None:
    from py_htop.ui import settings
    try:
        app.state.message = t("msg.settings_saved", path=settings.save(app))
    except (OSError, ValueError) as e:
        app.state.message = t("msg.save_failed", detail=str(e))


# -- modes -----------------------------------------------------------------------------------
def _list(app: "App", ev: Key) -> None:
    st, k = app.state, ev.key
    net = st.tab == "network"
    here = st.net_selected if net else st.selected
    if k == "tab":
        _go_tab(app, TAB_ORDER[(TAB_ORDER.index(st.tab) + (-1 if ev.shift else 1)) % len(TAB_ORDER)])
    elif st.tab == "conns" and not ev.ctrl and k in _NOT_CONNS:
        st.message = t("msg.not_here_conns")
    elif net and not ev.ctrl and k in _PROCESS_KEYS:
        st.message = t("msg.not_here")
    elif k in ("q", "f10") and not ev.ctrl:
        st.quit = True
    elif k == "down" or (k == "n" and ev.ctrl):
        _move(app, here + 1)
    elif k == "up" or (k == "p" and ev.ctrl):
        _move(app, here - 1)
    elif k == "left" or (k == "b" and ev.ctrl):        # htop: scroll sideways, the whole row
        st.hscroll = max(st.hscroll - hscroll_step(), 0)
    elif k == "right" or (k == "f" and ev.ctrl):       # htop: no right end (past it, blank)
        st.hscroll += hscroll_step()
    elif (k == "a" and ev.ctrl) or k == "^":
        st.hscroll = 0
    elif (k == "e" and ev.ctrl) or k == "$":           # the selected row's end at the right edge
        from py_htop.ui.view import selected_cells
        st.hscroll = max(selected_cells(app) - app.screen.cols, 0)
    elif ev.ctrl:
        pass                                           # n p above; never read as a letter
    elif k == "pgdn":
        _move(app, here + _page(app))
    elif k == "pgup":
        _move(app, here - _page(app))
    elif k == "home":
        _move(app, 0)
    elif k == "end":
        _move(app, (len(app.snap.system.nics) if net and app.snap else len(app.visible)) - 1)
    elif k == "space":
        sel = _sel(app)
        if sel is not None and sel.pid is None:
            _no_owner(app, True)
        elif sel:
            st.tagged ^= {sel.pid}
            _move(app, st.selected + 1)
    elif k == "U":
        st.tagged.clear()
    elif k in ("f3", "/"):
        st.mode, st.search = "search", ""
    elif k in ("f4", "\\"):
        st.mode = "filter"
    elif k in ("f5", "t"):
        st.tree = not st.tree
    elif k == "H":
        if st.tab != "processes":
            st.message = t("msg.threads_tab")
        else:
            st.threads = not st.threads
            if st.threads and not st.paused:
                app._collect()             # read the threads now, not at the next refresh
    elif k == "F":
        sel = _sel(app)
        st.follow = None if st.follow is not None or sel is None else sel.pid
    elif k in ("-", "+", "=", "*"):
        _fold(app, "+" if k == "=" else k)
    elif k in ("f6", "<", ">", "."):
        _open_menu(app, "sort")
    elif k in ("P", "M", "T", "N"):
        if st.tab == "io" and k != "N":
            st.message = t("msg.not_here")       # CPU%, MEM% and TIME+ are not on this tab
        else:
            _set_sort(app, {"P": "cpu", "M": "mem", "T": "time", "N": "cpid" if st.tab == "conns" else "pid"}[k])
            if k == "N":
                setattr(st, _sort_names(st)[1], False)
    elif k == "I":
        rv = _sort_names(st)[1]
        setattr(st, rv, not getattr(st, rv))
    elif k == "u":
        _open_menu(app, "user")
    elif k in ("f7", "]"):
        _nice(app, -1)
    elif k in ("f8", "["):
        _nice(app, +1)
    elif k in ("f9", "k"):
        _open_menu(app, "signal")
    elif k == "a":
        _open_menu(app, "affinity")
    elif k in ("f1", "h", "?"):
        st.mode = "help"
    elif k in ("D", "f12"):
        st.overlay = not st.overlay
    elif k == "Z":                         # htop 3: freeze the list and the meters
        st.paused = not st.paused
        if not st.paused:
            app._collect()                 # resume with a fresh collection at once
    elif k in ("w", "W"):
        _save_files(app)
    elif k == "Y":
        _save_settings(app)
    elif k == "esc":
        pass                               # clears the message (above), as htop


def _line(app: "App", ev: Key) -> None:
    """The search (F3) and filter (F4) lines at the bottom."""
    st, k = app.state, ev.key
    search = st.mode == "search"
    ch = _printable(ev)
    if ch:
        if search:
            st.search += ch
            _search_from(app, st.selected)
        else:
                st.filter += ch
    elif k == "backspace":
        if search:
            st.search = st.search[:-1]
        else:
            st.filter = st.filter[:-1]
    elif k == "enter":
        st.mode = "list"
    elif k == "esc":
        if not search:
            st.filter = ""
        st.mode = "list"
    elif k == "f3" and search:
        _search_from(app, st.selected + 1)
    elif k in ("up", "down", "pgup", "pgdn", "home", "end"):
        st.mode = "list"                   # moving leaves the line, as htop
        _list(app, ev)
    elif k == "f10":
        st.mode = "list"


def _menu(app: "App", ev: Key) -> None:
    st, k, n = app.state, ev.key, len(app.menu_items)
    if k == "up":
        st.menu = max(st.menu - 1, 0)
    elif k == "down":
        st.menu = min(st.menu + 1, n - 1)
    elif k in ("pgup", "home"):
        st.menu = 0 if k == "home" else max(st.menu - _page(app), 0)
    elif k in ("pgdn", "end"):
        st.menu = n - 1 if k == "end" else min(st.menu + _page(app), n - 1)
    elif k == "space" and st.mode == "affinity":
        app.affinity[st.menu] = not app.affinity[st.menu]
    elif k == "enter":
        _choose(app)
    elif k in ("esc", "q", "f10"):
        st.mode = "list"
    elif st.mode == "signal" and k.isdigit() and not ev.ctrl:
        # htop: type the signal's number to jump to it
        for i, sig in enumerate(app.menu_items):
            if str(sig.number) == k:
                st.menu = i
                break


def _choose(app: "App") -> None:
    st = app.state
    mode, st.mode = st.mode, "list"
    if not app.menu_items:
        return
    item = app.menu_items[max(0, min(st.menu, len(app.menu_items) - 1))]
    if mode == "sort":
        _set_sort(app, item)
    elif mode == "user":
        st.user = item
    elif mode == "signal":
        results = []
        for pid in app.menu_targets:
            if item.key == "win.end_tree":
                results.extend(app.ops.end_tree(pid))
            else:
                results.append(app.ops.send(pid, item))
        app.report(results)
    elif mode == "affinity":
        cpus = [i for i, on in enumerate(app.affinity) if on]
        if not cpus:
            st.message, st.mode = t("msg.affinity_none"), "affinity"
            return
        app.report([app.ops.set_affinity(pid, cpus) for pid in app.menu_targets])


# -- mouse -----------------------------------------------------------------------------------
def _mouse(app: "App", ev: Mouse) -> None:
    st, lay = app.state, app.layout
    if st.mode == "help":
        if ev.kind == "press":
            st.mode = "list"
        return
    if ev.kind in ("wheel_up", "wheel_down"):
        step = 3 if ev.kind == "wheel_down" else -3
        if st.mode in MENUS:
            st.menu = max(0, min(st.menu + step, len(app.menu_items) - 1))
        else:
            _move(app, (st.net_selected if st.tab == "network" else st.selected) + step)
        return
    if ev.kind != "press" or ev.button != 0:
        return
    st.message = ""
    for x0, x1, send in lay.get("fkeys", []):           # the F-key bar
        if ev.y == lay.get("fkeys_y", app.screen.rows - 1) and x0 <= ev.x < x1:
            handle(app, Key(send))
            return
    for x0, x1, y, send in lay.get("kbtn", []):         # our own keys, the same way
        if ev.y == y and x0 <= ev.x < x1:
            handle(app, Key(send))
            return
    if ev.y == lay.get("tab_y") and st.mode not in MENUS:      # a tab's label
        for x0, x1, tab in lay.get("tabs", []):
            if x0 <= ev.x < x1:
                _go_tab(app, tab)
                return
    if st.mode in MENUS and "menu" in lay:
        mx, my, mw, first = lay["menu"]
        if mx <= ev.x < mx + mw:
            i = first + ev.y - my
            if ev.y >= my and 0 <= i < len(app.menu_items):
                st.menu = i
                if st.mode == "affinity":
                    app.affinity[i] = not app.affinity[i]
                else:
                    _choose(app)
            return
        st.mode = "list"                                  # a click beside the menu closes it
    if ev.y == lay.get("head_y"):                         # a header: sort by it
        for x0, x1, key in lay.get("cols", []):
            if x0 <= ev.x < x1:
                _set_sort(app, key, toggle=True)
                return
        return
    y0, rows = lay.get("list_y"), lay.get("list_rows", 0)
    if y0 is not None and y0 <= ev.y < y0 + rows:
        if st.tab == "network":
            i = st.net_top + ev.y - y0
            if i < (len(app.snap.system.nics) if app.snap else 0):
                _move(app, i)
            return
        i = st.top + ev.y - y0
        if i < len(app.visible):
            _move(app, i)
