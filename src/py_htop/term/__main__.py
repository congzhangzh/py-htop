"""Check the terminal by hand or without hands: `python -m py_htop.term [--selftest]`.

By hand: shows what the terminal answered, the caps, and every key and mouse event as the app
will see it, on a screen drawn by the diff renderer (bytes per frame shown). q quits, Ctrl+C
too. --events N: report every event for N seconds (a driver plays the terminal). --selftest: open, draw three frames (full, one cell changed, nothing changed), close,
then print one JSON line (and write it to --out PATH): the caps, the replies, the bytes per frame, and whether the terminal
modes came back as they were (POSIX). The mesh checks run it under a pty.
"""
from __future__ import annotations

import json
import os
import sys
import time

from py_htop import term
from py_htop.term.input import Key, Mouse, Resize
from py_htop.term.screen import Screen, Style
from py_htop.term.text import grapheme_mode

SAMPLES = ["ascii", "浏览器 中文", "日本語のテキスト", "français é", "👨‍👩‍👧 🇯🇵 ❤️ é"]


def _modes() -> object:
    if os.name == "nt":
        return None
    import termios
    a = termios.tcgetattr(sys.stdin.fileno())
    a[3] &= ~getattr(termios, "PENDIN", 0)   # macOS sets it itself on the way back to canonical
    return a


def draw(scr: Screen, t, log: list[str], frames: list[int]) -> None:
    scr.clear()
    hi = Style(fg=0x000000, bg=0x5FAFD7, bold=True)
    scr.put(0, 0, f" py-htop term check  caps: {t.caps.name}".ljust(scr.cols), hi)
    c = t.caps
    scr.put(0, 1, f"truecolor={c.truecolor} sync={c.sync_output} kitty={c.kitty_keyboard} "
                  f"2027={c.grapheme_width} grapheme_mode={grapheme_mode()}")
    scr.put(0, 2, "replies: " + ", ".join(f"{k}={v}" for k, v in t.replies)[:400])
    for i, s in enumerate(SAMPLES):
        x = scr.put(0, 4 + i, "|")
        x = scr.put(x, 4 + i, s, Style(fg=0xFFD75F))
        scr.put(x, 4 + i, "|  <- the bars must line up")
    for i in range(24):
        scr.put(i * 3, 10, "   ", Style(bg=(i * 10) << 16 | (255 - i * 10) << 8 | 128))
    scr.put(0, 12, f"frames {len(frames)}  last bytes {frames[-1] if frames else 0}  "
                   f"size {scr.cols}x{scr.rows}  q quits")
    for i, line in enumerate(log[-(scr.rows - 14):]):
        scr.put(0, 14 + i, line)


def interactive() -> int:
    log: list[str] = []
    frames: list[int] = []
    with term.open() as t:
        cols, rows = t.input.size()
        scr = Screen(cols, rows)
        t.renderer.start()
        try:
            while True:
                draw(scr, t, log, frames)
                frames.append(t.renderer.present(scr))
                for ev in t.input.read(1.0):
                    if isinstance(ev, Resize):
                        scr = Screen(ev.cols, ev.rows)
                    log.append(f"{time.strftime('%H:%M:%S')} {ev!r}")
                    if isinstance(ev, Key) and ev.key == "q" and not (ev.ctrl or ev.alt):
                        return 0
        except KeyboardInterrupt:
            return 130
        finally:
            t.renderer.stop()


def _since_start_ms() -> float | None:
    """Milliseconds since this process was created. Linux: /proc/uptime minus the start time
    in /proc/self/stat (10 ms steps; psutil's create_time() adds a btime rounded to the
    second, up to 1 s off). Elsewhere psutil, whose clock there is precise."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/uptime", encoding="utf-8") as f:
                up = float(f.read().split()[0])
            with open("/proc/self/stat", encoding="utf-8") as f:
                start = int(f.read().rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
            return round((up - start) * 1000, 1)
        import psutil
        return round((time.time() - psutil.Process().create_time()) * 1000, 1)
    except Exception:
        return None


def selftest(out: str | None = None) -> int:
    at_main = _since_start_ms()
    before = _modes()
    t0 = time.perf_counter()
    t = term.open()
    open_ms = (time.perf_counter() - t0) * 1000
    res: dict = {}
    try:
        cols, rows = t.input.size()
        scr = Screen(cols, rows)
        t.renderer.start()
        frames = []
        draw(scr, t, [], [])
        frames.append(t.renderer.present(scr))
        first_frame_ms = (time.perf_counter() - t0) * 1000
        at_frame = _since_start_ms()
        scr.put(0, rows - 1, "x")
        frames.append(t.renderer.present(scr))
        frames.append(t.renderer.present(scr))
        res = {"caps": t.caps.__repr__(), "replies": [[k, str(v)] for k, v in t.replies],
               "size": [cols, rows], "frames_bytes": frames, "open_ms": round(open_ms, 1),
               "first_frame_ms": round(first_frame_ms, 1),
               "process_start_to_main_ms": at_main, "process_start_to_frame_ms": at_frame,
               "grapheme_mode": grapheme_mode()}
    finally:
        t.close()
    res["modes_restored"] = None if before is None else _modes() == before
    line = json.dumps(res, ensure_ascii=False)
    print(line, flush=True)
    if out:                            # a console of its own (Windows bench): nobody reads it
        with open(out, "w", encoding="utf-8") as f:
            f.write(line + "\n")
    return 0


def events(secs: float) -> int:
    """For a driver that plays the terminal: open, draw, print READY, then collect every event
    until q, Ctrl+C or `secs`, each also printed as it comes (EV <repr>); after close, one
    line: EVENTS <json>."""
    before = _modes()
    evs: list[str] = []
    t = term.open()
    try:
        t.renderer.start()
        t.renderer.present(Screen(*t.input.size()))
        sys.stdout.buffer.write(b"READY\r\n")
        sys.stdout.buffer.flush()
        t.renderer.invalidate()
        end = time.monotonic() + secs
        while time.monotonic() < end:
            got = t.input.read(0.05)
            for e in got:                   # each as it comes: a driver waits on its line
                evs.append(repr(e))
                t.renderer.out.write(f"EV {e!r}\r\n".encode("utf-8"))   # the guarded stream
            if got:
                t.renderer.out.flush()
            if any(isinstance(e, Key) and e.key == "q" and not e.ctrl for e in got):
                break
    except KeyboardInterrupt:
        evs.append("KeyboardInterrupt")
    finally:
        t.close()
    import signal
    res = {"events": evs, "caps": repr(t.caps), "modes_restored": None if before is None else _modes() == before,
           "sigint_ignored_after": signal.getsignal(signal.SIGINT) == signal.SIG_IGN}
    print("EVENTS " + json.dumps(res, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--selftest" in a:
        sys.exit(selftest(a[a.index("--out") + 1] if "--out" in a else None))
    if "--events" in a:
        sys.exit(events(float(a[a.index("--events") + 1]) if len(a) > a.index("--events") + 1 else 8.0))
    sys.exit(interactive())
