#!/usr/bin/env python3
"""Measure G-code lines/s to FluidNC without motion.

Sends G1 lines targeting the current position (zero-length moves). Refuses to
run unless the controller is Idle, at G54 work zero, with no G92/TLO offset.
"""
import re, socket, sys, time
from square import Fluid

f = Fluid(sys.argv[1] if len(sys.argv) > 1 else "192.168.1.116",
          int(sys.argv[2]) if len(sys.argv) > 2 else 23)
f.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
state, m0 = f.status()
if state != "Idle": sys.exit(f"Controller is {state}; not testing.")
f.s.sendall(b"$#\n"); g54 = None
while (l := f.line(5)) != "ok":
    if l.startswith("[G54:"): g54 = [float(v) for v in l[5:-1].split(",")]
    if l.startswith(("[G92:", "[TLO:")) and any(float(v) for v in re.findall(r"-?\d+\.\d+", l)):
        sys.exit(f"Offset active: {l}")
if g54 is None or max(abs(a-b) for a, b in zip(m0, g54)) > 0.001:
    sys.exit("Not at work zero; these lines would cause motion.")
f.command("G21 G90 G94 G17 G54")
LINE = b"G1 X0.000 Y0.000 F600\n"

def run(window, n):
    """window = max unacknowledged lines"""
    sent = acked = 0; t0 = last = time.monotonic(); worst = 0
    while acked < n:
        k = min(window - (sent - acked), n - sent)
        if k > 0: f.s.sendall(LINE * k); sent += k
        while True:
            l = f.line(5)
            if l == "ok":
                now = time.monotonic(); worst = max(worst, now-last); last = now; acked += 1
            elif l.startswith("error") or "ALARM" in l: sys.exit(l)
            if b"\n" not in f.buf: break
    dt = time.monotonic() - t0
    print(f"{window:3} lines ({window*len(LINE):4} bytes) in flight: {n/dt:7.0f} lines/s "
          f"{n*len(LINE)/dt/1024:6.1f} KiB/s  longest gap {worst*1000:4.0f} ms", flush=True)

print(f"Line length {len(LINE)} bytes")
for w, n in ((1, 200), (5, 1000), (10, 2000), (20, 3000), (40, 3000)):
    for _ in range(2): run(w, n)
state, m1 = f.status()
print("State", state, "- position unchanged:", m0 == m1)
