#!/usr/bin/env python3
"""Stream a G-code file to FluidNC over TCP, with bounds checks.

Coordinates are G54 work coordinates (mm). The whole file is checked before
anything is sent. Ctrl-C, errors or lost replies -> feed hold, then reset.
Without --go it only checks the file.
"""
import argparse, math, re, socket, sys, time
from collections import deque
from square import Fluid

WINDOW = 120  # max unacknowledged bytes
OK_G = {0, 1, 2, 3, 4, 17, 21, 54, 90, 91, 94}
OK_M = {0, 1, 2, 3, 4, 5, 30}

def load(path):
    """Return (lines, bounds, seconds, spindle_used); raise on anything unsupported."""
    pos, mode, absolute, feed = [0.0]*3, 0, True, 0.0
    lo, hi, secs, spindle, out = [0.0]*3, [0.0]*3, 0.0, False, []
    for n, raw in enumerate(open(path), 1):
        l = re.sub(r"\(.*?\)|;.*", "", raw)
        l = re.sub(r"\s+", "", l).upper()
        if not l or l == "%":
            continue
        if not re.fullmatch(r"([A-Z][-+]?(\d+\.?\d*|\.\d+))+", l):
            raise ValueError(f"line {n}: cannot parse {raw.strip()!r}")
        words = [(c, float(v)) for c, v in re.findall(r"([A-Z])([-+.\d]+)", l)]
        w = dict(words)
        dwell = False
        for c, v in words:
            if c == "G":
                if v not in OK_G: raise ValueError(f"line {n}: G{v:g} not supported")
                if v in (0, 1, 2, 3): mode = int(v)
                elif v in (90, 91): absolute = v == 90
                elif v == 4: dwell = True
            elif c == "M":
                if v not in OK_M: raise ValueError(f"line {n}: M{v:g} not supported")
                if v in (3, 4): spindle = True
            elif c == "F": feed = v
            elif c not in "XYZIJPSNT": raise ValueError(f"line {n}: word {c} not supported")
        if len(l) + 1 > WINDOW: raise ValueError(f"line {n}: too long")
        out.append(l)
        if dwell:
            secs += w.get("P", 0); continue
        if not any(a in w for a in "XYZ"):
            if "I" in w or "J" in w: raise ValueError(f"line {n}: arc without endpoint")
            continue
        new = [(w[a] if absolute else p + w[a]) if a in w else p for a, p in zip("XYZ", pos)]
        pts = [new]
        if mode in (2, 3):
            if "I" not in w and "J" not in w: raise ValueError(f"line {n}: arc needs I/J")
            cx, cy = pos[0] + w.get("I", 0), pos[1] + w.get("J", 0)
            r = math.hypot(pos[0]-cx, pos[1]-cy)
            a0 = math.atan2(pos[1]-cy, pos[0]-cx)
            sweep = (math.atan2(new[1]-cy, new[0]-cx) - a0) % (2*math.pi)
            if mode == 2: sweep -= 2*math.pi
            if abs(sweep) < 1e-6 or abs(sweep) > 2*math.pi - 1e-6:
                sweep = 2*math.pi * (1 if mode == 3 else -1)
            pts += [[cx+r*math.cos(a0+sweep*k/90), cy+r*math.sin(a0+sweep*k/90), new[2]] for k in range(91)]
            dist = math.hypot(r*sweep, new[2]-pos[2])
        else:
            dist = math.dist(pos, new)
        if mode and not feed: raise ValueError(f"line {n}: no feed rate")
        secs += dist / (min(feed, 1000) if mode else 1000) * 60
        for p in pts:
            lo = [min(a, b) for a, b in zip(lo, p)]
            hi = [max(a, b) for a, b in zip(hi, p)]
        pos = new
    return out, (lo, hi, pos), secs, spindle

def stop(f):
    """Feed hold, let it decelerate, then reset to flush queued motion."""
    try:
        f.s.sendall(b"!")
        time.sleep(1.5)
        f.s.sendall(b"\x18")
        print("\nHold + reset sent.")
    except OSError:
        print("\nSTOP NOT DELIVERED: cut machine power if it is moving.")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file")
    p.add_argument("--host", default="192.168.1.116")
    p.add_argument("--port", type=int, default=23)
    p.add_argument("--xy", type=float, default=100, help="allowed +/- XY range")
    p.add_argument("--zmin", type=float, default=0)
    p.add_argument("--zmax", type=float, default=5)
    p.add_argument("--spindle", action="store_true", help="allow M3/M4")
    p.add_argument("--go", action="store_true", help="actually run")
    a = p.parse_args()
    lines, (lo, hi, end), secs, spindle = load(a.file)
    print(f"{len(lines)} lines, at least {secs:.0f}s")
    for i, c in enumerate("XYZ"): print(f"  {c}: {lo[i]:.3f} .. {hi[i]:.3f}")
    if min(lo[:2]) < -a.xy or max(hi[:2]) > a.xy or lo[2] < a.zmin or hi[2] > a.zmax:
        sys.exit("Refused: outside the allowed range.")
    if spindle and not a.spindle: sys.exit("Refused: file starts the spindle (use --spindle).")

    f = Fluid(a.host, a.port)
    state, m0 = f.status()
    if state != "Idle": sys.exit(f"Controller is {state}, not Idle.")
    f.s.sendall(b"$#\n")
    g54 = None
    while True:
        l = f.line(5)
        if l.startswith("[G54:"): g54 = [float(v) for v in l[5:-1].split(",")]
        if l.startswith(("[G92:", "[TLO:")) and any(float(v) for v in re.findall(r"-?\d+\.\d+", l)):
            sys.exit(f"Refused: active offset {l}")
        if l == "ok": break
    wpos = [m - g for m, g in zip(m0, g54)]
    print("Work position now:", wpos)
    if max(map(abs, wpos)) > 0.01: sys.exit("Refused: machine is not at work zero.")
    if not a.go:
        print("Check only; add --go to run."); return

    todo, flight, used = deque(lines), deque(), 0
    acked = gaps = 0
    t0 = last_ok = last_status = time.monotonic()
    next_q = shown = 0
    slow_ack = 0.0
    try:
        f.command("G21 G90 G94 G17 G54")
        while True:
            while todo and used + len(todo[0]) + 1 <= WINDOW:
                l = todo.popleft(); f.s.sendall(l.encode() + b"\n")
                flight.append(l); used += len(l) + 1
            now = time.monotonic()
            if now > next_q:
                f.s.sendall(b"?"); next_q = now + 0.2
            if now - last_status > 3: raise TimeoutError("no status for 3s")
            try:
                r = f.line(0.1)
            except TimeoutError:
                continue
            now = time.monotonic()
            if r == "ok":
                if not flight: raise RuntimeError("unexpected ok")
                used -= len(flight.popleft()) + 1; acked += 1
                slow_ack = max(slow_ack, now - last_ok); last_ok = now
            elif r.startswith("error") or "ALARM" in r:
                raise RuntimeError(f"{r} near {flight[0] if flight else '-'}")
            elif r.startswith("<"):
                last_status = now
                state, q = re.match(r"<([^|>]+)\|MPos:([-\d.,]+)", r).groups()
                if state == "Idle":
                    if not todo and not flight: break
                    if acked > 20: gaps += 1
                elif state != "Run": raise RuntimeError(f"unexpected state {r}")
                if now - shown > 10:
                    shown = now
                    print(f"{now-t0:5.0f}s {acked}/{len(lines)} {r}", flush=True)
        _, q = f.status()
        err = max(abs(m - g - e) for m, g, e in zip(q, g54, end))
        print(f"Done in {time.monotonic()-t0:.1f}s; idle samples mid-job: {gaps}; "
              f"longest wait between acks {slow_ack:.2f}s; end position error {err:.3f} mm")
        if err > 0.02: sys.exit("WARNING: ended at the wrong position.")
    except BaseException as e:
        if isinstance(e, SystemExit): raise
        stop(f)
        sys.exit(f"Stopped after {acked} lines: {type(e).__name__} {e}")

if __name__ == "__main__":
    main()
