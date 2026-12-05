"""The network counters, summed over every interface but loopback; never raises.

Linux reads /proc/net/dev (parse_proc_net_dev), macOS and Windows ask psutil (psutil_totals).
Both give (rx_bytes, tx_bytes) or None where the OS gives nothing.
"""
from __future__ import annotations

import time


def is_loopback(name: str) -> bool:
    return name == "lo" or name.startswith("lo0") or "loopback" in name.lower()


def totals_of(pernic: dict[str, tuple[int, int]] | None) -> tuple[int, int] | None:
    """The meter's sums over the per-interface counters, loopback left out; None if none given."""
    if not pernic:
        return None
    rx = tx = 0
    for name, (r, t) in pernic.items():
        if not is_loopback(name):
            rx += r
            tx += t
    return rx, tx


def parse_proc_net_dev_pernic(data: bytes) -> dict[str, tuple[int, int]] | None:
    """/proc/net/dev: two header lines, then `name: rx_bytes rx_packets ... (8 fields) tx_bytes ...`.
    Returns {name: (rx_bytes, tx_bytes)} for every interface (loopback too), or None if no
    interface line parsed."""
    out: dict[str, tuple[int, int]] = {}
    for line in data.splitlines():
        name, sep, rest = line.partition(b":")
        if not sep:
            continue
        f = rest.split()
        if len(f) < 9 or not f[0].isdigit() or not f[8].isdigit():
            continue
        out[name.strip().decode("utf-8", "replace")] = (int(f[0]), int(f[8]))
    return out or None


def parse_proc_net_dev(data: bytes) -> tuple[int, int] | None:
    """The sums over all interfaces but `lo` (or None if no interface line parsed)."""
    pernic = parse_proc_net_dev_pernic(data)
    if pernic is None:
        return None
    return totals_of({k: v for k, v in pernic.items() if k != "lo"}) or (0, 0)


def psutil_pernic() -> dict[str, tuple[int, int]] | None:
    """{name: (rx, tx)} from psutil, loopback included; None where psutil gives nothing."""
    try:
        import psutil
        c = psutil.net_io_counters(pernic=True)
        return {n: (v.bytes_recv, v.bytes_sent) for n, v in c.items()} or None
    except Exception:
        return None


def psutil_totals() -> tuple[int, int] | None:
    global _pernic
    _pernic = psutil_pernic()
    return totals_of(_pernic)


_pernic: dict[str, tuple[int, int]] | None = None   # the per-interface counters of the last read
EVERY = 0.4          # seconds between two reads of psutil's counters: under --screen's 0.5 s between its two frames
_last: tuple[tuple[int, int] | None, float] | None = None


def psutil_totals_cached(read=psutil_totals, now=time.monotonic) -> tuple[tuple[int, int] | None, float]:
    """(psutil_totals(), when it was read), read at most once per EVERY seconds.

    One psutil.net_io_counters(pernic=True) costs ~2.4 ms on Windows (CI's bench gate: the
    collector's lead over psutil fell from 423x to 59x when it ran on every refresh). The app
    refreshes every 1.5 s, so a read every EVERY seconds keeps the meter right and the collector fast;
    collect.rates divides by the time between the two reads, not between the two snapshots."""
    global _last
    t = now()
    if _last is None or t - _last[1] >= EVERY:
        _last = (read(), t)
    return _last


def pernic_cached() -> dict[str, tuple[int, int]] | None:
    """The per-interface counters of the read psutil_totals_cached() last made."""
    return _pernic


# -- the interfaces' list: names, addresses, link state and speed (the Network tab) ---------------
LIST_EVERY = 5.0     # seconds between two listings: psutil's net_if_stats + net_if_addrs are ~0.2 to 2 ms
_listed: tuple[dict, float] | None = None


def psutil_listing() -> dict[str, tuple[list[str], bool | None, int | None]]:
    """{name: (addresses, up, speed in Mbit/s)} from psutil; {} on any failure."""
    try:
        import socket

        import psutil
        out: dict[str, tuple[list[str], bool | None, int | None]] = {}
        for name, a in psutil.net_if_addrs().items():
            addrs = [x.address.split("%", 1)[0] for x in a if x.family in (socket.AF_INET, socket.AF_INET6)]
            out[name] = (addrs, None, None)
        for name, st in psutil.net_if_stats().items():
            addrs = out.get(name, ([], None, None))[0]
            out[name] = (addrs, bool(st.isup), st.speed or None)
        return out
    except Exception:
        return {}


def listing_cached(read=psutil_listing, now=time.monotonic) -> dict:
    global _listed
    t = now()
    if _listed is None or t - _listed[1] >= LIST_EVERY:
        _listed = (read(), t)
    return _listed[0]


def make_nics(pernic: dict[str, tuple[int, int]] | None, listing: dict | None) -> list:
    """The Nic rows: every interface with counters (else every listed one), sorted by name.
    Never raises."""
    from py_htop.model import Nic
    try:
        listing = listing or {}
        names = sorted(pernic) if pernic else sorted(listing)
        out = []
        for n in names:
            addrs, up, speed = listing.get(n, ([], None, None))
            rx, tx = (pernic or {}).get(n, (0, 0))
            out.append(Nic(name=n, addrs=list(addrs), up=up, rx=rx, tx=tx, speed_mbps=speed))
        return out
    except Exception:
        return []
