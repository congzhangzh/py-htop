"""The network counters, summed over every interface but loopback; never raises.

Linux reads /proc/net/dev (parse_proc_net_dev), macOS and Windows ask psutil (psutil_totals).
Both give (rx_bytes, tx_bytes) or None where the OS gives nothing.
"""
from __future__ import annotations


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
