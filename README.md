# H.A.L. — Hands-free Agent Link

Voice-first two-way agent client. Talk to your agent; it talks back — fast.
Sessions are logged so nothing said by voice is ever lost.

**Design principle #1: conversation speed is the product.** No big lags unless
a genuinely complex task is being discussed. Silence is the only unforgivable
lag — say "give me a minute on that" instead of going quiet.

## What v0 is

A single-process web app on this box:

- **WebSocket audio loop**: browser mic → 16 kHz s16le frames → server →
  streaming partial transcripts → reply → sentence-chunked TTS → playback
- **STT**: faster-whisper `tiny.en` (int8, CPU) with streamed partials
- **TTS**: piper (`en_US-lessac-medium`) resampled to 16 kHz; per-sentence
  synthesis so first audio leaves ~immediately after the reply is decided
- **Session fabric v0**: every exchange appended to `data/sessions.jsonl`
  (and visible to other sessions on this box). v1 writes into OpenClaw's
  real session store.
- **Three visual themes** (one canvas renderer, state-driven):
  🔴 HAL 9000 pulsing red light · 🕸 Jarvis neural net · 📻 Retro speaker VU meters

## Latency budget (targets)

| Stage | Target |
|---|---|
| STT partials | ≤ 500 ms after speech starts |
| speech-end → first audio (chat-scale questions) | < 300 ms think + < 300 ms TTS |
| Visible latency meter | always on (stt / think / first-audio) |

## Layout

```
app/main.py        FastAPI + /ws audio protocol
app/stt.py         faster-whisper transcriber (streaming partials)
app/tts.py         piper speaker (16k wire format)
app/static/        index.html (themes + audio client), worklet.js
scripts/           setup_voice.sh, run.sh, hal.service
data/sessions.jsonl  voice session log (nothing is lost)
```

## Run

```
./scripts/setup_voice.sh   # once: download piper voice
systemctl --user start hal
```

Then open `http://<tailnet-host>:8310/` and hold the talk button.

## v1 roadmap

1. Real brain: route turns to the OpenClaw gateway (agent session) instead of
   the echo brain — one coroutine, unchanged audio path
2. Sessions written into OpenClaw's session fabric (tagged `source: voice`)
3. Barge-in: server-side VAD gate cancels TTS playback the moment you speak
4. Wake-word hands-free mode (openWakeWord) alongside push-to-talk
5. Voice personality per theme (HAL monotone preset etc.)
