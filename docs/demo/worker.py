"""A made-up worker for the demo box: holds some memory and keeps one core about --load busy,
with a slow wave so the CPU column moves."""
import argparse, math, threading, time

ap = argparse.ArgumentParser()
ap.add_argument("--load", type=float, default=0.2)
ap.add_argument("--mem", type=int, default=16, help="MiB held")
ap.add_argument("--threads", type=int, default=1)
a = ap.parse_args()
held = bytearray(a.mem << 20)
for i in range(0, len(held), 4096):
    held[i] = 1                      # touched, so it is resident


def spin(phase: float) -> None:
    while True:
        load = max(0.0, min(1.0, a.load * (1 + 0.5 * math.sin(time.time() / 4 + phase))))
        end = time.perf_counter() + 0.1 * load
        while time.perf_counter() < end:
            pass
        time.sleep(0.1 * (1 - load))


for t in range(a.threads - 1):
    threading.Thread(target=spin, args=(t,), daemon=True).start()
spin(0.0)
