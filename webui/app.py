import hashlib, ipaddress, json, os, re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from typing import Annotated, Literal
import asyncio
from controller import Controller, Refused
from gcode import GcodeError, parse

HOST, PORT = os.getenv("FLUIDNC_HOST", "192.168.1.116"), int(os.getenv("FLUIDNC_PORT", "23"))
DATA = Path(os.getenv("DATA_DIR", "/data"))
FILES, SETTINGS = DATA / "files", DATA / "settings.json"
FILES.mkdir(parents=True, exist_ok=True)
MAX_FILE = 20 * 1024 * 1024
HOSTS = {"localhost", *filter(None, os.getenv("ALLOWED_HOSTS", "").split(","))}
settings = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}

def save_settings(**kw):
    settings.update(kw)
    tmp = SETTINGS.with_suffix(".part")
    tmp.write_text(json.dumps(settings)); tmp.replace(SETTINGS)

# Limits, speeds and travel belong to one machine, keyed by "ip:port".
machines = settings.setdefault("machines", {})
if "current" not in settings:
    old = settings
    m = old.get("motion") or ([[1000.0]*3, old["accel"]] if old.get("accel") else None)
    t = old.get("travel")
    machines[f"{HOST}:{PORT}"] = {"limits": old.get("limits"), "motion": m, "travel": t if isinstance(t, list) else [t, t]}
    settings["current"] = f"{HOST}:{PORT}"
    for k in ("limits", "motion", "accel", "travel"): settings.pop(k, None)

def address():
    h, p = settings["current"].rsplit(":", 1)
    return h, int(p)

def save_profile(**kw):
    machines.setdefault(settings["current"], {}).update(kw)
    save_settings()

def use_profile():
    p = machines.get(settings["current"], {})
    cnc.limits = p.get("limits") or {a: [-100.0, 100.0] for a in "XYZ"}
    cnc.saved_motion, cnc.travel = p.get("motion"), p.get("travel") or [None, None]


@asynccontextmanager
async def lifespan(_):
    yield
    cnc.drop("web server stopping")   # also saves the height map

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
cnc = Controller({}, DATA / "mesh.json")
use_profile()
VERSION = hashlib.sha256(Path("static/index.html").read_bytes()).hexdigest()[:12]

HISTORY = DATA / "history.json"
try: history = json.loads(HISTORY.read_text())
except (OSError, ValueError): history = []
def record(j):
    history.insert(0, {"name": j["name"], "at": j["at"], "secs": round(j["ended"]-j["started"]), "status": j["status"],
                       "error": j["error"], "mesh": j["mesh"], "lines": j["acked"], "total": j["total"], "adj": j["adj"]})
    del history[50:]
    try:
        tmp = HISTORY.with_suffix(".part"); tmp.write_text(json.dumps(history)); tmp.replace(HISTORY)
    except OSError as e: cnc.say(f"Job history could not be saved: {e}", "warn")
cnc.on_end = record

def trusted(headers):
    """Block other websites from driving the machine (CSRF and DNS rebinding)."""
    host = headers.get("host", "")
    name = urlsplit("//" + host).hostname or ""
    if name not in HOSTS:
        try: ipaddress.ip_address(name)
        except ValueError: return False
    origin = headers.get("origin")
    return origin is None or urlsplit(origin).netloc == host

@app.middleware("http")
async def guard(req: Request, nxt):
    if not trusted(req.headers): return JSONResponse({"error": "Untrusted origin"}, 403)
    res = await nxt(req)
    res.headers["Cache-Control"] = "no-store"
    res.headers["X-Frame-Options"] = "DENY"
    return res

@app.exception_handler(Refused)
@app.exception_handler(GcodeError)
async def refused(_, e): return JSONResponse({"error": str(e)}, 409)

def fpath(name):
    if not re.fullmatch(r"[\w][\w .()+-]{0,119}", name): raise Refused("Invalid file name")
    return FILES / name

def read(name):
    p = fpath(name)
    if not p.is_file(): raise Refused("File not found")
    return p.read_text(errors="replace")

class Jog(BaseModel):
    axis: Literal["X", "Y", "Z"]
    dist: float = Field(ge=-50, le=50)
    feed: float = Field(gt=0, le=6000)
class Feed(BaseModel): feed: float = Field(gt=0, le=6000)
class Axes(BaseModel): axes: Literal["X", "Y", "Z", "XY", "XYZ"]
class Cmd(BaseModel): text: str = Field(min_length=1, max_length=200)
class Probe(BaseModel):
    dist: float = Field(gt=0, le=50)
    feed: float = Field(gt=0, le=200)
    thickness: float = Field(ge=0, le=50)
    retract: float = Field(gt=0, le=20)
class Override(BaseModel):
    kind: Literal["feed", "rapid"]
    value: int
    relative: bool = False
class Scan(BaseModel):
    x0: float
    x1: float
    y0: float
    y1: float
    step: float = Field(ge=1, le=50)
    down: float = Field(gt=0, le=30)
    dev: float = Field(gt=0, le=5)
    clear: float = Field(ge=0.5, le=10)
    feed: float = Field(gt=0, le=200)
class Start(BaseModel):
    name: str
    mesh: bool = False
    spindle: bool = False
Rate, Acc = Annotated[float, Field(ge=50, le=6000)], Annotated[float, Field(ge=5, le=500)]
class Motion(BaseModel):
    rate: tuple[Rate, Rate, Rate]
    accel: tuple[Acc, Acc, Acc]
    remember: bool = False
class Travel(BaseModel):
    x: Rate
    y: Rate
class Limits(BaseModel):
    X: tuple[float, float]
    Y: tuple[float, float]
    Z: tuple[float, float]

@app.get("/")
async def index(): return FileResponse("static/index.html")
@app.get("/api/health")
async def health(): return {"ok": True, "online": cnc.online}

@app.post("/api/connect")
async def connect(): await cnc.connect(*address()); return {}

class Machine(BaseModel):
    host: str = Field(max_length=15)
    port: int = Field(default=23, ge=1, le=65535)
    def key(self):
        try: ip = ipaddress.IPv4Address(self.host.strip())
        except ValueError: raise Refused("Enter an IP address, for example 192.168.1.116")
        if not ip.is_private or ip.is_unspecified: raise Refused("Only addresses on your own network are allowed")
        return f"{ip}:{self.port}"

@app.get("/api/machines")
async def get_machines(): return {"current": settings["current"], "saved": sorted(machines)}

switching = asyncio.Lock()
@app.post("/api/machine")
async def use_machine(b: Machine):
    """Switch to a machine and connect. Goes back to the previous one if that fails."""
    key = b.key()
    async with switching:
        if cnc.online:
            if key == settings["current"]: return {}
            cnc.need_idle("Alarm")
            cnc.drop("switching machine")
        old = settings["current"]
        kept = cnc.mesh, cnc.scan, cnc.zref, cnc.before
        if key != old:
            cnc.mesh, cnc.scan, cnc.zref, cnc.before = None, None, None, None
            settings["current"] = key
            use_profile()
        try: await cnc.connect(*address())
        except Refused:
            if key != old:
                settings["current"] = old
                use_profile()
                cnc.mesh, cnc.scan, cnc.zref, cnc.before = kept
                cnc._save()
            raise
        cnc.mesh_ver += 1
        save_profile()
    return {}

@app.delete("/api/machine")
async def forget_machine(b: Machine):
    if b.key() == settings["current"]: raise Refused("This machine is in use: switch to another one first")
    machines.pop(b.key(), None)
    save_settings(); return {}

@app.post("/api/find")
async def find(b: Machine):
    """Ask every address in the same /24 network whether it is a FluidNC controller."""
    b.key()
    if cnc.running or cnc.scanning: raise Refused("A job or scan is active")
    port, gate = int(os.getenv("FIND_PORT", "80")), asyncio.Semaphore(64)
    async def ask(ip):
        w = None
        async with gate:
            try:
                async with asyncio.timeout(2.5):
                    r, w = await asyncio.open_connection(str(ip), port)
                    w.write(f"GET /command?plain=%5BESP800%5D HTTP/1.1\r\nHost: {ip}\r\nConnection: close\r\n\r\n".encode())
                    t = (await r.read(2048)).decode(errors="replace")
                    if "FluidNC" not in t: t += (await r.read(2048)).decode(errors="replace")
            except (OSError, TimeoutError): return None
            finally:
                if w: w.close()
        if "FluidNC" not in t: return None
        v, n = re.search(r"FluidNC (v[\w.-]+)", t), re.search(r"hostname:([\w-]+)", t)
        return {"host": str(ip), "version": v[1] if v else "", "name": n[1] if n else ""}
    net = ipaddress.ip_network(f"{b.host.strip()}/24", strict=False)
    return [m for m in await asyncio.gather(*(ask(ip) for ip in net.hosts())) if m]
@app.post("/api/disconnect")
async def disconnect():
    if cnc.running or cnc.scanning: raise Refused("A job or scan is active: stop it first")
    cnc.drop("closed by user"); return {}
@app.post("/api/jog")
async def jog(b: Jog): await cnc.jog(b.axis, b.dist, b.feed); return {}
@app.post("/api/gotozero")
async def gotozero(b: Feed): await cnc.goto_zero(b.feed); return {}
@app.post("/api/zero")
async def zero(b: Axes): await cnc.set_zero(b.axes); return {}
@app.post("/api/probe")
async def probe(b: Probe): await cnc.probe_z(b.dist, b.feed, b.thickness, b.retract); return {}
@app.post("/api/scan")
async def scan(b: Scan):
    if b.x1-b.x0 < 1 or b.y1-b.y0 < 1: raise Refused("The scan area must be at least 1 mm on each side")
    cnc.start_scan(**b.model_dump()); return {}
@app.get("/api/mesh")
async def mesh(): return {"mesh": cnc.mesh_data()}
@app.get("/api/jobpath")
async def jobpath(): return cnc.job_path()
@app.delete("/api/mesh")
async def del_mesh():
    if cnc.running or cnc.scanning: raise Refused("A job or scan is active")
    cnc.clear_mesh("by user"); return {}
@app.post("/api/command")
async def command(b: Cmd): await cnc.user_command(b.text.strip()); return {}
@app.post("/api/unlock")
async def unlock(): await cnc.user_command("$X"); return {}
@app.post("/api/cancel")
async def cancel(): await cnc.cancel_job(); return {}
@app.post("/api/stop")
async def stop(): await cnc.stop(); return {}

REALTIME = {"pause": b"!", "resume": b"~", "jogcancel": b"\x85"}
@app.post("/api/rt/{name}")
async def realtime(name: str):
    if name not in REALTIME: raise Refused("Unknown action")
    if not cnc.online: raise Refused("Not connected")
    cnc.rt(REALTIME[name]); return {}

@app.post("/api/override")
async def override(b: Override): 
    v = b.value
    if b.relative and b.kind == "feed": v = max(10, min(200, cnc.ov[0] + v))
    cnc.override(b.kind, v); return {}

class Depth(BaseModel): delta: float = Field(ge=-0.1, le=0.1)
@app.post("/api/depth")
async def depth(b: Depth): cnc.adjust_depth(b.delta); return {}
class Trace(BaseModel):
    name: str
    height: float = Field(ge=1, le=30)
@app.post("/api/trace")
async def trace(b: Trace):
    cnc.need_idle()
    area = (await asyncio.to_thread(parse, read(b.name), cnc.wpos()))["area"]
    if not area: raise Refused("This file has no milling area")
    await cnc.trace(area, b.height); return {}
@app.get("/api/history")
async def get_history(): return history

@app.post("/api/limits")
async def set_limits(b: Limits):
    if cnc.running: raise Refused("A job is active")
    d = {k: list(v) for k, v in b.model_dump().items()}
    if any(lo >= hi for lo, hi in d.values()): raise Refused("Each minimum must be below its maximum")
    cnc.limits = d
    save_profile(limits=d); return {}

@app.post("/api/motion")
async def set_motion(b: Motion):
    await cnc.set_motion(b.rate, b.accel)
    cnc.saved_motion = [list(b.rate), list(b.accel)] if b.remember else None
    save_profile(motion=cnc.saved_motion); return {}

@app.post("/api/travel")
async def set_travel(b: Travel):
    """Takes effect from the next move, also during a scan."""
    cnc.travel = [None if v >= top else v for v, top in zip((b.x, b.y), cnc.motion_limits()["rate"])]
    save_profile(travel=cnc.travel); return {}

@app.get("/api/files")
async def files():
    return [{"name": p.name, "size": p.stat().st_size} for p in sorted(FILES.iterdir()) if p.is_file() and p.suffix != ".part"]
@app.put("/api/files/{name}")
async def upload(name: str, req: Request):
    p, data = fpath(name), b""
    if p.suffix.lower() not in (".nc", ".gcode", ".gc", ".ngc", ".tap", ".cnc", ".txt"): raise Refused("Not a G-code file type")
    async for c in req.stream():
        data += c
        if len(data) > MAX_FILE: raise Refused("File is over 20 MB")
    tmp = p.with_name(p.name + ".part")
    tmp.write_bytes(data); tmp.replace(p); return {}
@app.delete("/api/files/{name}")
async def delete(name: str): fpath(name).unlink(missing_ok=True); return {}
@app.get("/api/files/{name}/text")
async def text(name: str):
    t = read(name)
    if len(t) > 5_000_000: raise Refused("File is too large for the editor (5 MB)")
    return {"text": t}
@app.get("/api/files/{name}/check")
async def check(name: str):
    r = await asyncio.to_thread(parse, read(name), cnc.wpos() or (0.0, 0.0, 0.0), **cnc.motion_limits())
    path = r["path"]; step = max(1, len(path)//40000)
    return {"lines": len(r["lines"]), "lo": r["lo"], "hi": r["hi"], "area": r["area"], "seconds": round(r["seconds"]),
            "spindle": r["spindle"], "warnings": r["warnings"], "path": path[::step]}
@app.post("/api/start")
async def start(b: Start): await cnc.start(b.name, read(b.name), b.spindle, b.mesh); return {}

@app.websocket("/ws")
async def ws(s: WebSocket):
    if not trusted(s.headers): return await s.close(1008)
    await s.accept()
    seen = 0
    try:
        while True:
            new = [e for e in cnc.log if e["n"] > seen]
            if new: seen = new[-1]["n"]
            await s.send_json(cnc.snapshot() | {"machine": settings["current"], "log": new, "ver": VERSION})
            await asyncio.sleep(0.2)
    except (WebSocketDisconnect, RuntimeError): pass
