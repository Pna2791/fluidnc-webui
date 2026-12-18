# FluidNC Web UI

Control a 3-axis CNC running [FluidNC](https://github.com/bdring/FluidNC) from a browser, over the network.
A Linux host streams the G-code over TCP (port 23), so closing the browser does not stop a job.

![A PCB job running: done paths in green, buffered in orange, not yet run in blue, over the scanned height map](docs/images/job.png)

## Features

- Jogging, work zero, touch-plate Z probing
- File upload and editor; every job is checked against the allowed travel before it starts
- Height map scan for PCB milling, with Z correction while cutting
- Top and 3D view with done / buffered / not-run colours, and time left
- Live milling speed, travel speed and depth adjustment
- Speed and acceleration settings, several machines, network search
- Desktop and phone layouts

## Screenshots

Taken with the built-in controller simulator.

**3D view of a running job.** Turn, zoom and move it with the mouse or touch.

![3D view of a job in progress](docs/images/job-3d.png)

**Height map.** Probes the copper in a grid. Jobs then follow the surface, so the cut depth stays even on a warped or tilted board.

![3D height map of a scanned board](docs/images/heightmap.png)

**Phone layout.** Tabs at the bottom, with STOP and the position always visible.

![Move, Job and Map screens on a phone](docs/images/mobile.png)

**Machine settings.** Choose or find a machine, and set speed, acceleration and the allowed travel.

![Machine settings tab](docs/images/settings.png)

## Run

```sh
cd webui
cp .env.example .env    # set your controller's address
mkdir -p data
docker compose up -d --build
```

Open http://localhost:8095 and press **Connect**.

## Safety

- **Have a physical E-stop or power switch within reach.** The STOP button needs a working network connection.
  FluidNC's port 23 service has been seen to hang during testing (v4.0.1), and STOP cannot get through then.
- There is no login. Anyone who can open the page can move the machine. Never expose it to the internet.
- The allowed travel is measured from where the controller was powered on, unless the machine is homed.
- Console commands are not checked against the limits.

## Tests

The tests use a simulated controller and never contact a real machine. They need Docker and the Python `websockets` package.

```sh
webui/tests/run.sh
```

## Command-line tools

`square.py`, `stream.py`, `bench.py` and `soak.py` talk to the controller directly.
`square.py` and `stream.py` only move the machine with `--go`.
