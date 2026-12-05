"""comp-term: widths, the screen, the escape parser, the diff renderer, the caps from replies,
and (POSIX) the real terminal under a pty."""
import io
import json
import os
import random
import re
import subprocess
import sys
import time

import pytest

from py_htop.term import text
from py_htop.term.caps import MODERN, PLAIN as PLAIN_CAPS, Caps
from py_htop.term.input import Key, Mouse, VTParser
from py_htop.term.render import DiffRenderer, FullRenderer, _c256, sgr
from py_htop.term.screen import PLAIN, WIDE_TAIL, Screen, Style
from py_htop.term.text import cluster_width, fit, graphemes, width
from py_htop.term.tty import TermInput, caps_from_replies
from vtsim import VTSim

FAMILY = "\U0001F468‍\U0001F469‍\U0001F467"
FLAG_JP = "\U0001F1EF\U0001F1F5"
HEART = "❤️"
E_ACUTE = "é"


@pytest.fixture(autouse=True)
def grapheme_mode():
    text.set_grapheme_mode(True)
    yield
    text.set_grapheme_mode(True)


# -- widths --------------------------------------------------------------------------------
def test_graphemes():
    assert graphemes(f"a{FAMILY}b") == ["a", FAMILY, "b"]
    assert graphemes(FLAG_JP + FLAG_JP + "\U0001F1EF") == [FLAG_JP, FLAG_JP, "\U0001F1EF"]
    assert graphemes(f"{HEART}{E_ACUTE}x") == [HEART, E_ACUTE, "x"]
    assert graphemes("\U0001F44D\U0001F3FD!") == ["\U0001F44D\U0001F3FD", "!"]   # skin tone
    assert graphemes("\r\nx") == ["\r\n", "x"]
    assert graphemes("각") == ["각"]             # jamo: one syllable
    assert graphemes("a‍b") == ["a‍", "b"]                              # ZWJ joins only emoji


def test_widths_grapheme_mode():
    assert width(FAMILY) == 2 and width(FLAG_JP) == 2 and width(HEART) == 2
    assert width(E_ACUTE) == 1 and width("浏览器") == 6 and width("abc") == 3
    assert width("a\tb") == 2                          # controls take no cell
    assert width(fit(f"{FAMILY}{FAMILY}x", 3)) == 3     # the second would straddle: a space
    assert fit(f"x{FAMILY}", 4, ">") == f" x{FAMILY}"


def test_widths_legacy_mode():
    text.set_grapheme_mode(False)
    assert width(FAMILY) == 6 and width(HEART) == 1 and width(E_ACUTE) == 1
    assert graphemes(FAMILY) == ["\U0001F468\u200d", "\U0001F469\u200d", "\U0001F467"]
    s = Screen(8, 1)
    assert s.put(0, 0, FAMILY) == 6 and s.chars[0][5] == WIDE_TAIL


# -- the screen ----------------------------------------------------------------------------
def test_screen_clusters_and_marks():
    s = Screen(8, 1)
    assert s.put(0, 0, f"a{FAMILY}{E_ACUTE}") == 4
    assert s.chars[0][:4] == ["a", FAMILY, WIDE_TAIL, E_ACUTE]
    s.put(4, 0, "́x\x07")                         # a lone mark rides on the cell before
    assert s.chars[0][3] == E_ACUTE + "́" and s.chars[0][4] == "x"


def test_screen_repairs_half_wide():
    s = Screen(6, 1)
    s.put(0, 0, "中文中")
    s.put(1, 0, "x")                                  # over the tail of 中: the head goes
    assert s.chars[0][:3] == [" ", "x", "文"]
    s = Screen(6, 1)
    s.put(0, 0, "中文")
    s.put(2, 0, "ab")                                 # exactly over 文
    assert s.chars[0][:4] == ["中", WIDE_TAIL, "a", "b"]
    s.put(3, 0, "中")
    assert s.chars[0][:5] == ["中", WIDE_TAIL, "a", "中", WIDE_TAIL]


def test_screen_ascii_fast_path():
    s = Screen(5, 2)
    assert s.put(3, 0, "abcdef") == 5 and s.text()[0] == "   ab"
    assert s.put(0, 1, "abcde") == 5 and s.put(-2, 1, "xyz") == 1
    assert s.text()[1] == "zbcde"


# -- the parser ----------------------------------------------------------------------------
def parse(*chunks: str, flush: bool = True):
    p = VTParser()
    out = []
    for c in chunks:
        out += p.feed(c)
    if flush:
        out += p.flush()
    return out, p


def test_parser_keys():
    ev, _ = parse("q N \r\t\x7f\x03\x1b[A\x1b[1;5B\x1bOP\x1b[15~\x1b[24;2~\x1b[3~\x1b[H\x1b[Z")
    assert ev == [Key("q"), Key("space"), Key("N"), Key("space"), Key("enter"), Key("tab"),
                  Key("backspace"), Key("c", ctrl=True), Key("up"), Key("down", ctrl=True),
                  Key("f1"), Key("f5"), Key("f12", shift=True), Key("delete"), Key("home"),
                  Key("tab", shift=True)]


def test_parser_alt_esc_and_split():
    ev, p = parse("\x1bx", flush=False)
    assert ev == [Key("x", alt=True)]
    ev, p = parse("\x1b", flush=False)
    assert ev == [] and p.pending()                   # waits for the Esc timeout
    assert p.flush() == [Key("esc")]
    ev, _ = parse("\x1b[", "1;3", "D中")              # a sequence split across reads
    assert ev == [Key("left", alt=True), Key("中")]


def test_parser_mouse_kitty_paste_replies():
    ev, p = parse("\x1b[<0;10;5M\x1b[<0;10;5m\x1b[<65;1;1M\x1b[<2;3;4M"
                  "\x1b[99;5u\x1b[27u\x1b[110;2u\x1b[57441u"
                  "\x1b[200~rm -rf /\x1b[A\x1b[201~z"
                  "\x1b[?2026;2$y\x1b[?1u\x1bP>|ghostty 1.2\x1b\\\x1b[?62;22c")
    assert ev == [Mouse(9, 4, "press", 0), Mouse(9, 4, "release", 0), Mouse(0, 0, "wheel_down"),
                  Mouse(2, 3, "press", 2), Key("c", ctrl=True), Key("esc"), Key("N"), Key("z")]
    assert p.replies == [("decrpm", (2026, 2)), ("kitty", "1"), ("xtversion", "ghostty 1.2"),
                         ("da1", "62;22")]


def test_parser_paste_split_end():
    ev, p = parse("\x1b[200~abc\x1b[20", "1~x")
    assert ev == [Key("x")] and not p.paste


def test_windows_key_records_modifier_press_is_no_nul():
    """The records ConPTY gave for 'A', a NUL byte and 'b' over ssh -tt (Windows 11, 2026-12-05,
    mesh/1abca97-gate/win_records.txt): a capital comes wrapped in Shift presses whose char is a
    zero WCHAR ('\\x00', truthy), and was read as Ctrl+Space before every capital letter. The NUL
    itself is Ctrl+'2' with a zero char and must stay one."""
    from py_htop.term._win import KEY_EVENT_RECORD, key_text
    recs = [  # bKeyDown, wRepeatCount, wVirtualKeyCode, wVirtualScanCode, UnicodeChar, dwControlKeyState
        (1, 1, 0x10, 0x2a, "\x00", 0x10), (1, 1, 0x00, 0x00, "A", 0x00),
        (0, 1, 0x41, 0x1e, "A", 0x10), (0, 1, 0x10, 0x2a, "\x00", 0x00),
        (1, 1, 0x10, 0x2a, "\x00", 0x10), (1, 1, 0x11, 0x1d, "\x00", 0x18),
        (1, 1, 0x32, 0x00, "\x00", 0x18), (0, 1, 0x32, 0x03, "\x00", 0x18),
        (0, 1, 0x11, 0x1d, "\x00", 0x10), (0, 1, 0x10, 0x2a, "\x00", 0x00),
        (1, 1, 0x00, 0x00, "b", 0x00), (0, 1, 0x42, 0x30, "b", 0x00),
        (1, 3, 0x00, 0x00, "x", 0x00),                    # a held key: its repeat count
        (1, 1, 0xA2, 0x1d, "\x00", 0x08), (1, 1, 0x5B, 0x5b, "\x00", 0x00),  # LCONTROL, LWIN alone
    ]
    s = "".join(key_text(KEY_EVENT_RECORD(*r)) for r in recs)
    assert s == "A\x00bxxx"
    ev, _ = parse(s)
    assert ev == [Key("A"), Key("space", ctrl=True), Key("b"), Key("x"), Key("x"), Key("x")]


# -- caps from the terminal's answers ------------------------------------------------------
def test_caps_from_replies():
    base = Caps(name="plain")
    assert caps_from_replies(base, []) == (base, False)          # no DA1: the guess stands
    c, on = caps_from_replies(base, [("decrpm", (2026, 2)), ("decrpm", (2027, 2)),
                                     ("kitty", "0"), ("xtversion", "ghostty 1.2.0"), ("da1", "62")])
    assert c.sync_output and c.grapheme_width and c.kitty_keyboard and c.truecolor and on
    assert c.name == "ghostty"
    c, on = caps_from_replies(MODERN, [("decrpm", (2026, 0)), ("da1", "1;2")])
    assert not c.sync_output and not c.kitty_keyboard and not on


class FakeBackend:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def size(self):
        return (80, 24)

    def take_resize(self):
        return False

    def read_text(self, timeout):
        if self.chunks:
            return self.chunks.pop(0)
        time.sleep(min(timeout, 0.01))
        return ""


def test_reply_cut_by_the_query_timeout_is_no_key():
    inp = TermInput(FakeBackend(["62;22c", "x"]), rest="\x1b[?")
    assert inp.read(0.2) == [Key("x")]
    assert inp.parser.replies == [("da1", "62;22")]


def test_ctrl_c_as_a_key_interrupts():
    inp = TermInput(FakeBackend(["\x1b[99;5u"]))
    with pytest.raises(KeyboardInterrupt):
        inp.read(0.2)


# -- the renderer --------------------------------------------------------------------------
POOL = ["a", "b", "z", " ", "中", "文", "日本", FAMILY, FLAG_JP, HEART, E_ACUTE, "PID", "123",
        "python3", "é", "ß", "́"]
STYLES = [PLAIN, Style(fg=0xFF0000), Style(bg=0x00FF00, bold=True), Style(reverse=True),
          Style(fg=0x123456, bg=0xABCDEF, underline=True)]


def random_frame(scr: Screen, rnd: random.Random, n: int) -> None:
    for _ in range(n):
        s = "".join(rnd.choice(POOL) for _ in range(rnd.randint(1, 6)))
        scr.put(rnd.randrange(-2, scr.cols), rnd.randrange(scr.rows), s, rnd.choice(STYLES))


def check(sim: VTSim, scr: Screen, caps: Caps) -> None:
    assert sim.chars == scr.chars
    want = [[sgr(st, caps) for st in row] for row in scr.styles]
    for y in range(scr.rows):          # a tail cell's style is its head's: the terminal's view
        for x in range(scr.cols):
            if scr.chars[y][x] == WIDE_TAIL:
                want[y][x] = sim.sgr[y][x]
    assert sim.sgr == want


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("caps", [MODERN, PLAIN_CAPS])
def test_diff_renderer_converges(seed, caps):
    rnd = random.Random(seed)
    text.set_grapheme_mode(seed % 3 != 0)
    cols, rows = rnd.randint(4, 40), rnd.randint(1, 12)
    out = io.BytesIO()
    r = DiffRenderer(out, caps)
    sim = VTSim(cols, rows)
    scr = Screen(cols, rows)
    for frame in range(25):
        if frame and rnd.random() < 0.1:
            cols, rows = rnd.randint(4, 40), rnd.randint(1, 12)
            scr = Screen(cols, rows)
            sim.resize(cols, rows)
        elif rnd.random() < 0.3:
            scr.clear(rnd.choice(STYLES))
        random_frame(scr, rnd, rnd.randint(0, 12))
        out.seek(0)
        out.truncate()
        n = r.present(scr)
        assert n == len(out.getvalue())
        sim.feed(out.getvalue())
        check(sim, scr, caps)


def test_vtsim_ech():
    """ECH (CSI n X) erases n cells with the current SGR, keeps the cursor, stops at the edge,
    and a wide char cut in half becomes a space on its other half."""
    sim = VTSim(8, 2)
    sim.feed("abcdefgh\x1b[2;1H中文xy\x1b[1;3H\x1b[31m\x1b[3X")
    assert sim.chars[0] == list("ab   fgh") and (sim.y, sim.x) == (0, 2)
    assert sim.sgr[0][2:5] == ["\x1b[31m"] * 3 and sim.sgr[0][5] == "\x1b[0m"
    sim.feed("\x1b[0m\x1b[1;7H\x1b[9X")                # past the edge: up to the last column
    assert sim.chars[0] == list("ab   f  ")
    sim.feed("\x1b[2;2H\x1b[2X")                       # cells 1-2: the tail of 中, the head of 文
    assert sim.chars[1] == list("    xy  ")
    sim.feed("\x1b[2;1H中\x1b[2;1H\x1b[1X")            # the head of 中 only: its tail goes too
    assert sim.chars[1] == list("    xy  ") and (sim.y, sim.x) == (1, 0)


def test_diff_renderer_writes_little():
    out = io.BytesIO()
    r = DiffRenderer(out, MODERN)
    scr = Screen(120, 40)
    random_frame(scr, random.Random(1), 200)
    full = r.present(scr)
    assert out.getvalue().startswith(b"\x1b[?2026h") and out.getvalue().endswith(b"\x1b[?2026l")
    assert r.present(scr) == 0                        # nothing changed: nothing written
    scr.put(50, 20, "Z" if scr.chars[20][50] != "Z" else "Y", PLAIN)
    one = r.present(scr)
    assert 0 < one < 40 < full
    r.invalidate()
    assert r.present(scr) > one                       # after a suspend: all again


def test_renderer_start_stop_idempotent():
    out = io.BytesIO()
    r = DiffRenderer(out, Caps(kitty_keyboard=True), enable_2027=True)
    r.start()
    r.start()
    r.stop()
    r.stop()
    v = out.getvalue()
    assert v.count(b"\x1b[?1049h") == 1 and v.count(b"\x1b[?1049l") == 1
    assert v.count(b"\x1b[>1u") == 1 and v.count(b"\x1b[<u") == 1
    assert b"\x1b[?2027h" in v and b"\x1b[?2027l" in v
    out = io.BytesIO()
    FullRenderer(out, PLAIN_CAPS).stop()              # never started: nothing to undo
    assert out.getvalue() == b""


def test_256_colours():
    assert _c256(0, 0, 0) == 16 and _c256(255, 255, 255) == 231
    assert _c256(128, 128, 128) == 244                # the grey ramp beats the cube
    assert _c256(255, 0, 0) == 196


# -- the real terminal, under a pty (POSIX) ------------------------------------------------
@pytest.mark.skipif(os.name == "nt", reason="pty: POSIX only; Windows is checked on the mesh")
@pytest.mark.parametrize("answer", [True, False])
def test_selftest_under_pty(answer):
    import pty
    import select
    import fcntl
    import struct
    import termios
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        env = dict(os.environ, TERM="xterm-256color", TERM_PROGRAM="", PYS_WINDOW="",
                   WT_SESSION="", COLORTERM="")
        os.execvpe(sys.executable, [sys.executable, "-m", "py_htop.term", "--selftest"], env)
    got = b""
    answered = False
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        r, _, _ = select.select([fd], [], [], 0.5)
        if not r:
            continue
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        got += chunk
        if answer and not answered and b"\x1b[c" in got:
            os.write(fd, b"\x1b[?2026;2$y\x1b[?2027;0$y\x1b[?62;22c")   # no kitty, no xtversion
            answered = True
    os.waitpid(pid, 0)
    res = json.loads(re.search(r"\{\"caps\".*\}", got.decode("utf-8", "replace")).group(0))
    assert res["modes_restored"] is True
    assert res["frames_bytes"][2] == 0 and 0 < res["frames_bytes"][1] < 60
    assert ("sync_output=True" in res["caps"]) == answer
    assert "kitty_keyboard=False" in res["caps"]
    if answer:
        assert res["open_ms"] < 200                   # the DA1 fence ends the wait early
    assert b"\x1b[?1049l" in got and got.rindex(b"\x1b[?1049l") > got.rindex(b"\x1b[?1049h")


_BUSY_CHILD = r"""
import sys
from py_htop import term
t = term.open(query=False)
t.renderer.start()
t.renderer.out.write(b"READY\r\n"); t.renderer.out.flush()
for _ in range(50):                      # 3.2 MB: blocked in the write while nobody reads
    t.renderer.out.write(b"x" * 65536); t.renderer.out.flush()
t.renderer.out.write(b"WROTE\r\n"); t.renderer.out.flush()
while True:
    t.input.read(0.1)
"""


@pytest.mark.skipif(os.name == "nt", reason="pty: POSIX only; Windows is checked on the mesh")
def test_signal_during_a_write_waits_for_read():
    """SIGTERM while a write to the terminal is under way. CPython runs the handler inside
    BufferedWriter's write (its lock held); the handler's own write failed with "reentrant
    call", a traceback and a raw terminal. Now it waits for read(): the write ends, then the
    terminal is given back and the process dies of SIGTERM."""
    import pty
    import select
    import signal

    pid, fd = pty.fork()
    if pid == 0:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.execvpe(sys.executable, [sys.executable, "-c", _BUSY_CHILD], dict(os.environ))
    got = b""
    end = time.monotonic() + 20
    while b"READY" not in got and time.monotonic() < end:
        if select.select([fd], [], [], 0.05)[0]:
            got += os.read(fd, 65536)
    assert b"READY" in got, got[-300:]
    time.sleep(0.5)                       # not reading: the child fills the pty and blocks
    os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + 30
    while time.monotonic() < end:
        if select.select([fd], [], [], 0.05)[0]:
            try:
                chunk = os.read(fd, 1 << 20)
            except OSError:               # EIO: the child is gone
                break
            if not chunk:
                break
            got += chunk[:64] + chunk[-64:] if len(chunk) > 4096 else chunk   # keep it small
    _, status = os.waitpid(pid, 0)
    tail = got[-2000:]
    assert b"reentrant" not in got and b"Traceback" not in got, tail
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGTERM, (status, tail)
    assert b"WROTE" in got                # the write it was in finished first
    assert got.rindex(b"\x1b[?1049l") > got.rindex(b"WROTE")   # then the terminal was given back


@pytest.mark.skipif(os.name == "nt", reason="pty: POSIX only; Windows is checked on the mesh")
@pytest.mark.parametrize("ignored", [False, True])
def test_input_under_pty(ignored):
    """Keys, a lone Esc after its timeout, SIGWINCH as Resize, Ctrl+Z (suspend and back:
    discarded by the kernel in this orphaned group, so it comes straight back), Ctrl+C.
    ignored: started with SIGINT and SIGTSTP ignored (`trap '' INT TSTP`, a job of a shell
    without job control): Ctrl+C still quits, Ctrl+Z does nothing, both stay ignored after."""
    import fcntl
    import pty
    import select
    import struct
    import termios

    def winsize(fd, rows, cols):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    pid, fd = pty.fork()
    if pid == 0:
        winsize(0, 24, 80)
        env = dict(os.environ, PY_HTOP_NO_QUERY="1")
        import signal                     # both ways explicit: pytest may itself start ignored
        how = signal.SIG_IGN if ignored else signal.SIG_DFL
        signal.signal(signal.SIGINT, how)
        signal.signal(signal.SIGTSTP, how)
        os.execvpe(sys.executable, [sys.executable, "-m", "py_htop.term", "--events", "30"], env)
    got = b""

    def pump(until: bytes, since: int = 0) -> None:
        """Read until `until` shows up after offset `since`, at most 20 s: each step waits on
        the child's own line for the event (EV ...), never on a fixed sleep, so a box at load
        ~15 can't let the next bytes join the last ones or meet a suspend or a ^C flush."""
        nonlocal got
        end = time.monotonic() + 20
        while time.monotonic() < end and until not in got[since:]:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                try:
                    got += os.read(fd, 65536)
                except OSError:             # the child is gone (EIO)
                    break
        assert until in got[since:], f"no {until!r} from the child; it wrote {got[since:][-300:]!r}"

    def send(data: bytes, until: bytes) -> bytes:
        mark = len(got)
        os.write(fd, data)
        pump(until, mark)
        return got[mark:]
    pump(b"READY")
    send(b"\x1b[Ax", b"EV Key(key='x'")
    send(b"\x1b", b"EV Key(key='esc'")    # alone: the Esc key after ~30 ms
    mark = len(got)
    winsize(fd, 30, 100)                  # SIGWINCH to the child
    pump(b"EV Resize(", mark)
    mark = len(got)
    os.write(fd, b"\x1a")                 # Ctrl+Z
    if not ignored:                       # suspended (it stops itself) and back: the screen again
        pump(b"\x1b[?1049h", mark)        # after mark, only the resume writes it
    send(b"y", b"EV Key(key='y'")         # it reads again
    after_z = got[mark:]
    send(b"\x1b[<64;3;4M", b"EV Mouse(")  # wheel up
    send(b"\x03", b"EVENTS")             # Ctrl+C (alone: an interrupt flushes pending input)
    os.waitpid(pid, 0)
    m = re.search(rb"EVENTS (\{.*\})", got)
    assert m, f"no EVENTS line; the child wrote {got[-600:]!r}"
    res = json.loads(m.group(1))
    evs = res["events"]
    assert res["modes_restored"] is True
    assert evs == ["Key(key='up', ctrl=False, alt=False, shift=False)",
                   "Key(key='x', ctrl=False, alt=False, shift=False)",
                   "Key(key='esc', ctrl=False, alt=False, shift=False)",
                   "Resize(cols=100, rows=30)",
                   "Key(key='y', ctrl=False, alt=False, shift=False)",
                   "Mouse(x=2, y=3, kind='wheel_up', button=0)",
                   "KeyboardInterrupt"]
    assert res["sigint_ignored_after"] is ignored
    if ignored:
        assert b"\x1b[?1049" not in after_z                                 # no suspend
    else:
        assert after_z.index(b"\x1b[?1049l") < after_z.index(b"\x1b[?1049h")   # left and came back
    assert got.rindex(b"\x1b[?1049l") > got.rindex(b"\x1b[?1049h")        # and left at the end
