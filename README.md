# FluidNC Web UI

Control a 3-axis CNC running [FluidNC](https://github.com/bdring/FluidNC) from a browser, over the network.
A Linux host streams the G-code over TCP (port 23), so closing the browser does not stop a job.

## Features

- Jogging, work zero, touch-plate Z probing
- File upload and editor; every job is checked against the allowed travel before it starts
- Height map scan for PCB milling, with Z correction while cutting
- Top and 3D view with done / buffered / not-run colours, and time left
- Live milling speed, travel speed and depth adjustment
- Speed and acceleration settings, several machines, network search
- Desktop and phone layouts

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
