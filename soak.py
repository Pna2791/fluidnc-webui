#!/usr/bin/env python3
"""Steady-rate, no-motion link test (zero-length G1 lines). Stops at first fault."""
import re, sys, time
from square import Fluid
RATE, SECS, WINDOW = 50, float(sys.argv[1]) if len(sys.argv) > 1 else 600, 5
LINE = b"G1 X0.000 Y0.000 F600\n"
f = Fluid("192.168.1.116", 23)

def query(c):
    f.s.sendall(c + b"\n"); out = []
    while (l := f.line(5)) != "ok": out.append(l)
    return out

state, m0 = f.status()
off = query(b"$#")
g54 = next([float(v) for v in l[5:-1].split(",")] for l in off if l.startswith("[G54:"))
if state != "Idle" or max(abs(a-b) for a, b in zip(m0, g54)) > 0.001 or any(
        l.startswith(("[G92:", "[TLO:")) and any(float(v) for v in re.findall(r"-?\d+\.\d+", l)) for l in off):
    sys.exit(f"Not idle at work zero: {state} {m0} {g54}")
f.command("G21 G90 G94 G17 G54")
sent = acked = late = 0; waits = []; pend = []
t0 = time.monotonic(); next_q = 0; last_st = t0; mark = 60
try:
    while True:
        now = time.monotonic(); el = now - t0
        if el >= SECS and not pend: break
        while el < SECS and len(pend) < WINDOW and sent < el * RATE:
            f.s.sendall(LINE); pend.append(now); sent += 1
        if now > next_q: f.s.sendall(b"?"); next_q = now + 0.5
        if now - last_st > 5: raise TimeoutError("no status for 5s")
        if pend and now - pend[0] > 5: raise TimeoutError("no ok for 5s")
        try: l = f.line(0.005)
        except TimeoutError: continue
        if l == "ok": waits.append(time.monotonic() - pend.pop(0)); acked += 1
        elif l.startswith("<"):
            last_st = time.monotonic()
            if not l.startswith("<Idle"): raise RuntimeError(l)
        elif l.startswith("error") or "ALARM" in l or "Grbl" in l: raise RuntimeError(l)
        if el > mark:
            print(f"{el:4.0f}s {acked} ok, {acked/el:.1f}/s, worst reply {max(waits)*1000:.0f} ms", flush=True); mark += 60
    res = "PASS"
except Exception as e:
    res = f"FAULT at {time.monotonic()-t0:.1f}s: {type(e).__name__} {e}"
dt = time.monotonic() - t0; w = sorted(waits) or [0]
print(f"{res}\n{acked} ok in {dt:.1f}s = {acked/dt:.1f}/s; reply median {w[len(w)//2]*1000:.0f} ms, "
      f"99% {w[int(len(w)*.99)]*1000:.0f} ms, max {w[-1]*1000:.0f} ms, over 300 ms: {sum(x>.3 for x in w)}")
if res == "PASS":
    print("Position unchanged:", f.status()[1] == m0)
    print("No reboot (feed still F600):", any("F600" in l for l in query(b"$G")))
