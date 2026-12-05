"""Which processes the list shows, in which order: the filter (F4), the user (u), the sort
(F6, P/M/T/N, I, a click on a header) and the tree (F5/t, folded with - and +)."""
from __future__ import annotations

from py_htop.model import Proc
from py_htop.ui.columns import ALL_BY_KEY, BY_KEY


def matches(p: Proc, text: str) -> bool:
    """A case-insensitive match on the name or the command line (search and filter)."""
    t = text.lower()
    return t in p.name.lower() or t in (p.cmdline or "").lower()


def visible(procs: list[Proc], sort: str, reverse: bool, filter: str = "",
            user: str | None = None, tree: bool = False, folded: set[int] | None = None,
            mem_total: int = 0) -> tuple[list[Proc], dict[int, str]]:
    """The rows to draw, and in tree mode the tree prefix of each pid ("├─ ", "└─+ " …)."""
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
        return sorted(rows, key=key, reverse=reverse), {}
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

    out: list[Proc] = []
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
            for i, c in reversed(list(enumerate(children))):
                stack.append((c, sub, i == len(children) - 1, depth + 1, fold))

    walk(order(roots))
    rest = [p for p in procs if p.pid not in seen]   # a cycle in ppid: shown, never lost
    if rest:
        walk(order(rest))
    return out, prefix
