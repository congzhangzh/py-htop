"""The data every area shares: a process, the system's meters, one snapshot of both.

FROZEN (interfaces.md): add a field with a default if you must; never rename or remove one
without the RM. Owner: comp-collect.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Proc:
    pid: int
    ppid: int
    name: str
    user: str | None = None      # None: not looked up yet (the UI shows it as pending)
    state: str = "?"             # one letter, htop's: R S D Z T I (Windows: R or S)
    nice: int = 0                # Unix nice; Windows: the priority class mapped onto -20..19
    priority: int = 0            # the kernel's priority (Windows: BasePriority)
    threads: int = 0
    rss: int = 0                 # bytes
    vms: int = 0                 # bytes
    cpu_time: float = 0.0        # user + system, seconds, since it started
    start_time: float = 0.0      # seconds since the epoch
    cmdline: str | None = None   # None: not looked up yet
    cpu_pct: float = 0.0         # filled by collect.rates from two snapshots, not by a collector
    denied: bool = False         # the OS refused us its numbers (memory, CPU): shown as such
    gpu_pct: float | None = None  # GPU use, 100 = one engine busy; None: unknown (no GPU data)
    io_read: int | None = None    # bytes read since it started (storage and other I/O as the OS counts it);
    io_write: int | None = None   # bytes written; None: unknown, io_why says why
    io_why: str = ""              # why io_read/io_write are None ("denied": another user's, "n/a": the OS has none)
    io_read_rate: float | None = None   # bytes/s, filled by collect.rates from two snapshots
    io_write_rate: float | None = None
    thread_list: "list[Thread] | None" = None   # its user threads; None: not read (H is off, one thread,
                                                # or the OS refused them)


@dataclass(slots=True)
class Thread:
    """One user thread of a process, for the H view; read only while a collector's want_threads is on."""
    tid: int
    state: str = "?"             # one letter, as Proc.state: R S D Z T I
    cpu_time: float = 0.0        # user + system, seconds
    priority: int = 0
    name: str = ""               # "" when the OS gives none (or it is not cheap to read: Windows)
    cpu_pct: float = 0.0         # filled by collect.rates, like Proc.cpu_pct
    wait: str = ""               # Windows: why a waiting thread waits ("W:UserReq"); "" elsewhere


@dataclass(slots=True)
class Nic:
    """One network interface, for the Network tab (loopback included, marked by its name)."""
    name: str
    addrs: list[str] = field(default_factory=list)   # IPv4 and IPv6 addresses, as text
    up: bool | None = None       # the link is up; None: unknown
    rx: int = 0                  # bytes received since boot
    tx: int = 0                  # bytes sent
    rx_rate: float = 0.0         # bytes/s, filled by collect.rates from two snapshots
    tx_rate: float = 0.0
    speed_mbps: int | None = None  # link speed; None or 0: unknown


@dataclass(slots=True)
class Conn:
    """One socket, for the Connections tab; read only while a collector's want_conns is on."""
    proto: str                   # tcp tcp6 udp udp6
    laddr: str
    lport: int
    raddr: str = ""              # "" (and port 0): not connected
    rport: int = 0
    state: str = ""              # ESTABLISHED LISTEN TIME_WAIT ...; "" for UDP, which has none
    pid: int | None = None       # the owning process; None: not known (another user's: needs root)
    rx: int | None = None        # bytes received / sent on this connection (Linux TCP, from the kernel's
    tx: int | None = None        # tcp_info); None: not given (UDP, Windows, macOS)
    rx_rate: float | None = None   # bytes/s, filled by collect.rates from two snapshots
    tx_rate: float | None = None


@dataclass(slots=True)
class Gpu:
    """One GPU's meter. A field the OS or driver does not give is None; no GPU, no Gpu."""
    name: str
    vendor: str = "other"        # "nvidia" | "amd" | "intel" | "apple" | "other"
    util_pct: float | None = None
    mem_used: int | None = None   # bytes
    mem_total: int | None = None  # bytes (Apple: unified memory, None)


@dataclass(slots=True)
class SystemInfo:
    cpu_pct: list[float] = field(default_factory=list)  # per core, 0..100
    mem_total: int = 0
    mem_used: int = 0
    swap_total: int = 0
    swap_used: int = 0
    load: tuple[float, float, float] | None = None       # None where the OS has none (Windows)
    uptime: float = 0.0                                   # seconds
    tasks: int = 0
    threads: int = 0
    running: int = 0
    net_rx: int = 0              # bytes received since boot, all interfaces but loopback
    net_tx: int = 0              # bytes sent, likewise
    net_ok: bool = False         # the OS gave the counters: False, and the meter is not drawn
    net_rx_rate: float = 0.0     # bytes/s, filled by collect.rates from two snapshots
    net_tx_rate: float = 0.0
    net_at: float = 0.0          # time.monotonic() of the counters' read when it can be older
                                 # than the snapshot (psutil's, read at most once a second); 0: the snapshot's
    gpus: list[Gpu] = field(default_factory=list)         # empty: no GPU known (optional data)
    nics: list[Nic] = field(default_factory=list)         # the Network tab's rows; empty: not known
    conns: list[Conn] | None = None   # the Connections tab's rows; None: not read (want_conns off)
    conns_why: str = ""          # what is missing from conns: "root" (some pids need root), "own" (only
                                 # this user's processes' sockets), "none" (the OS gave nothing), "" (all)
    conns_bytes_why: str = ""    # why Conn.rx/tx are None: "admin" (Windows), "os" (not given), "" (given)


@dataclass(slots=True)
class Snapshot:
    procs: list[Proc]
    system: SystemInfo
    taken: float               # time.monotonic() when taken
    collect_ms: float = 0.0    # how long the collection took
    collector: str = ""        # its name, for the debug overlay
