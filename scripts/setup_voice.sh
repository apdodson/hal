#!/usr/bin/env bash
# Download the piper voice models H.A.L. uses (see PERSONAS in app/tts.py):
#   en_US-libritts_r-medium  (9000 + Knight: different speaker ids, one model)
#   en_GB-alan-medium        (Iron)
# Models are not stored in git; run this once on the server.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$HERE/data/voices"
mkdir -p "$DEST"

fetch() {  # <lang_region> <voice> <quality>
  local lr="$1" voice="$2" q="$3" lang="${1%%_*}"
  local base="https://huggingface.co/rhasspy/piper-voices/resolve/main/$lang/$lr/$voice/$q"
  for f in "$lr-$voice-$q.onnx.json" "$lr-$voice-$q.onnx"; do
    if [[ ! -s "$DEST/$f" ]]; then
      echo "downloading $f"
      curl -fL --retry 3 "$base/$f?download=true" -o "$DEST/$f.part"
      mv "$DEST/$f.part" "$DEST/$f"
    fi
  done
}

fetch en_US libritts_r medium
fetch en_GB alan medium
ls -la "$DEST"
echo "voices ready"
