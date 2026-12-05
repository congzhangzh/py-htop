"""Which processes the list shows, in which order: the filter (F4), the user (u), the sort
(F6, P/M/T/N, I, a click on a header) and the tree (F5/t, folded with - and +)."""
from __future__ import annotations

from py_htop.model import Conn, Proc, Thread
from py_htop.ui.columns import ALL_BY_KEY, BY_KEY, CONN_BY_KEY, endpoint


class ThreadRow:
    """A thread's row under its process (H). It stands in the visible list where a Proc does, so
    the selection and the mouse treat it alike; its `pid` is its PROCESS's: tag, nice, signal and
    affinity act on the process, never on the thread id."""
    __slots__ = ("proc", "thread", "prefix")

    def __init__(self, proc: Proc, thread: Thread, prefix: str):
        self.proc, self.thread, self.prefix = proc, thread, prefix

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def name(self) -> str:
        return self.thread.name

    cmdline = None
    denied = False
    user = None


def thread_rows(p: Proc, prefix: str) -> list[ThreadRow]:
    return [ThreadRow(p, th, prefix) for th in p.thread_list or ()]


class ConnRow:
    """A socket's row (the Network tab). It stands in the visible list where a Proc does: its `pid` is
    its owner's (None: not known, and an operation on it is refused with the reason)."""
    __slots__ = ("conn", "name")

    def __init__(self, conn: Conn, name: str):
        self.conn, self.name = conn, name

    @property
    def pid(self) -> int | None:
        return self.conn.pid

    cmdline = None
    denied = False
    user = None


def conn_text(r: ConnRow) -> str:
    """What search and filter look at: protocol, both endpoints, state, pid, process name."""
    c = r.conn
    return " ".join((c.proto, endpoint(c.laddr, c.lport, 99), endpoint(c.raddr, c.rport, 99), c.state,
                     "" if c.pid is None else str(c.pid), r.name)).lower()


def conn_rows(conns: list[Conn], procs: list[Proc], sort: str, reverse: bool,
              filter: str = "") -> list[ConnRow]:
    """The sockets to draw: each with its owner's name, filtered (a port matches either end), sorted
    (ties by local port, then address, so equal rows do not swap between frames)."""
    names = {p.pid: p.name for p in procs}
    rows = [ConnRow(c, names.get(c.pid, "") if c.pid is not None else "") for c in conns]
    if filter:
        f = filter.lower()
        rows = [r for r in rows if f in conn_text(r)]
    col = CONN_BY_KEY.get(sort, CONN_BY_KEY["local"])
    rows.sort(key=lambda r: (r.conn.proto, r.conn.lport, r.conn.laddr, r.conn.rport, r.conn.raddr))
    rows.sort(key=lambda r: col.sort(r, 0), reverse=reverse)
    return rows


def matches(p: Proc, text: str) -> bool:
    """A case-insensitive match on the name or the command line (search and filter)."""
    t = text.lower()
    if isinstance(p, ConnRow):
        return t in conn_text(p)
    return t in p.name.lower() or t in (p.cmdline or "").lower()


def visible(procs: list[Proc], sort: str, reverse: bool, filter: str = "",
            user: str | None = None, tree: bool = False, folded: set[int] | None = None,
            mem_total: int = 0, threads: bool = False) -> tuple[list, dict[int, str]]:
    """The rows to draw, and in tree mode the tree prefix of each pid ("├─ ", "└─+ " …). threads:
    each process that has them is followed by a ThreadRow per thread (indented under it; none under
    a folded one)."""
    if filter:
        procs = [p for p in procs if matches(p, filter)]
    if user is not None:
        procs = [p for p in procs if p.user == user]
    col = ALL_BY_KEY.get(sort, BY_KEY["cpu"])

    def key(p: Proc) -> object:
        return col.sort(p, mem_total)

    if not tree:
        # ties by pid ascending, as htop, so equal rows don't swap between frames
        rows = sorted(procs, key=lambda p: p.pid)
        rows = sorted(rows, key=key, reverse=reverse)
        if threads:
            with_threads: list = []
            for p in rows:
                with_threads.append(p)
                if p.thread_list:
                    with_threads.extend(thread_rows(p, "  "))
            rows = with_threads
        return rows, {}
    folded = folded or set()
    by_pid = {p.pid: p for p in procs}
    kids: dict[int, list[Proc]] = {}
    roots: list[Proc] = []
    for p in procs:
        if p.ppid != p.pid and p.ppid in by_pid:
            kids.setdefault(p.ppid, []).append(p)
        else:
            roots.append(p)

    def order(ps: list[Proc]) -> list[Proc]:
        return sorted(sorted(ps, key=lambda p: p.pid), key=key, reverse=reverse)

    out: list = []
    prefix: dict[int, str] = {}
    seen: set[int] = set()

    def walk(start: list[Proc]) -> None:
        # iterative, so a deep tree never hits the recursion limit
        # (proc, lead, last child?, depth, hidden under a folded branch?)
        stack: list[tuple[Proc, str, bool, int, bool]] = [
            (p, "", i == len(start) - 1, 0, False) for i, p in enumerate(start)][::-1]
        while stack:
            p, lead, last, depth, hidden = stack.pop()
            if p.pid in seen:
                continue
            seen.add(p.pid)                 # hidden ones too, so they never come back as roots
            children = order(kids.get(p.pid, []))
            fold = hidden or p.pid in folded
            if not hidden:
                mark = "+" if children and p.pid in folded else "─"
                if depth == 0:
                    prefix[p.pid] = "+ " if mark == "+" else ""
                else:
                    prefix[p.pid] = lead + ("└" if last else "├") + mark + " "
                out.append(p)
            sub = lead + ("   " if last else "│  ") if depth else ""
            if threads and not fold and p.thread_list:      # under the process, before its children
                out.extend(thread_rows(p, sub + ("│  " if children else "   ")))
            for i, c in reversed(list(enumerate(children))):
                stack.append((c, sub, i == len(children) - 1, depth + 1, fold))

    walk(order(roots))
    rest = [p for p in procs if p.pid not in seen]   # a cycle in ppid: shown, never lost
    if rest:
        walk(order(rest))
    return out, prefix
