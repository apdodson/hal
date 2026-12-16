#!/usr/bin/env bash
# Run H.A.L. dev server (tailnet-only bind, like courtvision).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
HOST_IP="${HAL_BIND:-100.69.81.115}"
cd "$HERE"
exec ./venv/bin/uvicorn app.main:app --host "$HOST_IP" --port 8310
