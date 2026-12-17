"""Estimate motion time the way the controller plans it (acceleration, corners, look-ahead)."""
import math

JUNCTION, BLOCKS = 0.01, 16          # mm, planner blocks: from the FluidNC config
RATE, ACCEL = (1000.0,)*3, (25.0,)*3  # mm/min and mm/s2 per axis, used until the controller reports its own

def plan(start, track, rates, rapid, waits, rate=RATE, accel=ACCEL):
    """Return cumulative (feed seconds, rapid seconds) at each point of the track."""
    n, prev = len(track), start
    L, V, A, U = [0.0]*n, [0.0]*n, [min(accel)]*n, [None]*n
    for i, p in enumerate(track):
        d = [b-a for a, b in zip(prev, p)]
        l = L[i] = math.hypot(*d)
        prev = p
        if l < 1e-6: L[i] = 0.0; continue
        u = U[i] = [c/l for c in d]
        top = min(r/abs(c) for r, c in zip(rate, u) if abs(c) > 1e-9)
        V[i] = (top if rapid[i] else min(rates[i], top))/60
        A[i] = min(a/abs(c) for a, c in zip(accel, u) if abs(c) > 1e-9)
    idx = [i for i in range(n) if L[i]]
    entry = {}
    before, ahead, hi = None, 0.0, 0
    for k, i in enumerate(idx):
        while hi < min(len(idx), k+BLOCKS-1): ahead += L[idx[hi]]; hi += 1
        if before is None or waits[i]: v = 0.0
        else:
            c = -sum(a*b for a, b in zip(U[before], U[i]))
            if c > 0.999999: v = 0.0
            else:
                s = math.sqrt(max(0.0, (1-c)/2))
                v = math.inf if s > 0.999999 else math.sqrt(min(accel)*JUNCTION*s/(1-s))
            v = min(v, V[i], V[before], math.sqrt(2*A[i]*ahead))
        entry[i] = v
        ahead -= L[i]; before = i
    out = 0.0
    for i in reversed(idx):
        entry[i] = min(entry[i], math.sqrt(out*out + 2*A[i]*L[i])); out = entry[i]
    T, v0 = [0.0]*n, 0.0
    for k, i in enumerate(idx):
        v0 = min(v0, entry[i])
        nxt = entry[idx[k+1]] if k+1 < len(idx) else 0.0
        v1 = min(nxt, math.sqrt(v0*v0 + 2*A[i]*L[i]))
        top = min(V[i], math.sqrt((2*A[i]*L[i] + v0*v0 + v1*v1)/2))
        ramp = (2*top*top - v0*v0 - v1*v1)/(2*A[i])
        T[i] = (2*top-v0-v1)/A[i] + max(0.0, L[i]-ramp)/top
        v0 = v1
    F, R, f, r = [], [], 0.0, 0.0
    for i in range(n):
        if rapid[i]: r += T[i]; f += waits[i]
        else: f += T[i] + waits[i]
        F.append(f); R.append(r)
    return F, R
