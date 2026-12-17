#!/usr/bin/env python3
"""Generate a PCB-style air test: 40x30 mm, Z 0..2, no spindle commands."""
import math
o = ["(PCB-style air test)", "G21 G90 G94 G17 G54", "G0 Z2"]
def path(pts, feed=600):
    o.append(f"G0 X{pts[0][0]:.3f} Y{pts[0][1]:.3f}"); o.append("G1 Z0 F300")
    for x, y in pts[1:]: o.append(f"G1 X{x:.3f} Y{y:.3f} F{feed}")
    o.append("G0 Z2")
# dense curved traces, about 0.2 mm segments
for k in range(3):
    path([(2+i*.2, 4+k*1.5+1.5*math.sin(i*.2/3)) for i in range(181)])
# 45-degree routed traces
for k in range(4):
    d = k*1.2
    path([(2, 12+d), (10, 12+d), (14, 16+d), (26, 16+d), (30, 12+d), (38, 12+d)])
# SOIC pad outlines
for row in (22, 27):
    for i in range(8):
        x = 4 + i*1.27
        path([(x, row), (x+.7, row), (x+.7, row+1.6), (x, row+1.6), (x, row)], 400)
# round pads using full arcs, then drill pecks
holes = [(20+i*2.54, y) for y in (23, 27) for i in range(7)]
for x, y in holes:
    o += [f"G0 X{x+.9:.3f} Y{y:.3f}", "G1 Z0 F300", f"G2 X{x+.9:.3f} Y{y:.3f} I-0.9 J0 F400", "G0 Z2"]
for x, y in holes:
    o += [f"G0 X{x:.3f} Y{y:.3f}", "G1 Z1 F200", "G0 Z1.5", "G1 Z0 F200", "G0 Z2"]
# board outline with rounded corners
o += ["G0 X2 Y0", "G1 Z0 F300", "G1 X38 F600", "G3 X40 Y2 I0 J2", "G1 Y28", "G3 X38 Y30 I-2 J0",
      "G1 X2", "G3 X0 Y28 I0 J-2", "G1 Y2", "G3 X2 Y0 I2 J0", "G0 Z2", "G0 X0 Y0", "G1 Z0 F200"]
open("pcb_test.nc", "w").write("\n".join(o) + "\n")
