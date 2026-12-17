"""Tiny fake FluidNC for tests: motion x20 speed, probe contact at machine Z-2."""
import math, re, socket, sys, threading, time
L = socket.socket(); L.setsockopt(1, 2, 1); L.bind(("127.0.0.1", 2325)); L.listen()
M = {"pos": [0., 0., 0.], "g54": [0., 0., 0.]}; SPEED = 20; ACC = {a: "25.000" for a in "xyz"}; RATE = {a: "1000.000" for a in "xyz"}; W = {"warp": 0, "touch": 0, "depth": [], "hole": 0}
surf = lambda x, y: -2 + W["warp"]*(0.01*x - 0.006*y + 0.0001*x*y) - (9 if W["hole"] and x > 15 else 0)
def serve(c):
    q, buf, pend, end, held, alarm, jog = [], b"", [], 0, False, False, False; ov = [100, 100]
    tx = lambda s: c.sendall(s.encode() + b"\r\n"); c.setblocking(False)
    while True:
        t = time.time()
        while q and q[0][0] <= t and not held: M["pos"] = q.pop(0)[1]
        while pend and len(q) < 16 and not held:
            l = pend[0]; last = q[-1][1] if q else M["pos"]; n = last[:]
            if l == "$#":
                for k, v in (("G54", M["g54"]), ("G92", [0.]*3), ("TLO", [0.]*3)): tx(f"[{k}:" + ",".join(f"{x:.3f}" for x in v) + "]")
            elif l.startswith("$/axes/"):
                if "=" in l: (RATE if "max" in l else ACC)[l[7]] = l.split("=")[1]
                else: tx(l + "=" + (RATE if "max" in l else ACC)[l[7]])
            elif l == "DIE": c.close(); return
            elif l == "$X": alarm = False
            elif l.startswith("SIM"):
                k, v = l[3:].split("=")
                if k == "touch": W["touch"] = time.time() + float(v)
                elif k == "feeds": tx("[FEEDS " + " ".join(sorted(W.get("feeds", []))) + "]"); W["feeds"] = set()
                elif k == "reboot": M["pos"], M["g54"] = [0.]*3, [0.]*3; ACC.update(x="25.000", y="25.000", z="25.000"); RATE.update(x="1000.000", y="1000.000", z="1000.000")
                elif k == "depth": tx("[DEPTH:%.4f:%.4f:%d]" % (min(W["depth"] or [0]), max(W["depth"] or [0]), len(W["depth"]))); W["depth"] = []
                else: W[k] = float(v)
            elif alarm: pend.pop(0); tx("error:9"); continue
            elif "G99" in l: pend.pop(0); tx("error:20"); continue
            else:
                w = {a: float(v) for a, v in re.findall(r"([XYZ])([-\d.]+)", l)}
                if "G10" in l:
                    if q: time.sleep(.001); break
                    for a, v in w.items():
                        i = "XYZ".index(a); M["g54"][i] = M["pos"][i] - v if "L20" in l else v
                else:
                    if "G38" in l and q: time.sleep(.001); break   # probing waits for queued motion
                    off = [0]*3 if "G53" in l else M["g54"]
                    for a, v in w.items(): n["XYZ".index(a)] = v + off["XYZ".index(a)]
                    if "G38" in l:
                        time.sleep(.06); W.setdefault("feeds", set()).add(("X" if abs(n[0]-last[0]) > .01 else "") + ("Y" if abs(n[1]-last[1]) > .01 else "") + l.split("F")[-1]) if "G38.3" in l else None; sz = surf(n[0], n[1]); hit = n[2] <= sz; n[2] = max(n[2], sz); M["pos"] = n
                        tx("[PRB:" + ",".join(f"{x:.3f}" for x in n) + f":{int(hit)}]")
                        if not hit and "G38.2" in l: alarm = True; pend.pop(0); tx("ALARM:5"); continue
                    elif n != last:
                        if l.startswith("G1") and n[2] < surf(*n[:2]): W["depth"].append(surf(*n[:2]) - n[2])
                        jog = l.startswith("$J"); end = max(t, end) + math.dist(n, last)/600*60/SPEED; q.append((end, n))
            pend.pop(0); tx("ok")
        try: d = c.recv(999)
        except BlockingIOError: time.sleep(.001); continue
        except OSError: return
        if not d: return
        for ch in d:
            if ch == 63: tx("<%s|MPos:%.3f,%.3f,%.3f|FS:0,0|Ov:%d,%d,100%s>" % ("Alarm" if alarm else "Hold:0" if held else ("Jog" if jog else "Run") if q else "Idle", *M["pos"], *ov, "|Pn:P" if time.time() < W["touch"] else ""))
            elif ch == 33: held = bool(q) or held
            elif ch == 126: held = False
            elif ch == 24: held = False; q, pend, buf, end = [], [], b"", 0; tx("Grbl 4.0 [sim]")
            elif ch in (0x91, 0x92, 0x93, 0x94): ov[0] = max(10, min(200, ov[0] + {0x91: 10, 0x92: -10, 0x93: 1, 0x94: -1}[ch]))
            elif ch in (0x95, 0x96, 0x97): ov[1] = {0x95: 100, 0x96: 50, 0x97: 25}[ch]
            elif ch == 0x85: q = []; end = 0
            elif ch == 10: pend.append(buf.decode()); buf = b""
            elif ch < 128: buf += bytes([ch])
def listen(L):
    while True:
        c, _ = L.accept(); threading.Thread(target=serve, args=(c,), daemon=True).start()
def web():   # second machine also answers the network search
    H = socket.socket(); H.setsockopt(1, 2, 1); H.bind(("127.0.0.2", 8098)); H.listen()
    while True:
        c, _ = H.accept(); c.recv(999); c.sendall(b"HTTP/1.1 200 OK\r\n\r\nFW version: FluidNC v4.0.1 # hostname:second # axis:3"); c.close()
L2 = socket.socket(); L2.setsockopt(1, 2, 1); L2.bind(("127.0.0.2", 2325)); L2.listen()
threading.Thread(target=listen, args=(L2,), daemon=True).start(); threading.Thread(target=web, daemon=True).start(); listen(L)
