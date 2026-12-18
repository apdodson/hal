"""H.A.L. — Hands-free Agent Link.

Voice-first two-way agent client. v0: WebSocket audio loop on this box.

Design principle #1: conversation speed is the product.
  * streaming STT (partial results) and streaming TTS (sentence-chunked)
  * no big lags unless a genuinely complex task is discussed
  * silence is the only unforgivable lag: say "give me a minute" instead

States: idle -> listening -> thinking -> speaking (drives the visual themes).

Conversation model: ONE conversation across voice and typed input, persisted
in data/sessions.jsonl and replayed into brain context on startup — the voice
may change but it is one conversation.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import time
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from .brain import MEDIA, stream_reply, store_image
from .stt import Transcriber
from .tts import Speaker

HERE = Path(__file__).resolve().parent.parent
STATIC = HERE / "app" / "static"

logger = logging.getLogger("hal")

transcriber = Transcriber()
speaker = Speaker()

import logging
logger = logging.getLogger("hal.main")

app = FastAPI(title="HAL", version="0.3.2")

SESSION_LOG_PATH = HERE / "data" / "sessions.jsonl"
SESSION_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

# --- one shared conversation (voice + typed), persisted across restarts ------
CONVO: list[dict] = []
HISTORY_CAP = 16  # turns sent to the brain


def _load_convo() -> None:
    if not SESSION_LOG_PATH.exists():
        return
    for line in SESSION_LOG_PATH.read_text().splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("user"):
            CONVO.append({"role": "user", "content": e["user"]})
        elif e.get("assistant"):
            CONVO.append({"role": "assistant", "content": e["assistant"]})


_load_convo()


def _remember(entry: dict) -> None:
    with SESSION_LOG_PATH.open("a") as f:
        f.write(json.dumps(entry) + "\n")


@app.get("/auditions/manifest.json")
async def auditions_manifest():
    """Voice audition manifest (data/auditions/manifest.json)."""
    from fastapi.responses import JSONResponse
    from pathlib import Path
    p = Path(HERE / "data" / "auditions" / "manifest.json")
    if p.exists():
        return JSONResponse(json.loads(p.read_text()))
    return JSONResponse([])

@app.get("/auditions/{name}.wav")
async def audition_wav(name: str):
    """Serve one audition wav (name is [a-z0-9_] only — no traversal)."""
    from fastapi.responses import Response
    import re as _re
    if not _re.fullmatch(r"[a-z0-9_]+", name):
        return Response(status_code=404)
    path = HERE / "data" / "auditions" / f"{name}.wav"
    if not path.exists():
        return Response(status_code=404)
    return Response(content=path.read_bytes(), media_type="audio/wav")

# Drop folder for images the agent generates asynchronously (the gateway never
# pushes those into HAL's turn). Any new image file appearing here while a client
# is connected is sent to that client. Override with HAL_MEDIA_DIR.
MEDIA_DIR = Path(os.environ.get("HAL_MEDIA_DIR", str(HERE / "data" / "media")))
MEDIA_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif"}
MEDIA_MAX_BYTES = 12 * 1024 * 1024


@app.get("/media/{mid}")
async def media(mid: str):
    """Serve an image the agent produced (id is an unguessable uuid; tailnet-only)."""
    from fastapi.responses import Response
    import re as _re
    item = MEDIA.get(mid) if _re.fullmatch(r"[0-9a-f]{32}", mid) else None
    if not item:
        return Response(status_code=404)
    return Response(content=item[1], media_type=item[0])

@app.get("/healthz")
def healthz():
    return JSONResponse({"ok": True, "service": "hal", "version": "0.3.3",
                         "turns": len(CONVO)})


@app.post("/reset")
def reset_convo():
    """Flush the shared conversation (voice+typed). Escalation-proof."""
    CONVO.clear()
    return JSONResponse({"ok": True, "turns": len(CONVO)})


@app.get("/")
def index():
    # no-cache: an old cached page renders every event twice (old JS + new JS
    # handlers, or a zombie socket) — this class of bug must never come back
    return FileResponse(STATIC / "index.html", headers={
        "Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"})


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    """Protocol: JSON control + binary 16k mono s16le mic frames.

    client -> server: {"type":"start"}  begin listening (turn cancelled if one
                       is active -> client receives {"type":"clear"} to flush)
                      {"type":"stop"}   end-of-speech
                      {"type":"text","text":...}  typed input (same conversation)
                      {"type":"persona","persona":"hal|jarvis|kitt"}  voice+style
    server -> client: state / partial / transcript / reply / latency / clear
    """
    await ws.accept()
    state = "idle"
    await ws.send_json({"type": "state", "state": state})

    audio_q: "queue.Queue[bytes | None]" = queue.Queue()
    turn_task: asyncio.Task | None = None
    persona = "hal"  # voice+style; client sends {"type":"persona",...}
    # BYO backend: env default, per-connection override via {"type":"backend"}
    backend = os.environ.get("HAL_BACKEND", "builtin")  # builtin | openclaw
    session_key = os.environ.get("HAL_SESSION_KEY", "")  # e.g. agent:main:hal-voice

    async def watch_media() -> None:
        """Announce image files that appear in MEDIA_DIR after this client connected."""
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        started = time.time() - 1
        sizes: dict[Path, int] = {}      # last seen size: a file is ready once it stops growing
        done: set[Path] = set()
        while True:
            await asyncio.sleep(1.0)
            try:
                for p in MEDIA_DIR.iterdir():
                    ext = p.suffix.lower()
                    if (ext not in MEDIA_EXT or p in done or p.is_symlink()
                            or not p.is_file()):
                        continue
                    st = p.stat()
                    if st.st_mtime < started:
                        continue
                    if sizes.get(p) != st.st_size:
                        sizes[p] = st.st_size
                        continue
                    done.add(p)
                    if st.st_size == 0 or st.st_size > MEDIA_MAX_BYTES:
                        logger.warning("skipping media file %s (%d bytes)", p.name, st.st_size)
                        continue
                    mid = store_image(MEDIA_EXT[ext], p.read_bytes())
                    await ws.send_json({"type": "image", "id": mid, "mime": MEDIA_EXT[ext],
                                        "url": f"/media/{mid}", "bytes": st.st_size})
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("media watcher stopped")
                return

    media_task = asyncio.ensure_future(watch_media())

    async def _cancel_turn() -> None:
        nonlocal turn_task
        media_task.cancel()
        if turn_task and not turn_task.done():
            turn_task.cancel()
            try:
                await turn_task
            except asyncio.CancelledError:
                pass
            await ws.send_json({"type": "clear"})

    async def transcribe_turn() -> tuple[str, int]:
        t0 = time.perf_counter()
        chunks: list[bytes] = []
        partial_task: asyncio.Task | None = None

        async def _partial(snapshot: bytes) -> None:
            text = await transcriber.transcribe(snapshot)
            if text:
                await ws.send_json({"type": "partial", "text": text})

        while True:
            try:
                item = await asyncio.to_thread(audio_q.get, True, 0.1)
            except queue.Empty:
                continue
            if item is None:
                break
            chunks.append(item)
            # Partials run in the background and never queue up: at most one in
            # flight, so a long utterance no longer re-transcribes its whole
            # buffer back-to-back, and the audio queue keeps draining.
            if len(chunks) % 8 == 0 and (partial_task is None or partial_task.done()):
                partial_task = asyncio.ensure_future(_partial(b"".join(chunks)))
        if partial_task and not partial_task.done():
            partial_task.cancel()      # the final pass supersedes it
        text = await transcriber.transcribe(b"".join(chunks))
        return text, int((time.perf_counter() - t0) * 1000)

    async def run_turn(text: str, stt_ms: int = 0) -> None:
        nonlocal state
        await ws.send_json({"type": "transcript", "text": text})
        _remember({"ts": time.time(), "source": "voice", "user": text})
        CONVO.append({"role": "user", "content": text})

        state = "thinking"
        await ws.send_json({"type": "state", "state": state})
        t1 = time.perf_counter()

        state = "speaking"
        first_audio_ms = None
        think_ms = None
        chunk_i = 0
        buf = ""
        full_reply = ""
        import re
        # history EXCLUDES the live text: the user message is already appended
        # to CONVO above, so slicing [-HISTORY_CAP:] made the brain receive the
        # turn twice (history[-1] + text) — the "your message arrived twice" bug.
        history = CONVO[-HISTORY_CAP-1:-1]
        images: list = []
        async for piece in stream_reply(text, history, persona,
                                        backend=backend,
                                        session_key=session_key,
                                        images=images):
            if piece == "AGENT_WAIT":
                await ws.send_json({"type": "reply", "index": chunk_i, "text": "One moment."})
                pcm = await speaker.synthesize("One moment.", persona)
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
                # first sentence may be short so audio starts sooner
                min_len = 12 if chunk_i == 0 else 40
                m = re.search(r"^(.{%d,}?[.!?])(\s|$)" % min_len, buf, re.S)
                if not m:
                    break
                sent = m.group(1)
                buf = buf[m.end():]
                pcm = await speaker.synthesize(sent, persona)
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
            pcm = await speaker.synthesize(buf, persona)
            if first_audio_ms is None:
                first_audio_ms = int((time.perf_counter() - t1) * 1000)
                await ws.send_json({"type": "latency", "stt_ms": stt_ms,
                                    "think_ms": think_ms, "first_audio_ms": first_audio_ms})
            await ws.send_json({"type": "reply", "index": chunk_i, "text": buf})
            await ws.send_bytes(pcm)
        for mime, data in images:
            mid = store_image(mime, data)
            await ws.send_json({"type": "image", "id": mid, "mime": mime,
                                "url": f"/media/{mid}", "bytes": len(data)})
        _remember({"ts": time.time(), "source": "voice", "assistant": full_reply})
        CONVO.append({"role": "assistant", "content": full_reply})
        state = "idle"
        await ws.send_json({"type": "state", "state": state})

    async def voice_turn() -> None:
        nonlocal state
        try:
            text, stt_ms = await transcribe_turn()
            if not text.strip():
                state = "idle"
                await ws.send_json({"type": "state", "state": state})
                return
            await run_turn(text, stt_ms)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # never leave the client stuck in "listening" on a failed turn
            logger.exception("voice_turn failed")
            state = "idle"
            try:
                await ws.send_json({"type": "state", "state": state})
                await ws.send_json({"type": "error", "message": f"turn failed: {e}"})
            except Exception:
                pass

    async def typed_turn(text: str) -> None:
        """Typed input with the same error surfacing as voice turns."""
        try:
            await run_turn(text, 0)
        except Exception as e:
            logger.exception("typed_turn failed")
            state = "idle"
            try:
                await ws.send_json({"type": "state", "state": state})
                await ws.send_json({"type": "error", "message": f"turn failed: {e}"})
            except Exception:
                pass

    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if "bytes" in msg and msg["bytes"]:
                if state == "listening":
                    audio_q.put(msg["bytes"])
                continue
            if not msg.get("text"):
                continue
            ctrl = json.loads(msg["text"])
            t = ctrl.get("type")
            if t == "start":
                await _cancel_turn()
                while not audio_q.empty():  # drop stale audio
                    audio_q.get_nowait()
                state = "listening"
                await ws.send_json({"type": "state", "state": state})
                turn_task = asyncio.ensure_future(voice_turn())
            elif t == "stop":
                audio_q.put(None)
            elif t == "text":
                await _cancel_turn()
                text = (ctrl.get("text") or "").strip()
                if text:
                    turn_task = asyncio.ensure_future(typed_turn(text))
            elif t == "persona":
                name = ctrl.get("persona") or "hal"
                if name in ("hal", "jarvis", "kitt"):
                    persona = name  # next turns speak + reason in this style
            elif t == "backend":
                # per-connection brain switch: builtin (HAL's own escalation
                # chain) or openclaw (every turn = a real agent turn in the
                # routed session, tools+memory, visible everywhere)
                b = ctrl.get("backend") or "builtin"
                if b in ("builtin", "openclaw"):
                    backend = b
                    session_key = (ctrl.get("session_key") or session_key or
                                   os.environ.get("HAL_SESSION_KEY", ""))
                    await ws.send_json({"type": "state", "state": "idle",
                                        "backend": backend,
                                        "session_key": session_key or None})
    except WebSocketDisconnect:
        pass
    finally:
        if turn_task and not turn_task.done():
            turn_task.cancel()
