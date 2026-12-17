"""End-to-end checks over HTTP against the simulator. Never point this at a real machine."""
import json, time, urllib.request, urllib.error
B = "http://127.0.0.1:8099"; fails = 0
def call(u, b=None, m="POST", h={}):
    d = b if isinstance(b, bytes) else json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(B+u, d, {"Content-Type": "application/json", **h}, method=m)) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
def ok(name, c, extra=""):
    global fails; fails += not c; print("PASS" if c else "FAIL", name, "" if c else extra)
import asyncio, websockets
def snap():
    async def f():
        async with websockets.connect(B.replace("http", "ws")+"/ws") as w: return json.loads(await w.recv())
    time.sleep(.45); return asyncio.run(f())
def wait(p, t=60):
    e = time.time()+t
    while time.time() < e:
        s = snap()
        if p(s): return s
    return snap()
idle = lambda s: s["state"] == "Idle"
put = lambda n, t: call("/api/files/"+n, t.encode(), "PUT")
ok("starts offline", not snap()["online"])
ok("foreign origin blocked", call("/api/connect", h={"Origin": "http://evil.example"})[0] == 403)
ok("rebinding host blocked", call("/api/connect", h={"Host": "evil.example"})[0] == 403)
ok("path traversal blocked", call("/api/files/..%2Fsettings.json/check", m="GET")[0] in (404, 409))
ok("connect", call("/api/connect")[0] == 200); s = wait(idle); ok("max speed and acceleration read", s["rate"] == [1000]*3 and s["accel"] == [25]*3, (s["rate"], s["accel"]))
ac = lambda **k: call("/api/motion", {"rate": [1200, 1100, 900], "accel": [40, 35, 20], **k})
ok("accel out of range refused", ac(accel=[5000, 35, 20])[0] == 422); r = ac(); ok("accel set and read back", r[0] == 200 and snap()["accel"] == [40, 35, 20] and snap()["rate"] == [1200, 1100, 900], (r, snap()["accel"]))
ok("accel saved", ac(remember=True)[0] == 200 and snap()["savedMotion"] == [[1200, 1100, 900], [40, 35, 20]])
for _ in range(3): r = call("/api/jog", {"axis": "X", "dist": 10, "feed": 1000})
s = wait(idle); ok("rapid jogs add up", s["mpos"][0] == 30, s["mpos"])
for _ in range(2): r = call("/api/jog", {"axis": "X", "dist": 50, "feed": 1000})
ok("jog past limit refused", r[0] == 409, r); wait(idle)
call("/api/zero", {"axes": "XY"}); s = snap(); ok("zero XY", s["wpos"][:2] == [0, 0], s["wpos"])
put("far.nc", "G1 X50 F500"); r = call("/api/start", {"name": "far.nc"}); ok("job checks machine limits with offset", r[0] == 409 and "allowed X" in r[1]["error"], r)
call("/api/jog", {"axis": "X", "dist": -50, "feed": 1000}); wait(idle); call("/api/jog", {"axis": "X", "dist": -30, "feed": 1000}); wait(idle); call("/api/zero", {"axes": "XY"})
put("spin.nc", "M3 S1000\nG1 X1 F100"); ok("spindle needs confirmation", call("/api/start", {"name": "spin.nc"})[0] == 409)
for n, t in (("tool", "M6 T1"), ("drill", "G81 X1 Z-1 R1 F10"), ("nofeed", "G1 X1"), ("g92", "G92 X0"), ("junk", "hello")):
    put(n+".nc", t); ok("refuses "+n, call(f"/api/files/{n}.nc/check", m="GET")[0] == 409)
put("arcs.nc", "G20 G90\nG0 X1\nG2 X0 Y0 R0.5 F20\nG21 G91 G1 X5 F500\nG90 G3 X5 Y0 I-5 J0"); r = call("/api/files/arcs.nc/check", m="GET")
ok("inch, R arc, full circle bounds", r[0] == 200 and abs(r[1]["hi"][0]-25.4) < .01 and r[1]["lo"][0] < -4.99, r[1] if r[0] != 200 else (r[1]["lo"], r[1]["hi"]))
put("pcb.nc", open("../pcb_test.nc").read())
ok("start pcb", call("/api/start", {"name": "pcb.nc"})[0] == 200)
ok("accel refused during job", ac()[0] == 409)
ok("jog refused during job", call("/api/jog", {"axis": "X", "dist": 1, "feed": 100})[0] == 409)
ok("console refused during job", call("/api/command", {"text": "G0 X1"})[0] == 409)
for k, v in (("feed", 137), ("feed", 55), ("rapid", 25)): ok(f"override {k} {v}", call("/api/override", {"kind": k, "value": v})[0] == 200)
s = snap(); ok("overrides live during job", s["ov"][:2] == [55, 25] and s["job"]["status"] == "running", s["ov"])
call("/api/override", {"kind": "feed", "value": 80}); call("/api/override", {"kind": "feed", "value": 10, "relative": True}); ok("quick relative override", snap()["ov"][0] == 90)
ok("bad override refused", call("/api/override", {"kind": "feed", "value": 500})[0] == 409)
r = call("/api/files/pcb.nc/text", m="GET"); ok("editor text", r[1]["text"].startswith("(PCB"))
s = snap(); jp = call("/api/jobpath", m="GET")[1]
ok("ran < buffered < total, time left", 0 < s["job"]["ran"] <= s["job"]["sent"] < len(jp["path"]) and s["job"]["left"] > 0 and jp["id"] == s["job"]["id"], (s["job"], len(jp["path"])))
time.sleep(.5); call("/api/rt/pause"); s = snap(); ok("pause", s["state"] == "Hold:0", s["state"]); a = s["job"]["acked"]; l0 = snap()["job"]["left"]; time.sleep(1); ok("time left holds while paused", snap()["job"]["left"] == l0); ok("held: no progress", snap()["job"]["acked"] == a)
call("/api/rt/resume"); s = wait(lambda s: s["job"]["status"] != "running"); ok("pcb done", s["job"]["status"] == "done" and s["job"]["acked"] == s["job"]["total"] >= 834 and s["wpos"][:2] == [0, 0], s["job"])
call("/api/start", {"name": "pcb.nc"}); time.sleep(1); call("/api/stop"); s = wait(idle, 5); ok("stop", s["job"]["status"] == "failed" and idle(s), s["job"])
ok("cancel needs a job", call("/api/cancel")[0] == 409)
call("/api/start", {"name": "pcb.nc"}); time.sleep(.6); call("/api/rt/pause"); z = snap()["mpos"][2]; r = call("/api/cancel"); s = wait(idle, 5); ok("cancel paused job, lift only up", r[0] == 200 and s["job"]["status"] == "cancelled" and z <= s["mpos"][2] <= z+5 and s["mpos"][2] >= 1.99, (r, z, s["mpos"], s["job"]))
a = s["mpos"]; time.sleep(1); ok("nothing moves after stop", snap()["mpos"] == a)
call("/api/jog", {"axis": "Z", "dist": round(-snap()["mpos"][2], 3), "feed": 1000}); wait(idle)
ok("jog works after stop", call("/api/jog", {"axis": "Z", "dist": 1, "feed": 100})[0] == 200); wait(idle)
ok("untested probe refused", call("/api/probe", {"dist": 5, "feed": 50, "thickness": 0, "retract": 2})[0] == 409)
cmd = lambda t: call("/api/command", {"text": t})
cmd("SIMtouch=1"); time.sleep(1.6); ok("probe touch seen", snap()["probeSeen"])
r = call("/api/probe", {"dist": 5, "feed": 50, "thickness": 1.5, "retract": 2}); wait(idle); s = snap(); ok("probe", r[0] == 200 and abs(s["wpos"][2]-3.5) < .002 and abs(s["mpos"][2]) < .002, (r, s["wpos"], s["mpos"]))
r = call("/api/probe", {"dist": 0.5, "feed": 50, "thickness": 0, "retract": 1}); s = snap(); ok("missed probe -> alarm, zero kept", r[0] == 409 and s["state"] == "Alarm" and abs(s["wpos"][2]-s["mpos"][2]-3.5) < .002, (r, s))
call("/api/unlock"); ok("unlock", idle(snap()))
# height map on a warped board
s = snap(); call("/api/jog", {"axis": "Z", "dist": round(-s["mpos"][2], 3), "feed": 1000}); wait(idle); s = snap(); wx = s["mpos"][0]-s["wpos"][0]
cmd("SIMwarp=1"); area = dict(x0=0, x1=40, y0=0, y1=30, step=10, down=5, dev=1, clear=1.5, feed=50)
ok("travel defaults to machine max", snap()["travel"] == [1200, 1100], snap()["travel"])
call("/api/travel", {"x": 900, "y": 400})
ok("scan outside limits refused", call("/api/scan", {**area, "x1": 400})[0] == 409)
ok("scan starts", call("/api/scan", area)[0] == 200); ok("jog refused during scan", call("/api/jog", {"axis": "X", "dist": 1, "feed": 100})[0] == 409)
call("/api/travel", {"x": 650, "y": 400}); ok("travel speed changes during scan", snap()["travel"] == [650, 400] and snap()["scan"]["status"] == "running"); pm = call("/api/mesh", m="GET")[1]["mesh"]; ok("map fills in live", pm and len(pm["xs"]) == 5 and None in pm["z"][-1])
ar = call("/api/files/pcb.nc/check", m="GET")[1]["area"]; ok("area from file", ar == [0, 40, 0, 30], ar)
s = wait(lambda s: s["scan"]["status"] != "running"); ok("scan done", s["scan"]["status"] == "done" and s["scan"]["done"] == 20 and s["mesh"] and not s["meshProblem"], s["scan"])
put("cut.nc", "G21 G90\nG0 Z2\nG0 X1 Y1\nG1 Z-0.1 F100\nG1 X39 Y29 F600\nG1 X39 Y5\nG2 X29 Y5 I-5 J0\nG91\nG1 X-20\nG90\nG0 Z2\nG0 X0 Y0\nM2")
async def lastlog():
    async with websockets.connect(B.replace("http", "ws")+"/ws") as w: return json.loads(await w.recv())["log"]
wait(idle); cmd("SIMfeeds=0"); fl = [e["m"] for e in asyncio.run(lastlog()) if "FEEDS" in e["m"]][-1]; ok(f"X and Y hops use their own speed {fl}", "X650" in fl and "Y400" in fl)
call("/api/travel", {"x": 6000, "y": 6000}); ok("travel max", snap()["travel"] == [1200, 1100])
def depth():
    cmd("SIMdepth=0"); s = None
    async def f():
        async with websockets.connect(B.replace("http", "ws")+"/ws") as w: return json.loads(await w.recv())
    return [e["m"] for e in asyncio.run(f())["log"] if "DEPTH" in e["m"]][-1].strip("[]").split(":")[1:]
r = call("/api/start", {"name": "cut.nc", "mesh": True}); s = wait(lambda s: s["job"]["status"] != "running"); d = depth()
ok(f"cut depth follows warp (0.1 wanted, got {d[0]}..{d[1]}, {d[2]} moves)", r[0] == 200 and s["job"]["status"] == "done" and abs(float(d[0])-.1) < .004 and abs(float(d[1])-.1) < .004, (r, s["job"]))
wait(idle); call("/api/start", {"name": "cut.nc"}); wait(lambda s: s["job"]["status"] != "running"); d2 = depth(); ok(f"without map the depth is wrong ({d2[0]}..{d2[1]})", float(d2[1])-float(d2[0]) > .1)
wait(idle); call("/api/jog", {"axis": "X", "dist": 7, "feed": 1000}); s = wait(idle)
import subprocess
def restart(): subprocess.run(["docker", "restart", "cnc-webui-test"], capture_output=True); time.sleep(3); call("/api/connect"); return wait(idle)
s2 = restart(); ok("map survives UI restart", s2["mesh"] and not s2["meshProblem"] and s2["mpos"] == s["mpos"], (s2["mesh"], s2["meshProblem"], s2["log"][-3:]))
r = call("/api/start", {"name": "cut.nc", "mesh": True}); wait(lambda s: s["job"] and s["job"]["status"] != "running"); d = depth(); ok(f"depth right after UI restart ({d[0]}..{d[1]})", r[0] == 200 and abs(float(d[0])-.1) < .004 and abs(float(d[1])-.1) < .004, r)
cmd("SIMtouch=1"); time.sleep(1.5); wait(idle)
put("long.nc", "G21 G90\nG0 Z2\nG0 X1 Y1\nG1 Z-0.1 F100\n" + "\n".join(f"G1 X{39 if i%2 else 1} Y{1+i*.5} F300" for i in range(50)) + "\nG0 Z2\nG0 X0 Y0"); wait(idle)
call("/api/start", {"name": "long.nc", "mesh": True}); r = call("/api/depth", {"delta": -0.05}); ok("depth adjust", r[0] == 200 and snap()["job"]["adj"] == -0.05, r); bad = [call("/api/depth", {"delta": -0.1})[0] for _ in range(5)]; ok("depth adjust capped", bad[-1] == 409, bad); call("/api/depth", {"delta": 0}); call("/api/depth", {"delta": -0.05})
s = wait(lambda s: s["job"]["status"] != "running"); d = depth(); ok(f"depth adjust cuts deeper ({d[0]}..{d[1]})", s["job"]["status"] == "done" and abs(float(d[0])-.1) < .004 and float(d[1]) > .145, (d, s["job"]))
ok("no depth adjust without a job", call("/api/depth", {"delta": 0.01})[0] == 409); wait(idle)
z0 = snap()["mpos"][2]; r = call("/api/trace", {"name": "cut.nc", "height": 5, "feed": 1000}); s = wait(idle); ok("trace lifts to 5 mm and returns", r[0] == 200 and abs(s["wpos"][2]-5) < .01 and s["wpos"][:2] == [0, 0], (r, s["wpos"]))
call("/api/jog", {"axis": "X", "dist": 5, "feed": 1000}); wait(idle); call("/api/jog", {"axis": "Z", "dist": -4, "feed": 1000}); wait(idle); call("/api/gotozero", {"feed": 1000}); s = wait(idle); ok("go to zero lifts first", s["wpos"][0] == 0 and abs(s["wpos"][2]-5) < .01, s["wpos"])
h = call("/api/history", m="GET")[1]; ok("history", h[0]["name"] == "long.nc" and {"done", "cancelled", "failed"} <= {e["status"] for e in h}, h[:2])
put("wide.nc", "G0 Z2\nG1 Z-0.1 F100\nG1 X45 F600"); r = call("/api/start", {"name": "wide.nc", "mesh": True}); ok("cut outside map refused", r[0] == 409 and "outside the height map" in r[1]["error"], r)
cmd("G10 L20 P1 Z0"); r = call("/api/start", {"name": "cut.nc", "mesh": True}); ok("changed Z zero blocks map", r[0] == 409 and "Z zero" in r[1]["error"], r)
wait(idle); r = call("/api/probe", {"dist": 5, "feed": 50, "thickness": 0, "retract": 2}); wait(idle); ok("re-probing Z (tool change) re-enables map", r[0] == 200 and not snap()["meshProblem"], r)
r = call("/api/start", {"name": "cut.nc", "mesh": True}); wait(lambda s: s["job"]["status"] != "running"); d = depth(); ok(f"depth right after re-probe ({d[0]}..{d[1]})", abs(float(d[0])-.1) < .004 and abs(float(d[1])-.1) < .004)
wait(idle); call("/api/scan", area); time.sleep(.5); call("/api/stop"); s = wait(idle, 5); n = s["scan"]["done"]; time.sleep(1); s = snap(); ok("stop ends scan, no map", s["scan"]["status"] == "failed" and not s["mesh"] and s["scan"]["done"] == n, s["scan"])
if s["state"] == "Alarm": call("/api/unlock")
call("/api/scan", area); wait(lambda s: s["scan"]["status"] == "done"); wait(idle); call("/api/disconnect");
import socket; c = socket.create_connection(("127.0.0.1", 2325)); c.sendall(b"SIMreboot=1\n"); time.sleep(.5); c.close()
call("/api/connect"); s = wait(idle); ok("controller reboot discards map", not s["mesh"], s["mpos"]); ok("saved accel reapplied after reboot", s["accel"] == [40, 35, 20] and s["rate"] == [1200, 1100, 900], s["accel"]); cmd("SIMtouch=1"); time.sleep(1.5)
cmd("SIMhole=1"); call("/api/scan", area); s = wait(lambda s: s["scan"]["status"] != "running"); ok("missed point aborts scan", s["scan"]["status"] == "failed" and "ALARM" in s["scan"]["error"] and not s["mesh"], s["scan"])
u = call("/api/unlock"); ok("unlock after missed point", u[0] == 200 and idle(snap()), (u, snap()["state"], [e["m"] for e in snap()["log"][-8:]])); cmd("SIMhole=0"); cmd("SIMwarp=0"); cmd("G0 Z2"); wait(idle)
call("/api/command", {"text": "G54"}); r = call("/api/command", {"text": "G99"}); ok("controller error shown", r[0] == 409 and "error:20" in r[1]["error"], r)
# several machines
wait(idle); call("/api/jog", {"axis": "Z", "dist": round(-snap()["mpos"][2], 3), "feed": 1000}); s = wait(idle); cmd("SIMtouch=1"); time.sleep(1.5); r = call("/api/scan", area); s = wait(lambda s: s["scan"] and s["scan"]["status"] != "running"); wait(idle); ok("map for switch test", s["mesh"], (r, s["scan"]))
use = lambda h, p=2325, m="POST": call("/api/machine", {"host": h, "port": p}, m)
call("/api/limits", {"X": [-90, 90], "Y": [-90, 90], "Z": [-90, 90]})
for h in ("8.8.8.8", "evil.example", "0.0.0.0", ""): ok(f"address {h!r} refused", use(h)[0] == 409)
r = use("127.0.0.9"); s = snap(); ok("failed switch keeps old machine and map", r[0] == 409 and s["machine"] == "127.0.0.1:2325" and s["mesh"] and not s["online"] and s["limits"]["X"] == [-90, 90], (r, s["machine"], s["mesh"]))
r = call("/api/connect"); s = wait(idle); ok("old machine reconnects with map", r[0] == 200 and s["mesh"] and not s["meshProblem"], r)
r = call("/api/find", {"host": "127.0.0.1"}); ok("find on network", r[1] == [{"host": "127.0.0.2", "version": "v4.0.1", "name": "second"}], r)
r = use("127.0.0.2"); s = wait(idle); ok("switch: own limits and speeds, no map", r[0] == 200 and s["machine"] == "127.0.0.2:2325" and s["online"] and not s["mesh"] and s["limits"]["X"] == [-100, 100] and s["savedMotion"] is None, (r, s["machine"], s["limits"], s["savedMotion"]))
ok("current machine cannot be forgotten", use("127.0.0.2", m="DELETE")[0] == 409)
r = use("127.0.0.1"); s = wait(idle); ok("switch back restores settings", r[0] == 200 and s["limits"]["X"] == [-90, 90] and s["savedMotion"][1] == [40, 35, 20], s["limits"])
use("127.0.0.2", m="DELETE"); ok("forget", call("/api/machines", m="GET")[1]["saved"] == ["127.0.0.1:2325"])
call("/api/start", {"name": "pcb.nc"}); ok("no switch during job", use("127.0.0.2")[0] == 409); time.sleep(.5)
import os; os.kill(int(os.environ["SIM_PID"]), 9); s = wait(lambda s: not s["online"], 10)
ok("link loss interrupts job, stays offline", s["job"]["status"] == "failed" and not s["online"], s["job"]); print("FAILURES:", fails)
