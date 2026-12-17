"""Check a G-code file before any of it is sent, and extract its toolpath."""
import math, re
from timing import ACCEL, RATE, plan

OK_G = {0, 1, 2, 3, 4, 17, 20, 21, 40, 49, 54, 80, 90, 91, 94}
OK_M = {0, 1, 2, 3, 4, 5, 7, 8, 9, 30}
HINT = {"M6": "tool change: export one file per tool", "G81": "drill cycle: export as plain G0/G1 moves",
        "G82": "drill cycle: export as plain G0/G1 moves", "G83": "drill cycle: export as plain G0/G1 moves"}

class GcodeError(ValueError):
    pass

SPLIT = 2.0      # longest straight piece when following a height map (mm)
ARC_TOL = 0.003  # arc flattening error (mm)

def parse(text, start=(0.0, 0.0, 0.0), rate=RATE, accel=ACCEL, max_line=100, surface=None):
    """Coordinates are work mm. `start` is the position the job starts from.

    surface(x, y) -> (z offset, mm outside the scanned area). When given, the
    returned lines are plain absolute-mm G0/G1 moves that follow the surface.
    """
    out, last = [], {"F": None}
    # One entry per path point: commanded position, feed, rapid?, dwell before it.
    track, rates, rapids, waits, wait = [], [], [], [], 0.0
    ends = []   # ends[i] = number of path points after output line i
    def put(s): out.append(s); ends.append(len(path))
    cut, milled = [math.inf, -math.inf]*2, [math.inf, -math.inf]*2   # below Z0 / any G1-G3
    def grow(box, p): return [min(box[0], p[0]), max(box[1], p[0]), min(box[2], p[1]), max(box[3], p[1])]
    def emit(p, rapid, f):
        s = f"G{0 if rapid else 1}X{p[0]:.3f}Y{p[1]:.3f}Z{p[2]:.4f}"
        if not rapid and f != last["F"]: s += f"F{f:.1f}"; last["F"] = f
        put(s)
    def point(p, z, rapid, f):
        nonlocal wait
        path.append([round(p[0], 3), round(p[1], 3), round(p[2], 3), 0 if rapid else 1])
        track.append((p[0], p[1], z)); rates.append(f); rapids.append(rapid); waits.append(wait); wait = 0.0
    pos, mode, absolute, unit, feed = list(start), 0, True, 1.0, 0.0
    lo, hi, spindle = [math.inf]*3, [-math.inf]*3, False
    lines, path, warnings = [], [], []
    for n, raw in enumerate(text.splitlines(), 1):
        def bad(msg): return GcodeError(f"Line {n}: {msg}")
        l = re.sub(r"\s+", "", re.sub(r"\(.*?\)|;.*", "", raw)).upper()
        if not l or l == "%":
            continue
        if re.fullmatch(r"G64(P[\d.]+)?", l):
            warnings.append(f"Line {n}: G64 skipped (FluidNC does its own cornering)")
            continue
        if not re.fullmatch(r"([A-Z][-+]?(\d+\.?\d*|\.\d+))+", l):
            raise bad(f"cannot read {raw.strip()[:60]!r}")
        if len(l) > max_line:
            raise bad("line too long")
        words = [(c, float(v)) for c, v in re.findall(r"([A-Z])([-+.\d]+)", l)]
        w, dwell = dict(words), False
        for c, v in words:
            name = f"{c}{v:g}"
            if c == "G":
                if v not in OK_G: raise bad(f"{name} not supported" + (f" ({HINT[name]})" if name in HINT else ""))
                if v in (0, 1, 2, 3): mode = int(v)
                elif v in (90, 91): absolute = v == 90
                elif v in (20, 21): unit = 25.4 if v == 20 else 1.0
                elif v == 4: dwell = True
            elif c == "M":
                if v not in OK_M: raise bad(f"{name} not supported" + (f" ({HINT[name]})" if name in HINT else ""))
                if v in (3, 4): spindle = True
            elif c not in "XYZIJRFPSNT":
                raise bad(f"{c} word not supported")
        if "F" in w: feed = w["F"] * unit
        lines.append(l)
        if not surface: ends.append(len(path))
        moving = not dwell and any(a in w for a in "XYZ")
        after = []
        if surface:
            if dwell: put(f"G4P{w.get('P', 0):g}")
            else:
                misc = [f"{c}{v:g}" for c, v in words if c in "ST" or (c == "M" and v not in (0, 1, 2, 30))]
                if misc: put("".join(misc))
                after = [f"M{v:g}" for c, v in words if c == "M" and v in (0, 1, 2, 30)]
                if not moving:
                    for s in after: put(s)
        if dwell:
            wait += w.get("P", 0)
            continue
        if not any(a in w for a in "XYZ"):
            if any(a in w for a in "IJR"): raise bad("arc without an end point")
            continue
        new = [((w[a]*unit if absolute else p + w[a]*unit) if a in w else p) for a, p in zip("XYZ", pos)]
        if mode and feed <= 0: raise bad("no feed rate set yet: add one, for example " + l + "F30")
        pts = flat = [new]
        if mode in (2, 3):
            if "R" in w:
                r, dx, dy = w["R"]*unit, new[0]-pos[0], new[1]-pos[1]
                d = math.hypot(dx, dy)
                if d == 0 or d > 2*abs(r) + 0.005: raise bad("impossible R arc")
                h = math.sqrt(max(0, r*r - d*d/4)) * (1 if (mode == 3) == (r > 0) else -1)
                cx, cy = (pos[0]+new[0])/2 - dy/d*h, (pos[1]+new[1])/2 + dx/d*h
            elif "I" in w or "J" in w:
                cx, cy = pos[0] + w.get("I", 0)*unit, pos[1] + w.get("J", 0)*unit
            else:
                raise bad("arc needs I/J or R")
            r = math.hypot(pos[0]-cx, pos[1]-cy)
            if r == 0 or abs(math.hypot(new[0]-cx, new[1]-cy) - r) > max(0.005, r*0.001):
                raise bad("arc start and end radius differ")
            a0 = math.atan2(pos[1]-cy, pos[0]-cx)
            sweep = (math.atan2(new[1]-cy, new[0]-cx) - a0) % (2*math.pi)
            if sweep < 1e-6 or sweep > 2*math.pi - 1e-6: sweep = 0.0
            if mode == 2: sweep -= 2*math.pi
            elif sweep == 0: sweep = 2*math.pi
            k = max(4, min(180, int(abs(sweep)*12)))
            pts = [[cx+r*math.cos(a0+sweep*i/k), cy+r*math.sin(a0+sweep*i/k), pos[2]+(new[2]-pos[2])*i/k]
                   for i in range(1, k)] + [new]
            if surface:
                k = math.ceil(max(abs(sweep)/(2*math.acos(max(0.0, 1-ARC_TOL/r))), abs(r*sweep)/SPLIT, 2))
                flat = [[cx+r*math.cos(a0+sweep*i/k), cy+r*math.sin(a0+sweep*i/k), pos[2]+(new[2]-pos[2])*i/k]
                        for i in range(1, k)] + [new]
        elif surface and mode == 1:
                k = max(1, math.ceil(math.dist(pos[:2], new[:2])/SPLIT))
                flat = [[a+(b-a)*i/k for a, b in zip(pos, new)] for i in range(1, k)] + [new]
        if mode:
            for p in [pos] + pts:
                milled = grow(milled, p)
                if min(pos[2], new[2]) < 0: cut = grow(cut, p)
        if surface:
            low, moved = min(pos[2], new[2]) <= 0, []
            for p in flat:
                dz, outside = surface(p[0], p[1])
                if mode and low and outside > 0.5:
                    raise bad(f"cuts {outside:.1f} mm outside the height map (X{p[0]:.2f} Y{p[1]:.2f})")
                moved.append([p[0], p[1], p[2]+dz])
                point(p, p[2]+dz, mode == 0, feed)
                emit(moved[-1], mode == 0, feed)
            for s in after: put(s)
            for p in moved:
                lo, hi = [min(a, b) for a, b in zip(lo, p)], [max(a, b) for a, b in zip(hi, p)]
        for p in pts:
            lo, hi = [min(a, b) for a, b in zip(lo, p)], [max(a, b) for a, b in zip(hi, p)]
            if not surface: point(p, p[2], mode == 0, feed)
        if not surface: ends[-1] = len(path)
        pos = new
    if not lines: raise GcodeError("The file has no G-code")
    if not path: lo = hi = list(start)
    tf, tr = plan(start, track, rates, rapids, waits, rate, accel)
    secs = (tf[-1] + tr[-1] if path else 0.0) + wait
    return {"track": track, "ends": ends, "tf": tf, "tr": tr, "lines": out if surface else lines, "area": next((b for b in (cut, milled) if b[0] < b[1] and b[2] < b[3]), None), "lo": lo, "hi": hi, "seconds": secs, "spindle": spindle,
            "warnings": warnings[:20], "path": path, "end": pos}
