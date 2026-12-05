# Benchmarks: how py-htop's start, collection and drawing evolve

Every run is kept in [`results/`](results/), one file per run, never overwritten, and gets a
row here, oldest first. The commit is the one measured. A change that touches the start or
the drawing path (term, the view, the collectors' first read) comes with a new run; the row
says what changed and why the numbers moved.

| Bench | What it measures | Run |
|---|---|---|
| [`startup.py`](startup.py) | Process spawn → the first frame on the terminal, warm, median of N: POSIX in a pty this script plays as a modern terminal (it answers the caps query at once), Windows in a console of its own. Also `term.open()` with the query, the imports of an interactive start, a bare `python -c pass` | `uv run python bench/startup.py [--runs 9] [--json] [--label <what changed>]` |
| [`render.py`](render.py) | The diff renderer on the app's own view, 200×50, 1000 fake processes: bytes and present ms for a changed frame (a refresh), an unchanged frame and a full repaint; the view's draw ms | `uv run python bench/render.py [--frames 30] [--json] [--label <what changed>]` |
| [`collect_speed.py`](collect_speed.py) | This OS's own collector against psutil on this machine: cold, steady, our CPU per refresh, µs per process, the lead over psutil, when every user and command line is filled, and a pid-by-pid check against psutil (ppid, user, command line, RSS). `--interval 1` paces it as the app refreshes; `release/bench_gate.py` reads its `--json` line | `uv run python bench/collect_speed.py [--rounds 20] [--interval 1] [--json]` |
| [`win_probe.py`](win_probe.py) | Windows: each extras call alone (OpenProcess, token + SID, command line), the refresh split (the kernel call, meters, parse) | `uv run python bench/win_probe.py` |
| [`linux_probe.py`](linux_probe.py) | Linux: the refresh split (listdir, pread, parse, `Proc()`), GC on and off, a profile | `uv run python bench/linux_probe.py` |
| [`linux_paced.py`](linux_paced.py) | Linux at 1/s: the reuse of unchanged stat lines on and off, how many are reused, and the syscall floor no rewrite (C included) can go under | `uv run python bench/linux_paced.py [rounds]` |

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
| 12-05 04:39 | `9b31d2f` | Linux x86_64 (this box, load ~15) | ui's real screen (comp-ui batch 2: more columns and meters, 8 styles where the old view had 4); the renderer is unchanged since `8a9fe45`, and a replay through `tests/vtsim.py` shows the terminal equal to the screen after every frame. Changed: 1960 cells a refresh (was 1586), ~2.1 B a cell as before; full: +1292 B of text, +1533 B of colour switches (164, was 42) | 4042 B, 1.30 ms | 0 B, 0.04 ms | 7493 B, 1.67 ms | 3.52 ms | [ui-screen](results/render-ui-screen-20261205-0439.json) |
| 12-05 07:38 | `c98606a` + this change | Linux x86_64 (this box) | GPU meters and the GPU% column: the fake collector now has two GPUs, so the 200x50 frame draws two GPU rows and a VRAM row each in columns 3 and 4 of the header, and the GPU% column. Only those cells changed (no GPU: the header is as before, tested) | 4008 B, 1.23 ms | 0 B, 0.03 ms | 7531 B, 1.55 ms | 3.14 ms | [gpu-meters](results/render-gpu-meters-20261205-0738.json) |
| 12-05 07:58 | `edca51c` + this change | Linux x86_64 (this box) | The tabs: a tab bar row above the list (Processes, I/O, Network); the fake collector fills the I/O and nic fields. Only that row changed (the 200x50 list has one row fewer) | see file | 0 B | see file | | [tabs](results/render-tabs-20261205-0758.json) |
| 12-05 08:03 | `0db1ce3` + this change | Linux x86_64 (this box) | The bottom bar's buttons (Z Pause, w Save Info, Y Save View, D Stats) and the GPU cards' title lines: only those cells changed | 3926 B | 0 B | 7809 B | | [keybar-gpu-titles-v2](results/render-keybar-gpu-titles-v2-20261205-0804.json) |
| 12-05 08:43 | `bd9889f` + this change | Linux x86_64 (this box) | The Network tab (sockets) and the Adapters tab: the tab bar has four labels (Processes, I/O, Network, Adapters), so a full repaint is 34 B longer; a refresh (changed frame) and an unchanged frame are as before | 3926 B | 0 B | 7846 B | | [conns-tab](results/render-conns-tab-20261205-0843.json) |
| 12-05 | `28d5a29` + this change | Linux x86_64 (this box) | The bottom bar gets a fifth button, H Threads (a click is the H key; lit while threads are on): a full repaint is 43 B longer; a refresh and an unchanged frame are as before | 3926 B | 0 B | 7889 B | | [conns-threads-button](results/render-conns-threads-button-20261205-0900.json) |

For scale: the full repainter (`FullRenderer`) writes ~12.6 KB for every frame (~11 KB on the first view), changed or not.

CI gates it with `release/render_gate.py` on every OS: the bytes exactly against the newest
`results/render-*.json` (a change to the view or the renderer that moves them comes with a new
run and its row here), an unchanged frame 0 bytes, and the times only relative to a full repaint
on the same runner: a changed frame ≤ 1.2× (0.80–0.88× measured), an unchanged one ≤ 0.25× (~0.03×).

## Collection (`collect_speed.py`, the bench gate's baselines)

Targets (vision v5): one refresh ≤ 30 ms and our own CPU ≤ 2 % at 1/s, ~1000 processes.
`release/bench_gate.py` reads the newest `results/collect-<os>-*.json` for the runner's OS: the
lead over psutil (both measured on the runner) must stay ≥ 30 % of the baseline's, steady ≤ 100 µs
a process, the first collection ≤ 500 ms. Baselines are back to back, as CI runs them.

| When | Commit | Machine | Change | processes | steady | µs/proc | first | psutil | lead | agree with psutil | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 12-05 09:21 | `41afe7a` | Linux x86_64 (this box) | First run of the own collectors | 725 | 6.74 ms | 9.3 | 12.3 ms | 212 ms | 31.4× | 724/724 (RSS 723) | [linux](results/collect-linux-20261205-0921.json) |
| 12-05 09:21 | `41afe7a` | Mac arm64 (M5) | First run | 667 | 1.06 ms | 1.6 | 7.2 ms | 24.0 ms | 22.6× | 667/667 | [macos](results/collect-macos-20261205-0921.json) |
| 12-05 09:21 | `41afe7a` | Windows AMD64 (32 cores) | First run | 345 | 9.89 ms | 28.7 | 15.3 ms | 4.18 s | 423× | 346/346 (cmdline 344, RSS 345) | [windows](results/collect-windows-20261205-0921.json) |

`41afe7a` is the commit measured, before its rebase onto `9a36890` (the collector code is the same).
At the app's pace (`--interval 1`, `0d7db05`): Linux box 16.1 ms for 749, the slow 4-core Linux box
9.8 ms for 233 (42 µs a process: its syscalls alone are 25 µs, `linux_paced.py`), Mac 11.1 ms for
666 (1.27 ms back to back: not explained yet), Windows 11.4 ms for 345; our CPU 0.9 to 1.1 %.
