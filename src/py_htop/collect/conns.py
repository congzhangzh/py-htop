"""The sockets of the Connections tab, per OS, read only while a collector's `want_conns` is on.

No admin or root anywhere; what an OS keeps from an ordinary user is said, never guessed:
- Linux: /proc/net/{tcp,tcp6,udp,udp6} (one read of four small files), the owner by inode through
  the /proc/<pid>/fd symlinks of the processes we may read (the costly part: the inode -> pid map
  is cached, and the scan runs again only when a socket we have not seen appears, at most once a
  second). Sockets of other users' processes (and TIME_WAIT ones, which have no owner) show pid None
  and `conns_why` = "root" (needs root). Bytes in/out per TCP connection come from the kernel's
  INET_DIAG (sock_diag netlink, tcp_info): a read any user may make (see `diag_bytes`).
- Windows: GetExtendedTcpTable / GetExtendedUdpTable (TCP_TABLE_OWNER_PID_ALL, UDP_TABLE_OWNER_PID,
  AF_INET and AF_INET6) through ctypes: the owner pid of every socket, no admin. Bytes: "admin" (the
  per-connection counters, GetPerTcpConnectionEStats, must be enabled by an administrator).
- macOS: psutil.net_connections() when the user may (root), else each of our own processes'
  connections; other users' sockets are not shown (`conns_why` = "own").
- elsewhere: psutil.net_connections().
Every reader never raises: it returns ([], "none") when the OS gives nothing.
"""
from __future__ import annotations

import os
import socket
import struct
import sys
import time

from py_htop.model import Conn

_TCP_STATES = {"01": "ESTABLISHED", "02": "SYN_SENT", "03": "SYN_RECV", "04": "FIN_WAIT1",
               "05": "FIN_WAIT2", "06": "TIME_WAIT", "07": "CLOSE", "08": "CLOSE_WAIT",
               "09": "LAST_ACK", "0A": "LISTEN", "0B": "CLOSING", "0C": "NEW_SYN_RECV"}


# -- Linux: /proc/net ------------------------------------------------------------------------
_addr_cache: dict[tuple[str, bool], str] = {}


def _hex_addr(h: str, v6: bool) -> str:
    """The address of a /proc/net hex field: IPv4 is one little-endian word, IPv6 four of them."""
    key = (h, v6)
    out = _addr_cache.get(key)
    if out is None:
        if len(_addr_cache) > 20000:
            _addr_cache.clear()
        if v6:
            raw = b"".join(bytes.fromhex(h[i:i + 8])[::-1] for i in range(0, 32, 8))
            out = socket.inet_ntop(socket.AF_INET6, raw)
        else:
            out = socket.inet_ntoa(bytes.fromhex(h)[::-1])
        _addr_cache[key] = out
    return out


def parse_proc_net(data: bytes, proto: str) -> list[tuple[Conn, int]]:
    """/proc/net/tcp (tcp6, udp, udp6): a header line, then `sl local rem st tx:rx tr:tm retr uid
    timeout inode ...`. Returns (Conn, inode) per socket; a line that does not parse is skipped."""
    v6 = proto.endswith("6")
    udp = proto.startswith("udp")
    out = []
    lines = data.split(b"\n")
    for line in lines[1:]:
        f = line.split()
        if len(f) < 10:
            continue
        try:
            la, _, lp = f[1].decode("ascii").partition(":")
            ra, _, rp = f[2].decode("ascii").partition(":")
            st = f[3].decode("ascii")
            lport, rport, inode = int(lp, 16), int(rp, 16), int(f[9])
            laddr, raddr = _hex_addr(la, v6), _hex_addr(ra, v6)
        except (ValueError, UnicodeDecodeError, IndexError):
            continue
        if udp:
            state = "ESTABLISHED" if st == "01" else ""
        else:
            state = _TCP_STATES.get(st, st)
        out.append((Conn(proto, laddr, lport, raddr, rport, state), inode))
    return out


class LinuxConns:
    """Reads the four /proc/net tables and finds the owner of each socket by inode."""
    RESCAN = 1.0          # seconds between two scans of /proc/*/fd looking for new sockets
    RETRY = 10.0          # ... looking again for the sockets nobody owned (a race, or another user's)

    def __init__(self, proc: str = "/proc", now=time.monotonic, diag: bool = True):
        self.proc, self.now, self.diag = proc, now, diag
        self._owner: dict[int, int] = {}     # inode -> pid
        self._miss: set[int] = set()         # inodes the last scan did not find (needs root, or a race)
        self._scanned = -1e9
        self._retried = -1e9
        self.scan_ms = 0.0                   # what the last fd scan cost, for the bench

    def _read(self, name: str) -> bytes:
        try:
            with open(f"{self.proc}/net/{name}", "rb") as f:
                return f.read()
        except OSError:
            return b""

    def _scan(self, want: set[int]) -> None:
        """Walk /proc/<pid>/fd of every process we may read for the inodes in `want`."""
        t0 = time.perf_counter()
        found = self._owner
        left = set(want)
        proc, readlink = self.proc, os.readlink
        try:
            pids = sorted(int(n) for n in os.listdir(proc) if n.isdigit())
        except OSError:
            pids = []
        for pid in pids:
            if not left:
                break
            base = f"{proc}/{pid}/fd/"
            try:
                names = os.listdir(base)
            except OSError:
                continue                     # another user's, or gone
            for n in names:
                try:
                    link = readlink(base + n)
                except OSError:
                    continue
                if link[:8] == "socket:[":
                    ino = int(link[8:-1])
                    if ino in left:
                        found[ino] = pid
                        left.discard(ino)
        self._miss = (self._miss - want) | left
        self.scan_ms = (time.perf_counter() - t0) * 1000

    def read(self) -> tuple[list[Conn], str]:
        rows: list[tuple[Conn, int]] = []
        for name in ("tcp", "tcp6", "udp", "udp6"):
            rows += parse_proc_net(self._read(name), name)
        if not rows:
            return [], "none"
        inodes = {ino for _, ino in rows if ino}
        owner = self._owner
        for gone in [i for i in owner if i not in inodes]:
            del owner[gone]                  # the socket closed
        self._miss &= inodes
        new = inodes - owner.keys() - self._miss
        now = self.now()
        retry = bool(self._miss) and now - self._retried >= self.RETRY
        if retry or (new and now - self._scanned >= self.RESCAN):
            want = (inodes - owner.keys()) if retry else new
            self._scan(want)
            self._scanned = self._retried = now      # the sockets nobody owned are looked for again after RETRY
        unowned = False
        out = []
        for c, ino in rows:
            c.pid = owner.get(ino)
            if c.pid is None and ino:
                unowned = True
            out.append(c)
        if self.diag:
            diag_fill(out)
        return out, "root" if unowned else ""


# -- Linux: bytes per TCP connection, from the kernel's INET_DIAG ------------------------------
# sock_diag (NETLINK_SOCK_DIAG = 4): one dump of the TCP sockets with their tcp_info; any user may ask.
# tcp_info's bytes_acked (what we sent that the peer acknowledged) and bytes_received are fields of
# the structure since Linux 4.1; an older kernel gives a shorter one and the bytes stay None.
_NETLINK_SOCK_DIAG, _SOCK_DIAG_BY_FAMILY, _INET_DIAG_INFO = 4, 20, 2
_NLM_F_REQUEST, _NLM_F_DUMP = 1, 0x300
_NLMSG_DONE, _NLMSG_ERROR = 3, 2
_TCP_ALL = 0xFFF
# struct tcp_info: 8 bytes of u8, then u32 fields; bytes_acked is at 120 and bytes_received at 128 (u64)
_BYTES_ACKED, _BYTES_RECEIVED, _INFO_MIN = 120, 128, 136


def _diag_request(family: int) -> bytes:
    # inet_diag_req_v2: family, protocol, ext (1 << (INET_DIAG_INFO - 1)), pad, states, then a zeroed
    # inet_diag_sockid (src port, dst port, 16 + 16 bytes of addresses, interface, cookie[2])
    req = struct.pack("=BBBxI", family, socket.IPPROTO_TCP, 1 << (_INET_DIAG_INFO - 1), _TCP_ALL)
    req += b"\0" * 48
    hdr = struct.pack("=IHHII", 16 + len(req), _SOCK_DIAG_BY_FAMILY, _NLM_F_REQUEST | _NLM_F_DUMP, 1, 0)
    return hdr + req


def parse_diag(data: bytes, family: int) -> dict[tuple, tuple[int, int]]:
    """{(laddr, lport, raddr, rport): (bytes received, bytes sent)} from a netlink dump's messages."""
    out: dict[tuple, tuple[int, int]] = {}
    off, n = 0, len(data)
    af = socket.AF_INET6 if family == socket.AF_INET6 else socket.AF_INET
    size = 16 if af == socket.AF_INET6 else 4
    while off + 16 <= n:
        ln, typ = struct.unpack_from("=IH", data, off)
        if ln < 16 or off + ln > n:
            break
        if typ == _NLMSG_DONE or typ == _NLMSG_ERROR:
            break
        # inet_diag_msg: family state timer retrans (4 bytes), then the sockid: sport dport (be16),
        # src[16] dst[16], if, cookie[2]; then expires rqueue wqueue uid inode (u32 each): 72 bytes
        body = off + 16
        sport, dport = struct.unpack_from("!HH", data, body + 4)
        src = data[body + 8:body + 8 + size]
        dst = data[body + 24:body + 24 + size]
        a = body + 72                          # the attributes
        end = off + ln
        while a + 4 <= end:
            alen, atype = struct.unpack_from("=HH", data, a)
            if alen < 4:
                break
            if atype == _INET_DIAG_INFO and alen - 4 >= _INFO_MIN:
                acked, recv = struct.unpack_from("=QQ", data, a + 4 + _BYTES_ACKED)
                out[(socket.inet_ntop(af, src), sport, socket.inet_ntop(af, dst), dport)] = (recv, acked)
                break
            a += (alen + 3) & ~3
        off += (ln + 3) & ~3
    return out


def diag_bytes() -> dict[tuple, tuple[int, int]] | None:
    """The bytes of every TCP socket (v4 and v6), or None when the kernel will not say."""
    try:
        s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_SOCK_DIAG)
    except (OSError, AttributeError):
        return None
    out: dict[tuple, tuple[int, int]] = {}
    try:
        s.settimeout(0.5)
        for fam in (socket.AF_INET, socket.AF_INET6):
            s.send(_diag_request(fam))
            while True:
                data = s.recv(1 << 20)
                if not data:
                    break
                out.update(parse_diag(data, fam))
                # a dump ends with NLMSG_DONE as its last message
                if _ends(data):
                    break
    except (OSError, struct.error):
        return None
    finally:
        s.close()
    return out


def _ends(data: bytes) -> bool:
    off, n = 0, len(data)
    while off + 16 <= n:
        ln, typ = struct.unpack_from("=IH", data, off)
        if typ in (_NLMSG_DONE, _NLMSG_ERROR):
            return True
        if ln < 16:
            return True
        off += (ln + 3) & ~3
    return False


def diag_fill(conns: list[Conn], got: dict | None = None) -> bool:
    """Put each TCP connection's bytes received / sent on it. False when the kernel gave none."""
    if got is None:
        got = diag_bytes()
    if not got:
        return False
    for c in conns:
        if c.proto[:3] == "tcp":
            v = got.get((c.laddr, c.lport, c.raddr, c.rport))
            if v is not None and c.state != "LISTEN":
                c.rx, c.tx = v
    return True


# -- Windows: the IP Helper tables -----------------------------------------------------------------
_WIN_TCP_STATES = {1: "CLOSE", 2: "LISTEN", 3: "SYN_SENT", 4: "SYN_RECV", 5: "ESTABLISHED", 6: "FIN_WAIT1",
                   7: "FIN_WAIT2", 8: "CLOSE_WAIT", 9: "CLOSING", 10: "LAST_ACK", 11: "TIME_WAIT",
                   12: "DELETE_TCB"}


def _port(v: int) -> int:
    """A Windows table's port: network byte order in the low 16 bits of a DWORD."""
    return ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)


def decode_win_table(buf: bytes, proto: str) -> list[Conn]:
    """A MIB_TCPTABLE_OWNER_PID / MIB_TCP6TABLE_OWNER_PID / MIB_UDPTABLE_OWNER_PID / MIB_UDP6TABLE_OWNER_PID
    (a DWORD count, then the rows) as Conns. A process id of 0 (TIME_WAIT, the idle process) is None."""
    out: list[Conn] = []
    if len(buf) < 4:
        return out
    (n,) = struct.unpack_from("=I", buf, 0)
    ntoa4 = socket.inet_ntoa
    if proto == "tcp":                     # state, laddr, lport, raddr, rport, pid (6 DWORDs)
        for st, la, lp, ra, rp, pid in struct.iter_unpack("=IIIIII", buf[4:4 + 24 * n]):
            out.append(Conn("tcp", ntoa4(struct.pack("=I", la)), _port(lp), ntoa4(struct.pack("=I", ra)),
                            _port(rp), _WIN_TCP_STATES.get(st, str(st)), pid or None))
    elif proto == "tcp6":                  # laddr[16] scope lport raddr[16] scope rport state pid (56 bytes)
        for i in range(n):
            row = buf[4 + 56 * i:4 + 56 * (i + 1)]
            if len(row) < 56:
                break
            la, _s1, lp, ra, _s2, rp, st, pid = struct.unpack("=16sII16sIIII", row)
            out.append(Conn("tcp6", socket.inet_ntop(socket.AF_INET6, la), _port(lp),
                            socket.inet_ntop(socket.AF_INET6, ra), _port(rp),
                            _WIN_TCP_STATES.get(st, str(st)), pid or None))
    elif proto == "udp":                   # laddr, lport, pid (3 DWORDs)
        for la, lp, pid in struct.iter_unpack("=III", buf[4:4 + 12 * n]):
            out.append(Conn("udp", ntoa4(struct.pack("=I", la)), _port(lp), "", 0, "", pid or None))
    elif proto == "udp6":                  # laddr[16] scope lport pid (28 bytes)
        for i in range(n):
            row = buf[4 + 28 * i:4 + 28 * (i + 1)]
            if len(row) < 28:
                break
            la, _s, lp, pid = struct.unpack("=16sIII", row)
            out.append(Conn("udp6", socket.inet_ntop(socket.AF_INET6, la), _port(lp), "", 0, "", pid or None))
    return out


def windows_conns() -> tuple[list[Conn], str]:
    import ctypes
    from ctypes import wintypes
    ip = ctypes.WinDLL("iphlpapi", use_last_error=True)
    out: list[Conn] = []
    ok = False
    # (function, table class, address family, our proto): TCP_TABLE_OWNER_PID_ALL = 5, UDP_TABLE_OWNER_PID = 1
    for fn, cls, af, proto in ((ip.GetExtendedTcpTable, 5, 2, "tcp"), (ip.GetExtendedTcpTable, 5, 23, "tcp6"),
                               (ip.GetExtendedUdpTable, 1, 2, "udp"), (ip.GetExtendedUdpTable, 1, 23, "udp6")):
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                       ctypes.c_int, wintypes.ULONG]
        size = wintypes.DWORD(0)
        for _ in range(4):                  # the table grows between the two calls: ask again
            buf = ctypes.create_string_buffer(size.value) if size.value else None
            r = fn(buf, ctypes.byref(size), False, af, cls, 0)
            if r == 0:
                out += decode_win_table(buf.raw[:size.value], proto)
                ok = True
                break
            if r != 122:                    # ERROR_INSUFFICIENT_BUFFER: the size is set, go again
                break
    return (out, "") if ok else ([], "none")


# -- psutil: macOS and elsewhere -----------------------------------------------------------------------
def _from_psutil(c, pid: int | None = None) -> Conn | None:
    try:
        if c.family not in (socket.AF_INET, socket.AF_INET6):
            return None
        v6 = c.family == socket.AF_INET6
        tcp = c.type == socket.SOCK_STREAM
        if c.type not in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            return None
        la, lp = (c.laddr[0], c.laddr[1]) if c.laddr else ("", 0)
        ra, rp = (c.raddr[0], c.raddr[1]) if c.raddr else ("", 0)
        st = c.status if c.status and c.status != "NONE" else ""
        return Conn(("tcp" if tcp else "udp") + ("6" if v6 else ""), la, lp, ra, rp,
                    st if tcp else ("ESTABLISHED" if ra else ""), pid if pid is not None else c.pid)
    except (AttributeError, IndexError, TypeError):
        return None


def psutil_conns(own_only_fallback: bool = True) -> tuple[list[Conn], str]:
    """psutil's table: the whole machine's if the OS allows (Linux, Windows, or macOS as root); on macOS
    otherwise each of our own processes' sockets."""
    try:
        import psutil
    except ImportError:
        return [], "none"
    out: list[Conn] = []
    try:
        for c in psutil.net_connections(kind="inet"):
            row = _from_psutil(c)
            if row is not None:
                out.append(row)
        return out, ("root" if any(c.pid is None and c.state != "TIME_WAIT" for c in out) else "")
    except (psutil.AccessDenied, PermissionError):
        if not own_only_fallback:
            return [], "none"
    except (OSError, psutil.Error):
        return [], "none"
    out = []
    seen = set()                            # a socket held on two descriptors (a dup, a fork) is one row
    me = os.getuid() if hasattr(os, "getuid") else None
    name = "net_connections" if hasattr(psutil.Process, "net_connections") else "connections"
    for pid in psutil.pids():
        try:
            p = psutil.Process(pid)
            if me is not None and p.uids().real != me:
                continue
            for c in getattr(p, name)(kind="inet"):
                row = _from_psutil(c, pid)
                if row is not None and (row.proto, row.laddr, row.lport, row.raddr, row.rport, pid) not in seen:
                    seen.add((row.proto, row.laddr, row.lport, row.raddr, row.rport, pid))
                    out.append(row)
        except (psutil.Error, OSError):
            continue
    return out, "own"


def fill_for(collector, system, **kw) -> None:
    """Read the sockets into `system` with the collector's own Conns (made on first use)."""
    c = getattr(collector, "_conns", None)
    if c is None:
        c = collector._conns = Conns(**kw)
    c.fill(system)


# -- the collectors' helper ------------------------------------------------------------------------------
class Conns:
    """What a collector holds for the tab: `fill(system)` reads the sockets into the SystemInfo. It is only
    called while want_conns is on, so nothing here runs (or is even imported) otherwise."""

    def __init__(self, kind: str | None = None, reader=None):
        self.kind = kind or ("linux" if sys.platform.startswith("linux") else
                             "windows" if sys.platform == "win32" else "psutil")
        self._reader = reader
        self.ms = 0.0

    def _make(self):
        if self._reader is None:
            if self.kind == "linux":
                self._reader = LinuxConns().read
            elif self.kind == "windows":
                self._reader = windows_conns
            else:
                self._reader = psutil_conns
        return self._reader

    def fill(self, system) -> None:
        t0 = time.perf_counter()
        try:
            conns, why = self._make()()
        except Exception:                    # a table that changes under us, a refusal: nothing, not a crash
            conns, why = [], "none"
        system.conns, system.conns_why = conns, why
        has = any(c.rx is not None for c in conns)
        system.conns_bytes_why = "" if has else ("admin" if self.kind == "windows" else "os")
        self.ms = (time.perf_counter() - t0) * 1000
