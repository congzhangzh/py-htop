# py-htop

A plain htop in the terminal, for Linux, macOS and Windows: the process list with its meters,
tree, sort, search and filter, and the process operations (signal or end, end the tree,
priority, suspend and resume, CPU affinity), in English, Chinese, Japanese and French.
Built for modern terminals (Ghostty, Windows Terminal, kitty, WezTerm); older ones get a
plainer screen, never a broken one.

![The process list with its meters; sorted by CPU, then by memory; the tree; a search for a root process, and ending it refused with the reason (another user's process); the debug overlay with what a refresh costs](https://raw.githubusercontent.com/congzhangzh/py-htop/main/docs/demo.v1.gif)

![The same screen in Chinese, Japanese and French](https://raw.githubusercontent.com/congzhangzh/py-htop/main/docs/demo-lang.v1.gif)

(Recorded in a container with a made-up workload: see [The demos](#the-demos).)

On PyPI as `py-htop` (each release also has an all-in-one bundle per platform on its GitHub
release page, with Python inside):

```
uvx py-htop                  # try it without installing
uvx --from py-htop pht       # the same, by its short name
uv tool install py-htop      # install it: gives both commands, py-htop and pht
```

`pht` is only a command of py-htop: `uvx pht` alone would fetch another project of that
name from PyPI.

From a checkout:

```
uv run py-htop --once     # one listing of every process, as text
```

## The demos

The GIFs above are recorded with [vhs](https://github.com/charmbracelet/vhs) from the tapes in
[`docs/`](docs/): `docs/record-demo.sh docs/demo.tape` (and `demo-lang.tape`) builds py-htop
from the checkout, starts a container as user `demo` on host `demo-box` with a made-up workload
([`docs/demo/`](docs/demo/)), and records a shell that runs only inside it. A new take gets a new
version (`demo.v2.gif`) beside the old one. The meters show the recording machine's CPUs,
memory and load: a container reads them from the host.

## Layout

| Folder | What |
|---|---|
| `src/py_htop/collect/` | collectors: one snapshot of every process, one per OS, psutil as the fallback |
| `spike/` | measurements that decided the design (`collect_bench.py`) |
| `release/` | the release's own checks: `smoke.py` on the installed wheel (the bench gate comes with the collectors) |
| `docs/interfaces.md` | the areas and the frozen interfaces between them |
| `tests/` | the suite (`uv run pytest`) |
