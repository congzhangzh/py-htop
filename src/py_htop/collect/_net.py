"""The network counters, summed over every interface but loopback; never raises.

Linux reads /proc/net/dev (parse_proc_net_dev), macOS and Windows ask psutil (psutil_totals).
Both give (rx_bytes, tx_bytes) or None where the OS gives nothing.
"""
from __future__ import annotations

import time


def parse_proc_net_dev(data: bytes) -> tuple[int, int] | None:
    """/proc/net/dev: two header lines, then `name: rx_bytes rx_packets ... (8 fields) tx_bytes ...`.
    Returns the sums over all interfaces but `lo`, or None if no interface line parsed."""
    rx = tx = 0
    seen = False
    for line in data.splitlines():
        name, sep, rest = line.partition(b":")
        if not sep:
            continue
        f = rest.split()
        if len(f) < 9 or not f[0].isdigit() or not f[8].isdigit():
            continue
        seen = True
        if name.strip() == b"lo":
            continue
        rx += int(f[0])
        tx += int(f[8])
    return (rx, tx) if seen else None


def psutil_totals() -> tuple[int, int] | None:
    try:
        import psutil
        rx = tx = 0
        nics = psutil.net_io_counters(pernic=True)
        for name, c in nics.items():
            if name == "lo" or name.startswith("lo0") or "loopback" in name.lower():
                continue
            rx += c.bytes_recv
            tx += c.bytes_sent
        return (rx, tx) if nics else None
    except Exception:
        return None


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
