#!/usr/bin/env python3
"""Trace a square in XY from the current position on a FluidNC machine (TCP).

Z and spindle are never commanded. One edge is sent at a time, so a WiFi drop
leaves at most one edge of motion running. Ctrl-C cancels the current move.
Without --go it only prints the plan.
"""
import argparse, re, socket, sys, time

class Fluid:
    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), 5)
        self.s.settimeout(0.1)
        self.buf = b""

    def line(self, timeout):
        end = time.monotonic() + timeout
        while b"\n" not in self.buf:
            if time.monotonic() > end:
                raise TimeoutError("no reply from controller")
            try:
                d = self.s.recv(4096)
            except socket.timeout:
                continue
            if not d:
                raise ConnectionError("controller closed the connection")
            self.buf += d
        l, self.buf = self.buf.split(b"\n", 1)
        return l.decode(errors="replace").strip()

    def status(self):
        self.s.sendall(b"?")
        end = time.monotonic() + 3
        while True:
            l = self.line(max(0.01, end - time.monotonic()))
            if "ALARM" in l or l.startswith("error"):
                raise RuntimeError(l)
            m = re.match(r"<([^|>]+)\|MPos:([-\d.,]+)", l)
            if m:
                return m[1], [float(v) for v in m[2].split(",")]

    def command(self, c):
        self.s.sendall(c.encode() + b"\n")
        end = time.monotonic() + 5
        while True:
            l = self.line(max(0.01, end - time.monotonic()))
            if l == "ok":
                return
            if l.startswith("error") or "ALARM" in l:
                raise RuntimeError(f"{c}: {l}")

    def cancel(self):
        self.s.sendall(b"\x85")  # jog cancel: decelerate and flush

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="192.168.1.116")
    p.add_argument("--port", type=int, default=23)
    p.add_argument("--x", choices="+-", default="+", help="X direction")
    p.add_argument("--y", choices="+-", default="+", help="Y direction")
    p.add_argument("--size", type=float, default=100)
    p.add_argument("--feed", type=float, default=500)
    p.add_argument("--go", action="store_true", help="actually move")
    a = p.parse_args()
    if not 0 < a.size <= 100: p.error("size must be in (0, 100]")
    if not 0 < a.feed <= 1000: p.error("feed must be in (0, 1000]")

    f = Fluid(a.host, a.port)
    state, pos = f.status()
    if state != "Idle":
        sys.exit(f"Controller is {state}, not Idle; nothing sent.")
    x0, y0 = pos[:2]
    x1 = x0 + float(a.x + str(a.size))
    y1 = y0 + float(a.y + str(a.size))
    path = [(x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    print(f"Start X{x0:.3f} Y{y0:.3f}, about {4*a.size/a.feed*60:.0f}s")
    for x, y in path:
        print(f"  -> X{x:.3f} Y{y:.3f} F{a.feed:g}")
    if not a.go:
        print("Plan only; add --go to move.")
        return
    try:
        for x, y in path:
            f.command(f"$J=G53 G90 G21 X{x:.3f} Y{y:.3f} F{a.feed:g}")
            deadline = time.monotonic() + a.size / a.feed * 60 + 15
            while True:
                time.sleep(0.2)
                state, q = f.status()
                print(f"\r{state:8} X{q[0]:.3f} Y{q[1]:.3f}   ", end="", flush=True)
                if state == "Idle":
                    if abs(q[0]-x) > .02 or abs(q[1]-y) > .02:
                        raise RuntimeError("stopped before reaching target")
                    break
                if state != "Jog":
                    raise RuntimeError(f"unexpected state {state}")
                if time.monotonic() > deadline:
                    raise TimeoutError("move took too long")
            print()
        print("Done, back at start.")
    except BaseException as e:
        try:
            f.cancel()
            print("\nCancel sent.")
        except OSError:
            print("\nCANCEL NOT DELIVERED: cut machine power if it is moving.")
        sys.exit(f"Stopped: {type(e).__name__} {e}")

if __name__ == "__main__":
    main()
