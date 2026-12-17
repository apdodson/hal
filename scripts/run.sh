#!/usr/bin/env bash
# Run H.A.L. over HTTPS (iOS and browsers need a secure context for the mic).
#
# Configuration comes from the environment, or from an optional hal.env file in
# the repo root (copy hal.env.example). Nothing here is specific to one machine.
#   HAL_BIND   address to listen on (default 127.0.0.1; use your tailnet IP to
#              reach it from a phone)
#   HAL_PORT   port (default 8310)
#   HAL_HOST   the DNS name clients connect to, e.g. box.tailnet.ts.net. If set
#              and the `tailscale` CLI is present, a certificate is issued and
#              refreshed automatically.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -f "$HERE/hal.env" ]]; then set -a; source "$HERE/hal.env"; set +a; fi

HOST_IP="${HAL_BIND:-127.0.0.1}"
PORT="${HAL_PORT:-8310}"
CERT="${HAL_TLS_CERT:-$HERE/data/certs/hal.crt}"
KEY="${HAL_TLS_KEY:-$HERE/data/certs/hal.key}"

# issue / refresh a Tailscale cert (they last ~90 days; renew after 60)
if [[ -n "${HAL_HOST:-}" ]] && command -v tailscale >/dev/null 2>&1; then
  mkdir -p "$(dirname "$CERT")"
  if [[ ! -f "$CERT" || -n "$(find "$CERT" -mtime +60 2>/dev/null)" ]]; then
    tailscale cert --cert-file "$CERT" --key-file "$KEY" "$HAL_HOST" || true
  fi
fi

cd "$HERE"
TLS_ARGS=()
if [[ -f "$CERT" && -f "$KEY" ]]; then
  TLS_ARGS=(--ssl-certfile "$CERT" --ssl-keyfile "$KEY")
else
  echo "warning: no TLS certificate at $CERT — serving plain HTTP (the iOS app requires HTTPS)" >&2
fi
exec ./venv/bin/uvicorn app.main:app --host "$HOST_IP" --port "$PORT" "${TLS_ARGS[@]}"
