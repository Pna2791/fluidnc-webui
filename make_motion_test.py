#!/usr/bin/env python3
"""XY-only motion + link test: big strokes, then ~10 min of 0.2 mm segments at F600."""
import math
o = ["G21 G90 G94 G17 G54", "G1 X40 F1000", "G1 X-40", "G1 X0", "G1 Y40", "G1 Y-40", "G1 Y0", "G1 X35 F600"]
a = dist = 0.0
while dist < 5900:
    r = 35 + 5*math.sin(a/5)          # radius drifts 30..40 mm
    a += 0.2/r; dist += 0.2
    r = 35 + 5*math.sin(a/5)
    o.append(f"G1 X{r*math.cos(a):.3f} Y{r*math.sin(a):.3f}")
o += ["G1 X0 Y0 F600"]
open("motion_test.nc", "w").write("\n".join(o) + "\n")
