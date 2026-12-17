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
  🔴 9000 pulsing red light · 🕸 Iron holographic HUD · Knight voice-box level meter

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

## Set up your own server

You run one H.A.L. server per person, next to your OpenClaw gateway. The iOS app
only ever talks to this server; your gateway token never leaves it.

1. **Install** (Python 3.11+): create `venv`, then
   `pip install fastapi "uvicorn[standard]" httpx numpy faster-whisper piper-tts`.
2. **Voices:** `./scripts/setup_voice.sh` (downloads the piper models into
   `data/voices/`; they are not in git).
3. **Configure:** `cp hal.env.example hal.env` and edit it (see below).
4. **HTTPS:** iOS needs TLS for the microphone. With Tailscale, set `HAL_HOST` to
   the machine's `*.ts.net` name and `run.sh` issues a real certificate with
   `tailscale cert`, so the app connects with no prompts. Otherwise provide
   `HAL_TLS_CERT` / `HAL_TLS_KEY` (Let's Encrypt, a reverse proxy, ...). A
   self-signed certificate also works: the app shows its fingerprint and asks you
   to approve it once.
5. **Run:** `systemctl --user start hal` (edit the paths in `scripts/hal.service`
   if you are not in `/opt/hal`), or just `./scripts/run.sh`.
6. **In the app:** Settings (gear icon) > Add server > `your-host:8310`.

## Connect your own agent

Set these in `hal.env` (or the environment):

| Variable | Purpose |
|---|---|
| `OPENCLAW_GATEWAY_URL` | Your gateway, default `http://127.0.0.1:18789` |
| `OPENCLAW_GATEWAY_TOKEN` | Your gateway token (stays on the server) |
| `HAL_BACKEND` | `openclaw` (your agent session) or `builtin` |
| `HAL_SESSION_KEY` | Session to continue, sent as `x-openclaw-session-key`. Use a different key per person: two people sharing a key share one conversation |

In `openclaw` mode every voice or typed turn is a real turn in that agent
session (tools, memory, visible in the Control UI). The app can also switch brain
and session key per server in Settings.

`builtin` mode needs no agent, only an OpenAI-compatible LLM: set `HAL_LLM_BASE`,
`HAL_LLM_MODEL` and `HAL_LLM_KEY`.

### Images

Images an agent returns inside a reply are shown in the app automatically.
Images generated asynchronously arrive in the agent session as a later turn, which
H.A.L. is never sent. To get those to the phone, have your agent save them into
`data/media/` (or `HAL_MEDIA_DIR`): any new image file there is pushed to
connected apps.

## v1 roadmap

1. Real brain: route turns to the OpenClaw gateway (agent session) instead of
   the echo brain — one coroutine, unchanged audio path
2. Sessions written into OpenClaw's session fabric (tagged `source: voice`)
3. Barge-in: server-side VAD gate cancels TTS playback the moment you speak
4. Wake-word hands-free mode (openWakeWord) alongside push-to-talk
5. Voice personality per theme (HAL monotone preset etc.)
