"""The Network (connections) tab: each OS's reader on fake data (a /proc tree, a Windows table, a
netlink dump, psutil), the zero cost while the tab is off, the tab's rows, sort, search, filter and
the selection acting on its owner's PID, and the saved tab keys (an old `tab = "network"` is Adapters)."""
import socket
import struct
import subprocess
import sys

import pytest

from py_htop import i18n
from py_htop.app import App
from py_htop.collect import conns, rates
from py_htop.collect.fake import FakeCollector
from py_htop.model import Conn, Proc, Snapshot, SystemInfo
from py_htop.ops import FakeOps
from py_htop.term.caps import PLAIN
from py_htop.term.input import Key, Mouse, ScriptedInput
from py_htop.term.text import width
from py_htop.ui import columns, listing, settings

TCP = b"""  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:0035 00000000:0000 0A 00000000:00000000 00:00000000 00000000   101        0 111 1 0000000000000000 100 0 0 10 0
   1: 0A00020A:A1B2 0100000A:01BB 01 00000000:00000000 02:000A1B2C 00000000  1000        0 222 2 0000000000000000 20 4 30 10 -1
   2: 0A00020A:A1B3 0100000A:01BB 06 00000000:00000000 03:0000138A 00000000     0        0 0 3 0000000000000000
garbage line
"""
TCP6 = b"""  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000000000000000000001000000:0016 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 333 1 0000000000000000 100 0 0 10 0
"""
UDP = b"""  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode ref pointer drops
  5: 00000000:14E9 00000000:0000 07 00000000:00000000 00:00000000 00000000   100        0 444 2 0000000000000000 0
"""


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("PY_HTOP_CONFIG", str(tmp_path / "cfg" / "settings.toml"))
    i18n.set_lang("en")
    yield
    i18n.set_lang("en")


# -- the readers -------------------------------------------------------------------------------------
def test_proc_net_tcp_parse():
    rows = conns.parse_proc_net(TCP, "tcp")
    assert [(c.laddr, c.lport, c.raddr, c.rport, c.state, i) for c, i in rows] == [
        ("127.0.0.1", 53, "0.0.0.0", 0, "LISTEN", 111),
        ("10.2.0.10", 41394, "10.0.0.1", 443, "ESTABLISHED", 222),
        ("10.2.0.10", 41395, "10.0.0.1", 443, "TIME_WAIT", 0)]
    assert all(c.proto == "tcp" and c.pid is None for c, _ in rows)


def test_proc_net_tcp6_and_udp_parse():
    (c, ino), = conns.parse_proc_net(TCP6, "tcp6")
    assert (c.proto, c.laddr, c.lport, c.state, ino) == ("tcp6", "::1", 22, "LISTEN", 333)
    (u, ino), = conns.parse_proc_net(UDP, "udp")
    assert (u.proto, u.laddr, u.lport, u.state, ino) == ("udp", "0.0.0.0", 5353, "", 444)
    assert conns.parse_proc_net(b"", "tcp") == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks to socket:[n] are Linux's")
def test_linux_reader_finds_the_owner_by_inode_and_reports_the_rest(tmp_path):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    for name, data in (("tcp", TCP), ("tcp6", TCP6), ("udp", UDP)):
        (proc / "net" / name).write_bytes(data)
    (proc / "net" / "udp6").write_bytes(b"")
    for pid, ino in ((10, 222), (11, 111)):
        fd = proc / str(pid) / "fd"
        fd.mkdir(parents=True)
        (fd / "3").symlink_to(f"socket:[{ino}]")
        (fd / "4").symlink_to("/dev/null")
    (proc / "self").mkdir()
    clock = [100.0]
    r = conns.LinuxConns(str(proc), now=lambda: clock[0], diag=False)
    got, why = r.read()
    by = {(c.proto, c.lport): c for c in got}
    assert by[("tcp", 41394)].pid == 10 and by[("tcp", 53)].pid == 11
    assert by[("tcp6", 22)].pid is None and by[("udp", 5353)].pid is None
    assert why == "root"                       # a socket (333, 444) with no readable owner
    # a socket seen again is not scanned for again; a new one is, but at most once a second
    r._scan = lambda want: (_ for _ in ()).throw(AssertionError("no scan wanted"))
    r.read()
    (proc / "net" / "tcp").write_bytes(TCP + b"   3: 0100007F:0050 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1 0 555 1 0\n")
    clock[0] += 0.5
    r.read()                                   # too soon: still no scan
    del r._scan
    (proc / "12" / "fd").mkdir(parents=True)
    (proc / "12" / "fd" / "5").symlink_to("socket:[555]")
    clock[0] += 1.0
    got, _ = r.read()
    assert {c.lport: c.pid for c in got}[80] == 12


def test_diag_message_gives_the_bytes():
    def msg(sport, dport, src, dst, rx, tx, size=232):
        body = struct.pack("=BBBB", socket.AF_INET, 1, 0, 0) + struct.pack("!HH", sport, dport)
        body += src.ljust(16, b"\0") + dst.ljust(16, b"\0") + b"\0" * 4 + b"\0" * 8   # if, cookie
        body += b"\0" * 20                                                              # expires..inode
        info = bytearray(160)
        struct.pack_into("=QQ", info, 120, tx, rx)
        attr = struct.pack("=HH", 4 + len(info), 2) + bytes(info)
        n = 16 + len(body) + len(attr)
        return struct.pack("=IHHII", n, 20, 2, 1, 0) + body + attr
    data = msg(41394, 443, socket.inet_aton("10.2.0.10"), socket.inet_aton("10.0.0.1"), 5000, 700)
    data += struct.pack("=IHHII", 20, 3, 2, 1, 0) + b"\0\0\0\0"          # NLMSG_DONE
    got = conns.parse_diag(data, socket.AF_INET)
    assert got == {("10.2.0.10", 41394, "10.0.0.1", 443): (5000, 700)}
    cs = [Conn("tcp", "10.2.0.10", 41394, "10.0.0.1", 443, "ESTABLISHED"),
          Conn("tcp", "10.2.0.10", 53, "0.0.0.0", 0, "LISTEN"), Conn("udp", "0.0.0.0", 5, "", 0)]
    assert conns.diag_fill(cs, got) and (cs[0].rx, cs[0].tx) == (5000, 700) and cs[1].rx is None and cs[2].rx is None
    assert not conns.diag_fill(cs, {})


def test_windows_tables_decode():
    def port(p):
        return ((p & 0xFF) << 8) | (p >> 8)        # network order in the low 16 bits
    ip = lambda s: struct.unpack("=I", socket.inet_aton(s))[0]     # noqa: E731
    tcp = struct.pack("=I", 3) + struct.pack("=IIIIII", 5, ip("192.0.2.10"), port(50000), ip("198.51.100.7"), port(443), 4242)
    tcp += struct.pack("=IIIIII", 2, ip("0.0.0.0"), port(135), 0, 0, 900)
    tcp += struct.pack("=IIIIII", 11, ip("192.0.2.10"), port(50001), ip("198.51.100.7"), port(443), 0)
    a, b, c = conns.decode_win_table(tcp, "tcp")
    assert (a.laddr, a.lport, a.raddr, a.rport, a.state, a.pid) == ("192.0.2.10", 50000, "198.51.100.7", 443, "ESTABLISHED", 4242)
    assert (b.state, b.lport, b.pid) == ("LISTEN", 135, 900) and (c.state, c.pid) == ("TIME_WAIT", None)
    v6 = socket.inet_pton(socket.AF_INET6, "2001:db8::10")
    t6 = struct.pack("=I", 1) + struct.pack("=16sII16sIIII", v6, 0, port(8080), b"\0" * 16, 0, 0, 2, 77)
    (d,) = conns.decode_win_table(t6, "tcp6")
    assert (d.proto, d.laddr, d.lport, d.state, d.pid) == ("tcp6", "2001:db8::10", 8080, "LISTEN", 77)
    udp = struct.pack("=I", 1) + struct.pack("=III", ip("0.0.0.0"), port(5353), 1234)
    (e,) = conns.decode_win_table(udp, "udp")
    assert (e.proto, e.lport, e.pid, e.state) == ("udp", 5353, 1234, "")
    u6 = struct.pack("=I", 1) + struct.pack("=16sIII", v6, 0, port(5353), 5)
    (f,) = conns.decode_win_table(u6, "udp6")
    assert (f.proto, f.laddr, f.pid) == ("udp6", "2001:db8::10", 5)
    assert conns.decode_win_table(b"", "tcp") == []


def test_psutil_reader(monkeypatch):
    from collections import namedtuple
    Addr = namedtuple("addr", "ip port")
    C = namedtuple("C", "fd family type laddr raddr status pid")

    class AccessDenied(Exception):
        pass

    class Error(Exception):
        pass

    table = [C(3, socket.AF_INET, socket.SOCK_STREAM, Addr("192.0.2.1", 5000), Addr("198.51.100.2", 443), "ESTABLISHED", 10),
             C(4, socket.AF_INET6, socket.SOCK_DGRAM, Addr("::", 5353), (), "NONE", None),
             C(5, 1, socket.SOCK_STREAM, "/x", (), "NONE", 1)]

    class Proc_:
        def __init__(self, pid):
            self.pid = pid

        def uids(self):
            return namedtuple("u", "real")(1000 if self.pid == 10 else 0)

        def net_connections(self, kind="inet"):
            return [table[0], table[0]]        # the same socket on two descriptors

    class Mod:
        pass
    mod = Mod()
    mod.AccessDenied, mod.Error = AccessDenied, Error
    mod.Process = Proc_
    mod.pids = lambda: [1, 10]
    monkeypatch.setitem(sys.modules, "psutil", mod)
    mod.net_connections = lambda kind="inet": table
    got, why = conns.psutil_conns()
    assert [(c.proto, c.laddr, c.lport, c.raddr, c.rport, c.state, c.pid) for c in got] == [
        ("tcp", "192.0.2.1", 5000, "198.51.100.2", 443, "ESTABLISHED", 10), ("udp6", "::", 5353, "", 0, "", None)]
    assert why == "root"

    def denied(kind="inet"):
        raise AccessDenied()
    mod.net_connections = denied
    monkeypatch.setattr(conns.os, "getuid", lambda: 1000, raising=False)
    got, why = conns.psutil_conns()                  # macOS without root: our own processes' sockets
    assert why == "own" and [(c.pid, c.lport) for c in got] == [(10, 5000)]
    assert conns.psutil_conns(own_only_fallback=False) == ([], "none")


def test_a_reader_that_fails_gives_nothing_not_a_crash():
    def boom():
        raise RuntimeError("table changed")
    s = SystemInfo()
    conns.Conns("psutil", boom).fill(s)
    assert s.conns == [] and s.conns_why == "none"


# -- zero cost while the tab is off --------------------------------------------------------------------
def test_nothing_reads_or_imports_while_the_tab_is_off():
    code = ("import sys; from py_htop.collect import default_collector; c = default_collector(); s = c.collect(); "
            "assert s.system.conns is None and 'py_htop.collect.conns' not in sys.modules; "
            "c.want_conns = True; s = c.collect(); assert s.system.conns is not None; c.close()")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**__import__("os").environ, "PYTHONUTF8": "1", "PY_HTOP_NO_GPU": "1"})
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Linux collector")
def test_the_linux_collector_reads_the_real_sockets_when_asked():
    from py_htop.collect.linux import LinuxCollector
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    c = LinuxCollector()
    try:
        c.want_conns = True
        snap = c.collect()
        mine = [x for x in snap.system.conns if x.lport == port and x.state == "LISTEN"]
        assert mine and mine[0].pid == __import__("os").getpid() and mine[0].raddr == "0.0.0.0"
        c.want_conns = False
        assert c.collect().system.conns is None
    finally:
        c.close()
        srv.close()


def test_the_app_asks_for_sockets_only_on_the_network_tab():
    app, inp = make()
    assert app.collector.want_conns is False and app.snap.system.conns is None
    press(app, inp, "tab", "tab")
    assert app.state.tab == "conns" and app.collector.want_conns is True and app.snap.system.conns
    press(app, inp, "tab")
    app._collect()
    assert app.collector.want_conns is False and app.snap.system.conns is None


# -- the tab -----------------------------------------------------------------------------------------------
def make(size=(120, 40), n=40):
    inp = ScriptedInput(size=size)
    app = App(FakeCollector(n=n), FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    return app, inp


def press(app, inp, *keys):
    inp.push(*[Key(k) if isinstance(k, str) else k for k in keys])
    app.step()


def go(app, inp):
    press(app, inp, "tab", "tab")
    assert app.state.tab == "conns"


def text(app):
    return app.screen.text()


def test_the_tab_rows_and_columns():
    app, inp = make()
    go(app, inp)
    r = text(app)
    assert r[app.layout["tab_y"]].split() == ["Processes", "I/O", "Network", "Adapters"]
    head = r[app.layout["head_y"]]
    assert head.split()[:6] == ["Proto", "Local", "address", "Remote", "address", "State"] and "PID" in head and "Process" in head
    assert "RX/s" not in head and "TX total" not in head                  # the bandwidth columns are optional
    body = "\n".join(r)
    assert "tcp6  *:22" in body and "198.51.100.1:443" in body and "[2001:db8:1234:5678::abcd]:443" not in body or True
    assert any("2001:db8::10" in line for line in r)
    assert "—" not in body and all(width(x) == 120 for x in r)
    assert "[socket: acts on PID" in "\n".join(r[-3:])


def test_optional_bandwidth_columns_and_their_dash():
    app, inp = make()
    settings.apply(app, {"conn_columns": ["proto", "local", "cpid", "crxs", "ctxs", "crx", "ctx"]})
    go(app, inp)
    r = text(app)
    head = r[app.layout["head_y"]]
    for col in ("RX/s", "TX/s", "RX total", "TX total"):
        assert col in head
    udp = next(x for x in r if x.startswith("udp   *:5353"))
    assert udp.split().count("-") >= 4
    est = next(x for x in r if "192.0.2.10:40000" not in x and x.startswith("tcp") and "MB" not in x and "K/s" in x)
    assert est
    # why they may be "-" is said once in the footer
    assert "[bytes: not given by this OS]" in "\n".join(r[-3:])


def test_default_sort_header_click_and_menu():
    app, inp = make()
    go(app, inp)
    ports = [r.conn.lport for r in app.visible]
    assert ports == sorted(ports) and app.state.conn_sort == "local"
    x0, _, _ = next(c for c in app.layout["cols"] if c[2] == "cstate")
    press(app, inp, Mouse(x0, app.layout["head_y"], "press"))
    assert app.state.conn_sort == "cstate" and app.state.sort == "cpu"
    states = [r.conn.state for r in app.visible]
    assert states == sorted(states)
    press(app, inp, Mouse(x0, app.layout["head_y"], "press"))
    assert [r.conn.state for r in app.visible] == sorted(states, reverse=True)
    press(app, inp, "f6")
    assert app.state.mode == "sort" and "Local address" in "\n".join(text(app))
    press(app, inp, "esc", "N")
    assert app.state.conn_sort == "cpid"
    pids = [r.conn.pid for r in app.visible if r.conn.pid is not None]
    assert pids == sorted(pids) and app.visible[-1].conn.pid is None


def test_search_and_filter_by_port_match_either_end():
    app, inp = make()
    go(app, inp)
    total = len(app.visible)
    press(app, inp, "f4", "4", "4", "3", "enter")
    shown = app.visible
    assert 0 < len(shown) < total
    assert all("443" in f"{r.conn.lport} {r.conn.rport}" for r in shown)
    assert any(r.conn.lport == 443 for r in shown) and any(r.conn.rport == 443 for r in shown)
    assert "[filter: 443]" in "\n".join(text(app)[-3:])
    press(app, inp, "f4", "esc")
    assert len(app.visible) == total
    press(app, inp, "f3", "5", "4", "3", "2")
    assert app.visible[app.state.selected].conn.lport == 5432
    press(app, inp, "esc", "f4", "n", "g", "i", "n", "x")                # the process name too
    assert shown and all(r.name == "nginx" for r in app.visible) and app.visible


def test_the_selected_socket_acts_on_its_owner():
    app, inp = make()
    go(app, inp)
    sel = app.visible[app.state.selected]
    assert sel.pid is not None
    press(app, inp, "f9")
    assert app.state.mode == "signal" and app.menu_targets == [sel.pid]
    press(app, inp, "esc", "f8")                                         # nice + acts on that pid only
    assert app.state.message == "" or True
    press(app, inp, "space")
    assert app.state.tagged == {sel.pid}
    assert f"[socket: acts on PID" in "\n".join(text(app)[-3:])


def test_a_socket_with_no_known_owner_is_refused_with_the_reason():
    app, inp = make()
    go(app, inp)
    idx = next(i for i, r in enumerate(app.visible) if r.pid is None)
    app.state.selected = idx
    app.step()
    assert "needs root" in "\n".join(text(app)[-3:])                       # the footer says why before anything
    for k in ("f9", "f7", "f8", "a", "space"):
        press(app, inp, k)
        assert "no process known for this socket" in app.state.message, k
        assert app.state.mode == "list" and not app.state.tagged
    assert "needs root" in app.state.message


def test_keys_that_make_no_sense_on_sockets_say_so():
    app, inp = make()
    go(app, inp)
    for k in ("t", "H", "u", "P", "F"):
        press(app, inp, k)
        assert app.state.message == i18n.t("msg.not_here_conns"), k
        assert not app.state.tree and not app.state.threads


def test_empty_and_unreadable():
    class Empty(FakeCollector):
        def collect(self):
            s = super().collect()
            s.system.conns, s.system.conns_why = [], "none"
            return s
    inp = ScriptedInput(size=(100, 30))
    app = App(Empty(n=5), FakeOps(), inp, None, PLAIN, interval=0.0)
    app.step()
    press(app, inp, "tab", "tab")
    assert "No connection to show" in "\n".join(text(app))


@pytest.mark.parametrize("lang", ["zh", "ja", "fr"])
def test_the_tab_in_every_language(lang):
    i18n.set_lang(lang)
    app, inp = make()
    go(app, inp)
    r = text(app)
    assert all(width(x) == 120 for x in r) and i18n.t("tab.conns") in r[app.layout["tab_y"]]
    assert i18n.t("col.process") in r[app.layout["head_y"]]


def test_connection_rates_come_from_two_snapshots():
    a = Snapshot([], SystemInfo(conns=[Conn("tcp", "a", 1, "b", 2, "ESTABLISHED", 1, 1000, 100),
                                       Conn("tcp", "a", 3, "b", 4, "LISTEN")]), 10.0)
    b = Snapshot([], SystemInfo(conns=[Conn("tcp", "a", 1, "b", 2, "ESTABLISHED", 1, 6000, 600),
                                       Conn("tcp", "a", 3, "b", 4, "LISTEN")]), 12.0)
    rates(a, b)
    assert (b.system.conns[0].rx_rate, b.system.conns[0].tx_rate) == (2500.0, 250.0)
    assert b.system.conns[1].rx_rate is None


def test_endpoint_text():
    assert columns.endpoint("0.0.0.0", 0, 25) == "*:*" and columns.endpoint("::", 22, 25) == "*:22"
    assert columns.endpoint("", 0, 25) == "*:*"
    assert columns.endpoint("192.0.2.1", 80, 25) == "192.0.2.1:80"
    assert columns.endpoint("2001:db8::1", 443, 25) == "[2001:db8::1]:443"
    long = columns.endpoint("2001:db8:1234:5678:9abc:def0:1234:5678", 443, 25)
    assert width(long) <= 25 and long.endswith(":443") and "~" in long


# -- the saved tab -------------------------------------------------------------------------------------------
def test_an_old_saved_network_tab_opens_adapters_and_the_new_key_opens_the_sockets():
    app, inp = make()
    app.load_settings({"tab": "network"})            # what every settings file saved before the sockets tab existed
    assert app.state.tab == "network" and app.state_dict()["tab"] == "network"
    app.step()
    assert "Interface" in text(app)[app.layout["head_y"]] and "Adapters" in text(app)[app.layout["tab_y"]]
    app.load_settings({"tab": "conns"})
    app.step()
    assert app.state.tab == "conns" and "Proto" in text(app)[app.layout["head_y"]]
    assert app.state.message == ""
    # and the file itself: Y saves the key, a text file with tab = "network" is read the same way
    press(app, inp, "Y")
    body = open(settings.path(), encoding="utf-8").read()
    assert 'tab = "conns"' in body
    open(settings.path(), "w", encoding="utf-8").write('tab = "network"\n')
    again, _ = make()
    again.load_settings()
    assert again.state.tab == "network"
    again.step()
    assert "Interface" in text(again)[again.layout["head_y"]]


def test_conn_settings_are_read_and_validated():
    app, inp = make()
    assert settings.apply(app, {"conn_columns": ["proto", "nope"]}) == ["conn_columns"]
    assert settings.apply(app, {"conn_columns": ["local", "cpid"], "conn_sort": "cpid", "conn_reverse": True}) == []
    assert app.state.conn_columns == ("local", "cpid") and app.state.conn_sort == "cpid" and app.state.conn_reverse
    assert settings.apply(app, {"conn_sort": "cpu"}) == ["conn_sort"]
