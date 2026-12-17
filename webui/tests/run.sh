#!/bin/bash
# Build, then test the image against the simulator. Usage: tests/run.sh [python-with-websockets]
cd "$(dirname "$0")/.." || exit 1
PY=${1:-python3}; T=$(mktemp -d)
docker compose build -q || exit 1
PYTHONDONTWRITEBYTECODE=1 python3 tests/sim.py & export SIM_PID=$!
docker run -d --name cnc-webui-test --network host --user "$(id -u)" -e LISTEN=127.0.0.1 -e PORT=8099 \
  -e FLUIDNC_HOST=127.0.0.1 -e FLUIDNC_PORT=2325 -e FIND_PORT=8098 -v "$T":/data webui-cnc-webui >/dev/null
sleep 3; timeout 240 "$PY" -u tests/test_e2e.py; echo "exit $?"
docker logs cnc-webui-test 2>&1 | grep -iE -A15 'traceback|error' | tail -40
docker rm -f cnc-webui-test >/dev/null; kill $SIM_PID 2>/dev/null; rm -rf "$T"
