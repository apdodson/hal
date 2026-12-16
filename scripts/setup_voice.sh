#!/usr/bin/env bash
# Download the piper voice once (en_US-lessac-medium).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$HERE/data/voices"
mkdir -p "$DEST"
BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
for f in en_US-lessac-medium.onnx.json en_US-lessac-medium.onnx; do
  if [[ ! -f "$DEST/$f" ]]; then
    echo "downloading $f"
    curl -sL "$BASE/$f?download=true" -o "$DEST/$f"
  fi
done
ls -la "$DEST"
echo "voice ready"
