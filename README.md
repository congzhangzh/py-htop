# py-htop

A plain htop in the terminal, for Linux, macOS and Windows: the process list with its meters,
tree, sort, search and filter, and the process operations (signal or end, end the tree,
priority, suspend and resume, CPU affinity), in English, Chinese, Japanese and French.
Built for modern terminals (Ghostty, Windows Terminal, kitty, WezTerm); older ones get a
plainer screen, never a broken one.

Not released yet. From a checkout:

```
uv run py-htop --once     # one listing of every process, as text
```

## Layout

| Folder | What |
|---|---|
| `src/py_htop/collect/` | collectors: one snapshot of every process, one per OS, psutil as the fallback |
| `spike/` | measurements that decided the design (`collect_bench.py`) |
| `release/` | the release's own checks: `smoke.py` on the installed wheel (the bench gate comes with the collectors) |
| `docs/interfaces.md` | the areas and the frozen interfaces between them |
| `tests/` | the suite (`uv run pytest`) |
