#!/usr/bin/env bash
# Run H.A.L. (tailnet-only bind, HTTPS via Tailscale cert so the mic works:
# getUserMedia requires a secure context).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
HOST_IP="${HAL_BIND:-100.69.81.115}"
CERT="$HERE/data/certs/hal.crt"
KEY="$HERE/data/certs/hal.key"
# refresh cert if older than 60 days (tailscale certs last ~90)
if [[ -f "$CERT" && -n "$(find "$CERT" -mtime +60 2>/dev/null)" ]]; then
  tailscale cert --cert-file "$CERT" --key-file "$KEY" openclaw-kal.tail0defa1.ts.net || true
fi
cd "$HERE"
TLS_ARGS=()
if [[ -f "$CERT" && -f "$KEY" ]]; then
  TLS_ARGS=(--ssl-certfile "$CERT" --ssl-keyfile "$KEY")
fi
exec ./venv/bin/uvicorn app.main:app --host "$HOST_IP" --port 8310 "${TLS_ARGS[@]}"
