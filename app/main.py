"""H.A.L. — Hands-free Agent Link.

Voice-first two-way agent client. v0: WebSocket audio loop on this box.

Design principle #1: conversation speed is the product.
  * streaming STT (partial results) and streaming TTS (sentence-chunked)
  * no big lags unless a genuinely complex task is discussed
  * silence is the only unforgivable lag: say "give me a minute" instead

States: idle -> listening -> thinking -> speaking (drives the visual themes).
"""
from __future__ import annotations

import asyncio
import json
import queue
import struct
import time
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from .brain import stream_reply, generate_reply
from .stt import Transcriber
from .tts import Speaker

HERE = Path(__file__).resolve().parent.parent
STATIC = HERE / "app" / "static"

# --- model handles (loaded once at import; small download on first run) -----
transcriber = Transcriber()
speaker = Speaker()

app = FastAPI(title="HAL", version="0.1.0")

# --- simple in-memory session fabric (v0) -----------------------------------
# Every voice exchange is appended here with a transcript so "nothing is
# lost": later websockets (and any other session on this box) can read the
# history. v1 goal: write these into OpenClaw's real session fabric.
SESSION_LOG: list[dict] = []
SESSION_LOG_PATH = HERE / "data" / "sessions.jsonl"
SESSION_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)


def _remember(entry: dict) -> None:
    SESSION_LOG.append(entry)
    with SESSION_LOG_PATH.open("a") as f:
        f.write(json.dumps(entry) + "\n")


@app.get("/healthz")
def healthz():
    return JSONResponse({"ok": True, "service": "hal", "version": "0.1.0"})


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# --- response pipeline -------------------------------------------------------
# v0.2: real brain via the OpenClaw gateway (brain.stream_reply, token-
# streamed so the first sentence is spoken while the rest generates).
# _echo_reply below is the offline fallback for debugging the audio path.


async def _echo_reply(text: str) -> str:
    """Offline fallback brain: proves the audio loop without the gateway."""
    await asyncio.sleep(0.15)
    t = text.strip()
    if not t:
        return "I'm listening."
    if t.endswith("?"):
        return f"You asked: {t} That's a good question — the real brain lands in v1."
    return f"Heard you say: {t}"


def _split_sentences(text: str) -> list[str]:
    """Split for streaming TTS: first chunk leaves fast."""
    import re
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p] or [text]


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    """Audio protocol (JSON control + binary 16kHz mono s16le frames):

    client -> server: {"type":"start"}            begin a turn (push-to-talk or VAD)
                      binary frames...            mic audio
                      {"type":"stop"}             end-of-speech -> transcribe -> reply
    server -> client: {"type":"state","state":"listening|thinking|speaking"}
                      {"type":"partial","text":...}          streaming STT partials
                      {"type":"transcript","text":...}       final user transcript
                      {"type":"reply_start"}                 brain decided, TTS begins
                      {"type":"reply","text":...}            each sentence as it is spoken
                      {"type":"latency","stt_ms":...,"first_audio_ms":...}
                      {"type":"error","message":...}
    """
    await ws.accept()
    state = "idle"
    await ws.send_json({"type": "state", "state": state})

    audio_q: "queue.Queue[bytes | None]" = queue.Queue()
    loop = asyncio.get_running_loop()

    def _put(item):
        audio_q.put(item)

    async def recv_audio():
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    _put(None)
                    return
                if "bytes" in msg and msg["bytes"]:
                    _put(msg["bytes"])
                elif "text" in msg and msg["text"]:
                    data = json.loads(msg["text"])
                    if data.get("type") == "stop":
                        _put(None)
                        return
        except WebSocketDisconnect:
            _put(None)

    async def transcribe_turn() -> tuple[str, float]:
        """Consume queued audio until None; stream STT; return (text, stt_ms)."""
        t0 = time.perf_counter()
        chunks: list[bytes] = []
        first_partial_sent = False
        loop_task = asyncio.ensure_future(recv_audio())
        try:
            while True:
                try:
                    item = await asyncio.to_thread(audio_q.get, True, 0.05)
                except queue.Empty:
                    if loop_task.done():
                        break
                    continue
                if item is None:
                    break
                chunks.append(item)
                # stream partials from the audio collected so far
                if len(chunks) % 8 == 0:  # every ~0.5s of audio
                    text = await transcriber.transcribe(b"".join(chunks))
                    if text and not first_partial_sent:
                        first_partial_sent = True
                        lat = int((time.perf_counter() - t0) * 1000)
                        await ws.send_json({"type": "latency", "stt_partial_ms": lat})
                    if text:
                        await ws.send_json({"type": "partial", "text": text})
            text = await transcriber.transcribe(b"".join(chunks))
        finally:
            if not loop_task.done():
                loop_task.cancel()
        stt_ms = int((time.perf_counter() - t0) * 1000)
        return text, stt_ms

    async def run_turn(text: str, stt_ms: int = 0):
        """Shared reply pipeline: transcript -> brain stream -> TTS -> idle."""
        nonlocal state
        await ws.send_json({"type": "transcript", "text": text})
        _remember({"ts": time.time(), "source": "voice", "user": text})

        state = "thinking"
        await ws.send_json({"type": "state", "state": state})
        t1 = time.perf_counter()

        # stream the reply: speak each sentence as soon as it exists
        state = "speaking"
        first_audio_ms = None
        think_ms = None
        chunk_i = 0
        buf = ""
        full_reply = ""
        import re
        async for piece in stream_reply(text):
            if piece == "AGENT_WAIT":
                await ws.send_json({"type": "reply", "index": chunk_i, "text": "One moment."})
                pcm = await speaker.synthesize("One moment.")
                chunk_i += 1
                await ws.send_bytes(pcm)
                continue
            full_reply += piece
            buf += piece
            if think_ms is None:
                think_ms = int((time.perf_counter() - t1) * 1000)
                await ws.send_json({"type": "state", "state": state})
                await ws.send_json({"type": "reply_start"})
            while True:
                m = re.search(r"^(.{40,}?[.!?])(\s|$)", buf, re.S)
                if not m:
                    break
                sent = m.group(1)
                buf = buf[m.end():]
                pcm = await speaker.synthesize(sent)
                if first_audio_ms is None:
                    first_audio_ms = int((time.perf_counter() - t1) * 1000)
                    await ws.send_json({"type": "latency", "stt_ms": stt_ms,
                                        "think_ms": think_ms, "first_audio_ms": first_audio_ms})
                await ws.send_json({"type": "reply", "index": chunk_i, "text": sent})
                chunk_i += 1
                await ws.send_bytes(pcm)
        if think_ms is None:
            think_ms = int((time.perf_counter() - t1) * 1000)
            await ws.send_json({"type": "state", "state": state})
            await ws.send_json({"type": "reply_start"})
        if buf.strip():
            pcm = await speaker.synthesize(buf)
            if first_audio_ms is None:
                first_audio_ms = int((time.perf_counter() - t1) * 1000)
                await ws.send_json({"type": "latency", "stt_ms": stt_ms,
                                    "think_ms": think_ms, "first_audio_ms": first_audio_ms})
            await ws.send_json({"type": "reply", "index": chunk_i, "text": buf})
            await ws.send_bytes(pcm)
        _remember({"ts": time.time(), "source": "voice", "assistant": full_reply})
        state = "idle"
        await ws.send_json({"type": "state", "state": state})

    try:
        while True:
            ctrl = json.loads(await ws.receive_text())
            if ctrl.get("type") == "text":
                # typed input: skip the audio loop entirely
                await run_turn(ctrl.get("text", "").strip(), stt_ms=0)
                continue
            if ctrl.get("type") != "start":
                continue
            state = "listening"
            await ws.send_json({"type": "state", "state": state})
            await ws.send_json({"type": "latency", "stt_start_ms": int(time.time() * 1000) % 100000})

            text, stt_ms = await transcribe_turn()
            if not text.strip():
                state = "idle"
                await ws.send_json({"type": "state", "state": state})
                continue
            await run_turn(text, stt_ms)
    except WebSocketDisconnect:
        return
    except Exception as e:  # keep the socket protocol honest on faults
        try:
            await ws.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
