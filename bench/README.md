# Benchmarks: how py-htop's start and drawing evolve

Every run is kept in [`results/`](results/), one file per run, never overwritten, and gets a
row here, oldest first. The commit is the one measured. A change that touches the start or
the drawing path (term, the view, the collectors' first read) comes with a new run; the row
says what changed and why the numbers moved.

| Bench | What it measures | Run |
|---|---|---|
| [`startup.py`](startup.py) | Process spawn → the first frame on the terminal, warm, median of N: POSIX in a pty this script plays as a modern terminal (it answers the caps query at once), Windows in a console of its own. Also `term.open()` with the query, the imports of an interactive start, a bare `python -c pass` | `uv run python bench/startup.py [--runs 9] [--json] [--label <what changed>]` |
| [`render.py`](render.py) | The diff renderer on the app's own view, 200×50, 1000 fake processes: bytes and present ms for a changed frame (a refresh), an unchanged frame and a full repaint; the view's draw ms | `uv run python bench/render.py [--frames 30] [--json] [--label <what changed>]` |

**Bytes are exact**: the fake collector runs on a virtual clock, so one commit writes the same
bytes on every machine (3400 / 0 / 4847 on Linux, the Mac and Windows at `8a9fe45`); they move
only when the view or the renderer changes. **Times are the machine's**, and this box's swing
with its load: compare times on one machine, not across machines.

## Start to first screen (`startup.py`)

Target (vision v5): ≤ 300 ms, warm. The interactive start isn't wired yet, so the child is
`python -m py_htop.term --selftest` (open with the query, the first frame, close).

| When | Commit | Machine | Change | spawn → first frame | open() | imports | bare python | Result |
|---|---|---|---|---|---|---|---|---|
| 12-05 04:19 | `8a9fe45` | Linux x86_64 (this box, load ~9) | First run | 53.9 ms | 3.1 ms | 44.4 ms | 17.1 ms | [first](results/startup-first-20261205-0419.json) |

Same commit, on the mesh (not kept as files; `~/scratch` of comp-term): Mac arm64 23.0 ms (open
0.7), Windows AMD64 199.0 ms (open 23.9, of which ~20 ms is the first `ctypes` import; the
query itself is ~2 ms), the slow 4-core Linux box 126.5 ms. A cold first start compiles the
`.pyc` files and is outside the target (Mac 226 ms, Windows 283 ms).

## Drawing (`render.py`)

| When | Commit | Machine | Change | changed frame | unchanged | full repaint | draw | Result |
|---|---|---|---|---|---|---|---|---|
| 12-05 04:19 | `8a9fe45` | Linux x86_64 (this box, load ~9) | First run: the diff renderer, styles interned | 3400 B, 1.69 ms | 0 B, 0.06 ms | 4847 B, 2.12 ms | 4.75 ms | [first](results/render-first-20261205-0419.json) |

For scale: the full repainter (`FullRenderer`) writes ~11 KB for every frame, changed or not.
