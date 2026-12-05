# py-htop: the areas and the interfaces between them

The areas meet only at the interfaces below, so each component developer works in its own
worktree at the same time. **Frozen** means: add a field with a default or a new method with
a fallback if you must; renaming, removing or changing a meaning needs the RM, who tells
every area at once. Each area's tests run headless (no terminal) on every OS.

| Area | Owner | Modules | Gives | Takes |
|---|---|---|---|---|
| collect | comp-collect | `model.py`, `collect/` | `Collector.collect() -> Snapshot`; `rates()` | the OS |
| term | comp-term | `term/` (caps, text, screen, render, input) | `Caps`, `width()/fit()`, `Screen`, `Renderer`, `InputSource` events | the terminal |
| ui | comp-ui | `app.py`, `ui/`, `i18n.py` | the app: views, keys, languages, overlay drawing | everything above, through its interface only |
| ops | comp-ops | `ops.py`, `debug.py` (IPC), `ctl.py` | `Ops` (with `Result` + `Reason`), the IPC channel, `py-htop-ctl` | the OS; `App.step()`, `App.screen`, `App.state_dict()`, `Timings` |

## The contracts

- **model** (`model.py`): `Proc`, `SystemInfo`, `Snapshot`. `Proc.user` and `Proc.cmdline` may be `None`
  (not looked up yet); `Proc.denied` marks numbers the OS refused us (macOS: other users' processes).
- **collect**: one batch read of the kernel's table per refresh. The spike (`spike/collect_bench.py`, v2):
  Linux lean `/proc` 7.6 ms for 624 processes, a slow 4-core Linux box 9.3 ms for 234, macOS sysctl + proc_pidinfo
  1.0 ms for 662, Windows `NtQuerySystemInformation` 6.3 ms for 343, against psutil's 30 ms to 8.8 s.
  Per-process extras (user, command line) are never in the refresh's path: cached by
  `(pid, start time)`, looked up off the refresh (on Windows through psutil they cost ~15 ms each).
  GPU data is optional (`collect/gpu.py`): `SystemInfo.gpus` (a `Gpu` per GPU: name, vendor, util %, memory; empty
  when there is none) and `Proc.gpu_pct` (None = unknown; macOS has none per process). A missing GPU, driver,
  library or permission gives nothing, never an error; `PY_HTOP_NO_GPU=1` turns it off.
  Sockets are optional data too (`collect/conns.py`): `SystemInfo.conns` (a `Conn` per socket: protocol, both ends,
  state, owner pid or None, bytes in/out or None) is read only while the collector's `want_conns` is True (the app sets
  it while the Network tab is shown); otherwise nothing runs. `conns_why` says what is missing ("root": an owner needs
  root, "own": only this user's processes, "none": the OS gave nothing), `conns_bytes_why` why the bytes are None.
  `rates(prev, cur)` fills CPU %; collectors don't. `fake` is the stand-in (`--fake`, `PY_HTOP_FAKE_N`).
- **ops**: every operation returns `Result(pid, ok, reason, detail)`, never raises on a refusal;
  `Reason` values are i18n keys (`ops.*`). `FakeOps` refuses pids divisible by 7 as another user's.
- **term**: `Screen.put(x, y, text, style)` measures by cells (a wide character takes two, one that
  doesn't fit becomes a space); `Screen.text()` is the screen as text. `Renderer.present(screen)`
  returns the bytes written. `Caps` names what may be used: 24-bit colour, synchronized output (2026),
  SGR mouse (1006), kitty keyboard, grapheme width (2027), OSC 8; a terminal without them gets a
  plainer screen, never a broken one. Input is `Key`, `Mouse`, `Resize`; `ScriptedInput` for tests and IPC.
  `term.open() -> Terminal(.input, .renderer, .caps, .close())` (also a tuple and a context manager) opens the
  real terminal; the App owns `renderer.start()/stop()` (both idempotent); Ctrl+C arrives as `KeyboardInterrupt`,
  which `main()` catches. `python -m py_htop.term` is the by-hand check on a real terminal.
- **i18n**: `t(key, **kw)`, `set_lang()`, `detect()`; English is the source, a missing key falls back.
- **debug**: `Timings` (collect, draw, present ms; bytes; frames; own CPU; collector; caps). The IPC
  protocol is in `debug.py`'s docstring: JSON lines, `screen`, `state`, `timings`, `keys`.
- **app**: `App(collector, ops, input, renderer, caps).step()` runs one frame headless;
  `py-htop --screen 120x40 [--fake]` prints it, which is how the smoke test and the mesh checks read it.

## Performance targets (vision v5) and what the spike says

| Target | Spike | Hard? |
|---|---|---|
| Start to first screen ≤ 300 ms | today's headless frame: 0.55 s through `uv run` on Linux (includes uv) | 🔎 needs measuring without uv; on Windows only if user/cmdline are lazy |
| Own CPU ≤ 2 % at 1/s, ~1000 procs | collection 0.1 % (Mac) to ~4 % (slow 4-core Linux, extrapolated) | ⚠️ hard on slow Linux boxes (40 µs a process on a slow 4-core one) |
| One refresh ≤ 30 ms, ~1000 procs | collection 1.5 to 40 ms extrapolated | ⚠️ the slow 4-core Linux box is over budget on collection alone; others fine |
| Only changed cells written | FullRenderer repaints all | comp-term's diff renderer |
