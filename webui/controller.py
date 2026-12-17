"""Single owner of the FluidNC TCP connection: commands, streaming, safety stops."""
import asyncio, json, math, re, time
from collections import deque
from gcode import parse
from mesh import Mesh
from timing import ACCEL, RATE

WINDOW = 120          # max unacknowledged bytes
STATUS_TIMEOUT = 5.0  # seconds without a status report = link lost
PREAMBLE = "G0 G21 G90 G94 G17 G54"

class Refused(Exception):
    pass

class Controller:
    def __init__(self, limits, store=None):
        self.on_end = lambda job: None   # called when a job finishes or stops
        self.travel = [None, None]   # X, Y; None = machine maximum
        self.saved_motion = None  # [rate, accel], applied after every connect when set
        self.store = store        # file that keeps the height map across restarts
        self.rate, self.accel = [None]*3, [None]*3   # per axis, read from the controller
        self.limits = limits      # machine-coordinate envelope {"X": [lo, hi], ...}
        self.log, self.seq = deque(maxlen=500), 0
        self.w = None
        self.tasks, self.job, self.job_id = [], None, int(time.time())
        self.mesh, self.mesh_ver, self.scan, self.scan_task = None, 0, None, None
        self.zref = None          # (machine x, y, G54 z) where work Z zero was set
        self.before = None        # position and offset when the link was lost
        self._load()
        self.lock = asyncio.Lock()
        self._clear()

    def _clear(self):
        self.state, self.mpos, self.feed, self.pins, self.ov = "Offline", None, 0, "", [100, 100, 100]
        self.wco, self.pending, self.used = None, deque(), 0
        self.prb, self.probe_seen, self._off = None, False, {}
        self.jog_target, self.jog_time, self.stopping = None, 0, False

    def say(self, text, kind="info"):
        self.seq += 1
        self.log.append({"n": self.seq, "t": time.strftime("%H:%M:%S"), "k": kind, "m": text})

    @property
    def online(self): return self.w is not None

    @property
    def running(self): return bool(self.job and self.job["status"] == "running")

    @property
    def scanning(self): return bool(self.scan and self.scan["status"] == "running")

    def mesh_problem(self):
        """Why the height map cannot be used right now, or None."""
        if not self.mesh: return "No height map"
        if not self.zref or not self.wco or abs(self.zref[2]-self.wco[2]) > 0.0015:
            return "Z zero changed: set or probe Z zero inside the scanned area"
        if self.mesh.outside(*self.zref[:2]) > 0.5: return "Z zero was set outside the scanned area: probe Z inside it"
        return None

    def _save(self):
        if not self.store: return
        try:
            if not self.mesh: return self.store.unlink(missing_ok=True)
            tmp = self.store.with_suffix(".part")
            tmp.write_text(json.dumps({"mesh": self.mesh_data(), "zref": self.zref, "before": self.before}))
            tmp.replace(self.store)
        except OSError as e: self.say(f"Height map could not be saved: {e}", "warn")

    def _load(self):
        if not self.store or not self.store.exists(): return
        try:
            d = json.loads(self.store.read_text())
            self.mesh, self.zref, self.before = Mesh(**d["mesh"]), d["zref"] and tuple(d["zref"]), d["before"]
            self.mesh_ver = int(time.time())
        except (ValueError, KeyError, TypeError): pass

    def motion_limits(self):
        return {"rate": [v or d for v, d in zip(self.rate, RATE)], "accel": [v or d for v, d in zip(self.accel, ACCEL)]}

    async def _read_limits(self):
        for kind in ("max_rate_mm_per_min", "acceleration_mm_per_sec2"):
            for a in "xyz":
                try: await self.command(f"$/axes/{a}/{kind}")
                except Refused: pass   # shown as unknown

    def travel_speeds(self):
        """[X, Y] speed between scan points and for the outline trace; the machine maximum unless set lower."""
        return [min(t or top, top) for t, top in zip(self.travel, self.motion_limits()["rate"])]

    def travel_feed(self, dx, dy):
        """Feed for one XY move that keeps each axis within its own travel speed."""
        d = math.hypot(dx, dy)
        return min((v*d/abs(c) for v, c in zip(self.travel_speeds(), (dx, dy)) if abs(c) > 1e-6), default=100.0)

    async def set_motion(self, rate, accel):
        """Change speed and acceleration in the controller's memory; they revert when it restarts."""
        self.need_idle()
        await self._write_motion(rate, accel)
        f = lambda v: "/".join(f"{x:g}" for x in v)
        self.say(f"XYZ maximums set: {f(rate)} mm/min, {f(accel)} mm/s²")

    async def _write_motion(self, rate, accel):
        for a, r, c in zip("xyz", rate, accel):
            await self.command(f"$/axes/{a}/max_rate_mm_per_min={r:.3f}")
            await self.command(f"$/axes/{a}/acceleration_mm_per_sec2={c:.3f}")
        self.rate, self.accel = [None]*3, [None]*3
        await self._read_limits()
        if any(got is None or abs(got-v) > 0.01 for got, v in zip(self.rate+self.accel, [*rate, *accel])):
            raise Refused("The controller did not accept the new values. Check the values shown")

    def clear_mesh(self, why=None):
        if self.mesh and why: self.say(f"Height map discarded: {why}", "warn")
        self.mesh, self.scan = None, None
        self.mesh_ver += 1
        self._save()

    def mesh_data(self):
        if self.scanning: return self.partial
        m = self.mesh
        return {"xs": m.xs, "ys": m.ys, "z": m.z} if m else None

    def wpos(self):
        if self.mpos is None or self.wco is None: return None
        return [round(m - o, 3) for m, o in zip(self.mpos, self.wco)]

    def snapshot(self):
        j = self.job
        return {"online": self.online, "state": self.state, "mpos": self.mpos, "wpos": self.wpos(),
                "feed": self.feed, "pins": self.pins, "ov": self.ov, "limits": self.limits, "rate": self.rate, "accel": self.accel, "savedMotion": self.saved_motion, "travel": self.travel_speeds(),
                "probeSeen": self.probe_seen, "scan": self.scan, "meshVer": self.mesh_ver, "mesh": bool(self.mesh), "meshProblem": self.mesh_problem(),
                "job": j and {k: j[k] for k in ("id", "name", "status", "acked", "total", "error", "ran", "sent", "left", "adj")} |
                       {"elapsed": round((j["ended"] or time.monotonic()) - j["started"])}}

    # ---- connection
    async def connect(self, host, port):
        async with self.lock:
            if self.online: return
            self._clear()
            try:
                r, self.w = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
            except (OSError, asyncio.TimeoutError) as e:
                raise Refused(f"Cannot connect to {host}:{port} ({e or 'timeout'})")
            self.last_status = time.monotonic()
            self.tasks = [asyncio.create_task(self._reader(r)), asyncio.create_task(self._poll())]
            try:
                await self.command("$#")
            except Refused:
                self.drop("no reply to the first command")
                raise
            if self.wco is None: self.wco = [0.0]*3
            for _ in range(20):
                if self.mpos: break
                await asyncio.sleep(0.1)
            # A controller reboot zeroes the position, so old map coordinates would be wrong.
            same = self.before and self.mpos and all(abs(a-b) < 0.01 for a, b in zip(self.mpos+self.wco, self.before))
            if self.mesh and not (same and any(abs(v) > 1 for v in self.mpos)):
                self.clear_mesh("the position may have changed while disconnected")
                self.zref = None
            elif not self.mesh: self.zref = None
            self.before = None
            self._save()   # "before" is only valid after a clean disconnect
            self.rate, self.accel = [None]*3, [None]*3
            await self._read_limits()
            if self.saved_motion and self.saved_motion != [self.rate, self.accel] and self.state == "Idle":
                try:
                    await self._write_motion(*self.saved_motion)
                    self.say("Saved speed and acceleration applied", "warn")
                except Refused as e: self.say(f"Saved speed and acceleration not applied: {e}", "error")
            self.say(f"Connected to {host}:{port}. Not homed: check the position before moving.", "warn")

    def drop(self, why):
        if not self.w: return
        if self.running: self._fail(f"Connection lost: {why}")
        self.before = self.mpos + self.wco if self.mpos and self.wco else None
        self._save()
        w, self.w = self.w, None
        w.close()
        me = asyncio.current_task()
        for t in self.tasks:
            if t is not me: t.cancel()
        self._flush(why)
        self.state = "Offline"
        self.say(f"Disconnected: {why}", "error")

    def _flush(self, why):
        for _, fut in self.pending:
            if fut and not fut.done(): fut.set_exception(Refused(why))
        self.pending.clear()
        self.used = 0

    def rt(self, b):
        """Realtime byte: skips the queue."""
        if self.w: self.w.write(b)

    async def _poll(self):
        while True:
            self.rt(b"?")
            await asyncio.sleep(0.2)
            if time.monotonic() - self.last_status > STATUS_TIMEOUT:
                self.rt(b"!")  # best effort; buffered moves may still run
                return self.drop("controller stopped answering")

    async def _reader(self, r):
        try:
            while True:
                raw = await r.readline()
                if not raw: return self.drop("controller closed the connection")
                self._line(raw.decode(errors="replace").strip())
        except (OSError, ValueError) as e:
            self.drop(str(e))

    def _line(self, l):
        if l == "ok" or l.startswith("error"):
            if not self.pending: return
            text, fut = self.pending.popleft()
            self.used -= len(text) + 1
            if l == "ok":
                if fut: fut.done() or fut.set_result(None)
                elif self.running: self.job["acked"] += 1
            else:
                self.say(f"{l}  ({text})", "error")
                if fut: fut.done() or fut.set_exception(Refused(f"{l} ({text})"))
                elif self.running: self._fail(f"{l} at {text}"); self._bg_stop()
            self._fill()
        elif l.startswith("<"):
            self._status(l)
        elif l:
            if m := re.match(r"\[(G54|G92|TLO):([-\d.,]+)\]", l):
                v = [float(x) for x in m[2].split(",")]
                if len(v) == 1: v = [0.0, 0.0, v[0]]
                self._off = {} if m[1] == "G54" else self._off
                self._off[m[1]] = v
                if m[1] == "TLO": self.wco = [sum(c) for c in zip(*self._off.values())]
            elif m := re.match(r"\[PRB:([-\d.,]+):(\d)\]", l):
                self.prb = ([float(x) for x in m[1].split(",")], m[2] == "1")
            if m := re.search(r"axes/([xyz])/(max_rate|acceleration)\w*\s*=\s*([\d.]+)", l):
                (self.rate if m[2] == "max_rate" else self.accel)["xyz".index(m[1])] = float(m[3])
                return
            if "echo:" not in l and not (self.scanning and l.startswith("[PRB")): self.say(l, "error" if "ALARM" in l else "rx")
            if "ALARM" in l: self.state = "Alarm"   # do not wait for the next status report
            if "ALARM" in l or l.startswith("Grbl "):
                if self.running: self._fail(f"Controller reported: {l}")
                self._flush(l)

    def _status(self, l):
        self.last_status = time.monotonic()
        p = l.strip("<>").split("|")
        self.state, self.pins = p[0], ""
        for f in p[1:]:
            k, _, v = f.partition(":")
            try: 
                if k == "MPos": self.mpos = [float(x) for x in v.split(",")][:3]
                elif k == "WCO": self.wco = [float(x) for x in v.split(",")][:3]
                elif k == "FS": self.feed = float(v.split(",")[0])
                elif k == "Ov": self.ov = [int(x) for x in v.split(",")]
                elif k == "Pn":
                    self.pins = v
                    if "P" in v: self.probe_seen = True
            except ValueError: pass
        j = self.job
        if self.running:
            self._track()
            if self.state.startswith("Alarm"): self._fail("Controller is in Alarm")
            elif self.state == "Idle" and not j["todo"] and not self.pending:
                j["idle"] += 1
                if j["idle"] >= 2:
                    j["status"], j["ended"] = "done", time.monotonic()
                    j["ran"], j["left"] = len(j["track"]), 0
                    self.on_end(j)
                    self.say(f"Job finished: {j['name']}")
            else: j["idle"] = 0

    def _track(self):
        """Find which path point the tool is heading to, and the time left."""
        j = self.job
        tr, n, now = j["track"], len(j["track"]), time.monotonic()
        dt, j["tick"] = now - j["tick"], now
        lines_sent = j["total"] - len(j["todo"])
        j["sent"] = j["ends"][lines_sent-1] if lines_sent else 0
        if not n or not self.mpos or not self.wco: return
        # Lines older than the planner can hold must have been executed already.
        old = j["acked"] - 18
        i = max(j["ran"], j["ends"][old] if old >= 0 else 0)
        pos, best, at = [m-o for m, o in zip(self.mpos, self.wco)], math.inf, (i, 0.0)
        for k in range(i, min(n, max(j["sent"], i+1))):
            a, b = tr[k-1] if k else j["origin"], tr[k]
            d = [q-p for p, q in zip(a, b)]
            ll = sum(c*c for c in d)
            t = min(1.0, max(0.0, sum((p-q)*c for p, q, c in zip(pos, a, d))/ll)) if ll else 1.0
            e = math.dist(pos, [q+c*t for q, c in zip(a, d)])
            if e < best - 0.01: best, at = e, (k, t)
        k, t = at
        if k >= n: return
        if t >= 0.999 and k+1 < j["sent"]: k, t = k+1, 0.0
        j["ran"] = k
        f, r = j["tf"], j["tr"]
        part = lambda c: (c[k-1] if k else 0.0) + t*(c[k] - (c[k-1] if k else 0.0))
        pf, pr = part(f), part(r)
        so, ro = max(self.ov[0], 1)/100, max(self.ov[1], 1)/100
        if self.state == "Run":
            j["active"] += dt
            j["planned"] += max(0, pf-j["pf"])/so + max(0, pr-j["pr"])/ro
        j["pf"], j["pr"] = pf, pr
        # Correct the estimate with how this job has really been going.
        scale = min(1.6, max(0.6, j["active"]/j["planned"])) if j["planned"] > 20 else 1.0
        j["left"] = round(((f[-1]-pf)/so + (r[-1]-pr)/ro)*scale)

    def job_path(self):
        j = self.job
        if not j: return {"id": 0, "path": [], "step": 1}
        step = max(1, math.ceil(len(j["path"])/40000))
        return {"id": j["id"], "path": j["path"][::step], "step": step}

    # ---- sending
    def _send(self, text, fut=None):
        self.pending.append((text, fut))
        self.used += len(text) + 1
        self.w.write(text.encode("ascii") + b"\n")

    def _fill(self):
        j = self.job
        while self.w and self.running and not self.stopping and j["todo"]:
            text = j["todo"][0]
            if j["adj"]: text = re.sub(r"Z(-?[\d.]+)", lambda m: f"Z{float(m[1])+j['adj']:.4f}", text)
            if self.used + len(text) + 1 > WINDOW: break
            j["todo"].popleft()
            self._send(text)

    async def command(self, text, timeout=8):
        if not self.online: raise Refused("Not connected")
        if not text.isascii() or not text.isprintable() or len(text) > 200: raise Refused("Invalid command")
        fut = asyncio.get_running_loop().create_future()
        self._send(text, fut)
        try:
            await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise Refused(f"No reply to {text}")

    def need_idle(self, *also):
        if not self.online: raise Refused("Not connected")
        if self.running or self.stopping or self.scanning: raise Refused("A job or scan is active")
        if self.state not in ("Idle", *also): raise Refused(f"Controller is {self.state}, not Idle")
        if self.mpos is None or self.wco is None: raise Refused("Position not known yet")

    def check_box(self, lo, hi, what):
        """lo/hi in machine coordinates."""
        for i, a in enumerate("XYZ"):
            mn, mx = self.limits[a]
            if lo[i] < mn - 1e-6 or hi[i] > mx + 1e-6:
                raise Refused(f"{what} would leave the allowed {a} range: machine {lo[i]:.2f} to {hi[i]:.2f}, allowed {mn:g} to {mx:g}")

    # ---- actions
    def override(self, kind, value):
        """Live speed change; works during a job. Feed = G1/G2/G3, rapid = G0."""
        if not self.online: raise Refused("Not connected")
        if kind == "rapid":
            if value not in (25, 50, 100): raise Refused("Travel speed can be 25, 50 or 100%")
            self.rt({100: b"\x95", 50: b"\x96", 25: b"\x97"}[value])
            self.ov[1] = value
        else:
            if not 10 <= value <= 200: raise Refused("Milling speed can be 10 to 200%")
            d = value - self.ov[0]
            tens, ones = divmod(abs(d), 10)
            # Step from the current value, so it never jumps through 100%.
            self.rt((b"\x91" if d > 0 else b"\x92")*tens + (b"\x93" if d > 0 else b"\x94")*ones)
            self.ov[0] = value
        self.say(f"{'Travel' if kind == 'rapid' else 'Milling'} speed set to {value}%")

    async def user_command(self, text):
        self.need_idle("Alarm", "Jog", "Check")
        self.say(f"> {text}", "tx")
        await self.command(text, 60)
        if re.search(r"G10|G92|G5[4-9]|G43|G49|\$RST", text.upper()):
            self.zref = None
            self._save()
        if re.search(r"G10|G92|G5[4-9]|G43|G49|\$X|\$RST", text.upper()): await self.command("$#")

    async def jog(self, axis, dist, feed):
        self.need_idle("Jog")
        now = time.monotonic()
        base = self.jog_target if self.jog_target and (self.state == "Jog" or now - self.jog_time < 0.6) else self.mpos
        t = list(base)
        t["XYZ".index(axis)] += dist
        self.check_box(t, t, "Jog")
        self.jog_target, self.jog_time = t, now
        await self.command(f"$J=G53 G90 G21 {axis}{t['XYZ'.index(axis)]:.3f} F{feed:g}")

    def adjust_depth(self, delta):
        """Shift Z for the lines not sent yet. Negative cuts deeper."""
        if not self.running: raise Refused("No job is running")
        j = self.job
        new = round(0.0 if delta == 0 else j["adj"]+delta, 3)
        if abs(new) > 0.5: raise Refused("Live depth adjustment is limited to 0.5 mm")
        mn, mx = self.limits["Z"]
        if j["zlo"]+new < mn or j["zhi"]+new > mx: raise Refused("That would leave the allowed Z range")
        j["adj"] = new
        self.say(f"Depth adjustment: {new:+.2f} mm")

    async def _lift(self, height, feed=500):
        """Raise the tool to at least `height` above work zero. Never lowers it."""
        z = max(self.mpos[2], self.wco[2]+height)
        self.check_box([*self.mpos[:2], z], [*self.mpos[:2], z], "Lift")
        if z > self.mpos[2]+0.001: await self.command(f"$J=G53 G90 G21 Z{z:.3f} F{feed:g}")
        return z

    async def trace(self, area, height):
        """Drive around the milling area above the work, then return."""
        self.need_idle()
        x0, x1, y0, y1 = area[0]+self.wco[0], area[1]+self.wco[0], area[2]+self.wco[1], area[3]+self.wco[1]
        home = self.mpos[:2]
        self.check_box([x0, y0, self.mpos[2]], [x1, y1, self.mpos[2]], "Outline")
        await self._lift(height)
        at = home
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0), home):
            await self.command(f"$J=G53 G90 G21 X{x:.3f} Y{y:.3f} F{self.travel_feed(x-at[0], y-at[1]):.0f}")
            at = (x, y)
        self.say("Tracing the outline")

    async def goto_zero(self, feed):
        """Lift to 5 mm above work zero if lower, then move XY."""
        self.need_idle()
        t = [self.wco[0], self.wco[1], self.mpos[2]]
        self.check_box(t, t, "Move")
        await self._lift(5)
        await self.command(f"$J=G53 G90 G21 X{t[0]:.3f} Y{t[1]:.3f} F{feed:g}")

    async def set_zero(self, axes):
        self.need_idle()
        await self.command("G54")
        await self.command("G10 L20 P1 " + " ".join(f"{a}0" for a in axes))
        await self.command("$#")
        if "Z" in axes:
            self.zref = (*self.mpos[:2], self.wco[2])
            self._save()
        self.say(f"Work zero set: {axes}")

    def need_probe(self):
        if "P" in self.pins: raise Refused("Probe input is already triggered: check the wiring")
        if not self.probe_seen:
            raise Refused("Test the probe first: touch the tool to the plate or copper by hand for a second, until it shows TRIGGERED")

    async def _probe_move(self, text, timeout):
        """Run one G38 move and return (machine position, contact)."""
        self.prb = None
        await self.command(text, timeout)
        for _ in range(40):
            if self.prb: return self.prb
            await asyncio.sleep(0.05)
        raise Refused("The controller gave no probe result")

    def start_scan(self, **a):
        self.need_idle()
        self.need_probe()
        wx, wy, wz = self.wco
        xs, ys = Mesh.axis(a["x0"]+wx, a["x1"]+wx, a["step"]), Mesh.axis(a["y0"]+wy, a["y1"]+wy, a["step"])
        total = len(xs)*len(ys)
        if total > 600: raise Refused(f"{total} points is too many (600 at most): use a larger spacing")
        mz = self.mpos[2]
        self.check_box([xs[0], ys[0], mz-a["down"]], [xs[-1], ys[-1], mz], "Scan")
        self.check_box(self.mpos, self.mpos, "Scan")
        self.clear_mesh()
        self.scan = {"status": "running", "done": 0, "total": total, "error": None, "lo": None, "hi": None, "secs": 0}
        self.partial = {"xs": xs, "ys": ys, "z": [[None]*len(xs) for _ in ys]}
        self.say(f"Height map started: {len(xs)} x {len(ys)} points")
        self.scan_task = asyncio.create_task(self._scan(xs, ys, a))

    async def _scan(self, xs, ys, a):
        s, n, t0 = self.scan, 0, time.monotonic()
        try:
            await self.command(PREAMBLE)
            wx, wy, wz = self.wco
            z = [[0.0]*len(xs) for _ in ys]
            first, travel_z, floor, at = None, self.mpos[2], self.mpos[2]-a["down"], self.mpos[:2]
            for j, y in enumerate(ys):
                cols = range(len(xs)) if j % 2 == 0 else range(len(xs)-1, -1, -1)
                for i in cols:
                    x, n = xs[i], n+1
                    # Travel with G38.3: it stops if the tool touches anything on the way.
                    dist = max(abs(x-at[0]), abs(y-at[1]))
                    if dist > 0.001:
                        v = self.travel_feed(x-at[0], y-at[1])
                        _, hit = await self._probe_move(f"G38.3 X{x-wx:.3f} Y{y-wy:.3f} F{v:.0f}", dist/v*180+15)
                        if hit: raise Refused(f"Touched something while moving to point {n}: raise the clearance, or check the probe wiring")
                    at = [x, y]
                    p, hit = await self._probe_move(f"G38.2 Z{floor-wz:.3f} F{a['feed']:g}", (travel_z-floor)/a["feed"]*60+15)
                    if not hit: raise Refused(f"No contact at point {n}")
                    if abs(p[0]-x) > 0.05 or abs(p[1]-y) > 0.05 or not floor-0.05 <= p[2] <= travel_z+0.05:
                        raise Refused(f"Probe result at point {n} does not match the position")
                    if travel_z-p[2] < 0.02: raise Refused(f"Contact without moving down at point {n}: check the probe wiring")
                    z[j][i] = self.partial["z"][j][i] = p[2]
                    self.mesh_ver += 1
                    s["secs"] = round(time.monotonic()-t0, 1)
                    if first is None:
                        first, travel_z, floor = p[2], p[2]+a["clear"], p[2]-a["dev"]
                        self.check_box([x, y, floor], [x, y, travel_z], "Scan")
                    s["done"], s["lo"], s["hi"] = n, min(p[2]-first, s["lo"] or 0), max(p[2]-first, s["hi"] or 0)
                    await self.command(f"G0 Z{travel_z-wz:.3f}")
            await self.command(f"G10 L2 P1 Z{first:.3f}", 30)
            await self.command("$#")
            self.mesh, self.zref = Mesh(xs, ys, z), (xs[0], ys[0], self.wco[2])
            self.mesh_ver += 1
            s["status"] = "done"
            self._save()
            self.say(f"Height map finished: {n} points, height range {s['hi']-s['lo']:.3f} mm. Z zero is now the copper surface.")
            if (w := self.mesh.worst_step()) > 0.3:
                self.say(f"Neighbouring points differ by up to {w:.2f} mm: check for a bad reading before cutting", "warn")
        except asyncio.CancelledError:
            s["status"], s["error"] = "failed", "Stopped by user"
            self.mesh_ver += 1
        except Exception as e:
            s["status"], s["error"] = "failed", str(e)
            self.mesh_ver += 1
            self.say(f"Height map stopped: {e}", "error")

    async def probe_z(self, dist, feed, thickness, retract):
        self.need_idle()
        self.need_probe()
        mz = self.mpos[2]
        self.check_box([*self.mpos[:2], mz-dist], [*self.mpos[:2], mz+retract], "Probe")
        self.prb = None
        await self.command(f"{PREAMBLE}")
        p, hit = await self._probe_move(f"G38.2 Z{self.wpos()[2]-dist:.3f} F{feed:g}", dist/feed*60 + 15)
        if not hit: raise Refused("Probe made no contact; Z zero unchanged")
        z, xy = p[2], p[:2]
        await self.command(f"G10 L2 P1 Z{z-thickness:.3f}")
        await self.command("$#")
        self.zref = (*xy, self.wco[2])
        self._save()
        await self.command(f"G0 Z{thickness+retract:.3f}")
        self.say(f"Z zero set from probe (contact at machine Z{z:.3f})")

    async def start(self, name, text, allow_spindle, use_mesh=False):
        self.need_idle()
        await self.command("$#")   # fresh offsets
        self.need_idle()
        surface = lambda x, y: (0.0, 0.0)   # every job is sent as plain absolute moves, so depth can be adjusted live
        if use_mesh:
            if why := self.mesh_problem(): raise Refused(f"Height map cannot be used. {why}")
            m, wx, wy = self.mesh, *self.wco[:2]
            base = m.height(*self.zref[:2])
            surface = lambda x, y: (m.height(x+wx, y+wy)-base, m.outside(x+wx, y+wy))
        before, origin = list(self.wco), self.wpos()
        p = await asyncio.to_thread(parse, text, self.wpos(), surface=surface, **self.motion_limits())
        self.need_idle()
        if before != self.wco: raise Refused("Work zero changed, try again")
        self.check_box([a+b for a, b in zip(p["lo"], self.wco)], [a+b for a, b in zip(p["hi"], self.wco)], "Job")
        if p["spindle"] and not allow_spindle: raise Refused("This file starts the spindle: confirm first")
        await self.command(PREAMBLE)
        self.need_idle()
        now = time.monotonic()
        self.job_id += 1
        self.job = {"id": self.job_id, "ran": 0, "sent": 0, "left": round(p["seconds"]), "origin": origin, "tick": now, "top": p["hi"][2]+self.wco[2],
                    "active": 0.0, "planned": 0.0, "pf": 0.0, "pr": 0.0,
                    **{k: p[k] for k in ("track", "ends", "tf", "tr", "path")}, "name": name, "status": "running", "todo": deque(p["lines"]), "acked": 0, "total": len(p["lines"]),
                    "error": None, "started": time.monotonic(), "ended": None, "idle": 0,
                    "adj": 0.0, "zlo": p["lo"][2]+self.wco[2], "zhi": p["hi"][2]+self.wco[2], "mesh": use_mesh, "at": time.time()}
        self.say(f"Job started: {name} ({len(p['lines'])} lines{', following the height map' if use_mesh else ''})")
        self._fill()

    async def cancel_job(self):
        """End the job, then lift the tool clear (up only, 5 mm at most)."""
        if not self.running: raise Refused("No job is running")
        top = self.job["top"]
        await self.stop("cancelled")
        for _ in range(20):
            await asyncio.sleep(0.1)
            if self.state == "Idle": break
        else: raise Refused(f"Job cancelled, but the tool was not lifted: controller is {self.state}")
        await asyncio.sleep(0.3)   # fresh position
        z = min(self.mpos[2]+5, max(top, self.mpos[2]), self.limits["Z"][1])
        if z > self.mpos[2]+0.01:
            await self.command(f"$J=G53 G90 G21 Z{z:.3f} F300")
            self.say(f"Job cancelled, tool lifted {z-self.mpos[2]:.1f} mm", "warn")

    def _fail(self, why, status="failed"):
        j = self.job
        j["status"], j["error"], j["ended"] = status, why, time.monotonic()
        j["todo"].clear()
        j["left"] = None
        self.on_end(j)
        self.say(f"Job stopped after {j['acked']} lines: {why}", "error")

    def _bg_stop(self):
        self._stop_task = asyncio.create_task(self.stop())

    async def stop(self, status="failed"):
        """Feed hold, wait for standstill, then reset (flushes moves, turns outputs off)."""
        if not self.online: raise Refused("Not connected: use the machine's power switch")
        if self.stopping: return
        self.stopping = True
        try:
            self.rt(b"!")
            if self.running: self._fail("Stopped by user" if status == "failed" else "Cancelled by user", status)
            if self.scanning: self.scan_task.cancel()
            for _ in range(30):
                await asyncio.sleep(0.1)
                if self.state.startswith(("Hold:0", "Idle", "Alarm")) and _ > 3: break
            self.rt(b"\x18")
            await asyncio.sleep(0.5)
            self._flush("stopped")
            self.jog_target = None
            self.say("Stopped (hold + reset)", "warn")
        finally:
            self.stopping = False
