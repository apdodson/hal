"""Real brain: dual-path.

Fast path (default): direct streaming call to the conversational model on the
cmaclab rig (GLM-5.3-Flash). Sub-second time-to-first-token; no agent machinery.
Agent path: full OpenClaw gateway turn (tools, memory, approvals) — used when
the fast model flags that the request needs real capabilities (calendar,
files, messages, shell...). Prime directive: no big lags unless the task
genuinely needs them — so heavy path only on demand.

Credentials: cmaclab key lives in /root/.openclaw/workspace/.env (chmod 600),
read at call time, never hardcoded. Gateway token likewise from openclaw.json.
"""
from __future__ import annotations

import asyncio
import base64
import re
import uuid
from collections import OrderedDict
import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator

import httpx

_CFG = Path(os.environ.get("OPENCLAW_CONFIG", "/root/.openclaw/openclaw.json"))
_ENV = Path("/root/.openclaw/workspace/.env")

logger = logging.getLogger("hal.brain")

# Built-in brain LLM: any OpenAI-compatible endpoint. Defaults are the original
# author's; set HAL_LLM_BASE / HAL_LLM_MODEL / HAL_LLM_KEY to use your own.
FAST_MODEL = os.environ.get("HAL_LLM_MODEL", "GLM-5.3-Flash")
FAST_BASE = os.environ.get("HAL_LLM_BASE", "https://litellm.cmaclab.com/v1")
ESCALATION_MODEL = "ergo"  # Amazon's agentic reasoner: thinks on a separate
# channel (reasoning_content), speaks only in content — no TTS leakage.
AGENT_FLAG = "AGENT:"  # fast model emits this prefix when tools are needed

SYSTEM_FAST = (
    "You are {name}, a voice-first assistant. Reply conversationally in 2-4 "
    "short sentences unless asked for detail. No markdown, no emoji, plain "
    "spoken prose — this text is read aloud. "
    "If and only if the request needs real capabilities you do not have "
    "(calendar, files, email, messages, web search, shell, project data), "
    "reply with exactly 'AGENT:' followed by the user's request — nothing else. "
    "Never mention this handoff; the user just gets the answer."
)

SYSTEM_VOICE = (
    "You are {name}, a voice-first assistant. Reply conversationally in 2-4 "
    "short sentences unless asked for detail. No markdown, no emoji, plain "
    "spoken prose — this text is read aloud."
)

# Name the assistant uses for itself, per voice persona (spoken aloud by TTS).
PERSONA_NAME = {"hal": "9000", "jarvis": "Iron", "kitt": "Knight"}


def _identity(prompt: str, persona: str | None) -> str:
    """Fill in the assistant's name so each persona calls itself by its own name."""
    name = PERSONA_NAME.get(persona or "hal", PERSONA_NAME["hal"])
    return (prompt.replace("{name}", name)
            + f" Your name is {name}; always refer to yourself as {name} and"
              " never claim to be any other assistant.")


# Reply style per voice persona (client pairs persona with visual theme).
PERSONA_STYLE = {
    "hal": ("Voice persona: HAL 9000 — calm, soft-spoken, slow, perfectly "
            "even, polite and courteous, minimal pitch variation, quietly in "
            "control; measured precise pauses. No exclamation marks, no "
            "emotion even in tense moments."),
    "jarvis": ("Voice persona: JARVIS — refined British butler; brisk, "
               "efficient, articulate, warm-formal, dry understated wit; "
               "concise, impeccable manners."),
    "kitt": ("Voice persona: KITT — precise, quick-witted, slightly prim, "
             "confident and loyal, faintly sardonic good manners; "
             "retro-tech polish."),
}


def _env_key(name: str) -> str | None:
    """Generic env lookup incl. the workspace .env file (API keys policy)."""
    if os.environ.get(name):
        return os.environ[name]
    if _ENV.exists():
        for line in _ENV.read_text().splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip()
    return None


def _fast_key() -> str | None:
    """cmaclab key: env override first, then openclaw.json litellm provider
    (the authoritative source on this box; .env does not hold it)."""
    for var in ("HAL_LLM_KEY", "CMACLAB_API_KEY"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        cfg = json.loads(_CFG.read_text())
        return cfg["models"]["providers"]["litellm"]["apiKey"]
    except Exception:
        return None


def _gateway_base() -> str:
    return os.environ.get("OPENCLAW_GATEWAY_URL", "http://127.0.0.1:18789")


def _gateway_token() -> str:
    tok = os.environ.get("OPENCLAW_GATEWAY_TOKEN")
    if tok:
        return tok
    try:
        cfg = json.loads(_CFG.read_text())
        return cfg["gateway"]["auth"]["token"]
    except Exception as e:
        raise RuntimeError(
            "no OpenClaw gateway token: set OPENCLAW_GATEWAY_TOKEN "
            f"(and OPENCLAW_GATEWAY_URL), or OPENCLAW_CONFIG to your openclaw.json ({e})"
        ) from e


def _messages_with(text: str, system: str, history: list[dict] | None = None) -> list[dict]:
    """System + prior conversation + new user turn (history capped at 16)."""
    msgs = [{"role": "system", "content": system}]
    if history:
        msgs.extend(history[-16:])
    msgs.append({"role": "user", "content": text})
    return msgs


async def _stream_model(base: str, key: str, model: str, text: str,
                        system: str, history: list[dict] | None = None) -> AsyncIterator[str]:
    payload = {
        "model": model, "stream": True,
        "messages": _messages_with(text, system, history),
    }
    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("POST", f"{base}/chat/completions",
                                 headers={"Authorization": f"Bearer {key}"},
                                 json=payload) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                delta = (obj.get("choices") or [{}])[0].get("delta", {})
                piece = delta.get("content")
                if piece:
                    yield piece



# --- images returned by the agent --------------------------------------------
# The gateway's /v1/chat/completions message may carry images inline (content
# parts or markdown data URLs). They must never reach TTS (a base64 blob would
# be read aloud) and are too big for a WebSocket frame, so they are parked here
# and served over HTTPS at /media/<id>.
MEDIA: "OrderedDict[str, tuple[str, bytes]]" = OrderedDict()
_MEDIA_CAP = 16
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_MD_IMG = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)")
_DATA_URL = re.compile(r"^data:(image/[\w.+-]+);base64,(.+)$", re.S)


def store_image(mime: str, data: bytes) -> str:
    mid = uuid.uuid4().hex
    MEDIA[mid] = (mime, data)
    while len(MEDIA) > _MEDIA_CAP:
        MEDIA.popitem(last=False)
    return mid


def _image_from_ref(ref: str, fetch) -> tuple[str, bytes] | None:
    """Resolve a data: URL (or a gateway-hosted URL via `fetch`) to (mime, bytes)."""
    ref = (ref or "").strip()
    m = _DATA_URL.match(ref)
    try:
        if m:
            data = base64.b64decode(m.group(2), validate=False)
            return (m.group(1), data) if 0 < len(data) <= _MAX_IMAGE_BYTES else None
        if fetch and (ref.startswith("/") or ref.startswith(_gateway_base())):
            return fetch(ref)
    except Exception:
        logger.warning("could not load agent image", exc_info=True)
    return None


def split_message(message: dict, fetch=None) -> tuple[str, list[tuple[str, bytes]]]:
    """Split a gateway chat message into (speakable text, [(mime, bytes), ...])."""
    content = message.get("content")
    images: list[tuple[str, bytes]] = []
    texts: list[str] = []

    def add(img):
        if img:
            images.append(img)

    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind in ("text", "output_text"):
                texts.append(part.get("text") or "")
                continue
            ref = part.get("image_url") or part.get("url")
            if isinstance(ref, dict):
                ref = ref.get("url")
            if isinstance(ref, str):
                add(_image_from_ref(ref, fetch))
                continue
            src = part.get("source") if isinstance(part.get("source"), dict) else part
            b64 = src.get("b64_json") or src.get("data")
            if isinstance(b64, str):
                mime = src.get("media_type") or src.get("mime_type") or "image/png"
                try:
                    add((mime, base64.b64decode(b64)))
                except Exception:
                    logger.warning("bad base64 image part")
                continue
            logger.warning("unhandled content part type=%r keys=%s", kind, sorted(part))
        text = "\n".join(t for t in texts if t)
    else:
        text = content if isinstance(content, str) else ""

    # markdown images inside the text: load them, then strip them from speech
    for m in _MD_IMG.finditer(text):
        add(_image_from_ref(m.group(1), fetch))
    text = _MD_IMG.sub("", text)
    text = re.sub(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\s]+", "", text).strip()
    if images and not text:
        text = "Here is the image."
    return text, images


async def _openclaw_direct(text: str, persona: str | None = None,
                           history: list[dict] | None = None,
                           session_key: str | None = None,
                           images: list | None = None) -> str:
    """openclaw backend: every voice/typed turn IS an OpenClaw agent turn.

    Runs in the gateway agent with full tools + memory, landing in a persistent
    visible session (x-openclaw-session-key) — the same conversation continues
    from the web UI, Telegram, or any other client. Persona style rides on top;
    skill/tool chatter never reaches TTS (non-streaming surface).
    """
    system = _identity(SYSTEM_VOICE, persona) + (f"\n{PERSONA_STYLE[persona]}"
                             if persona in PERSONA_STYLE else "")
    headers = {"Authorization": f"Bearer {_gateway_token()}"}
    if session_key:
        headers["x-openclaw-session-key"] = session_key

    def _call() -> tuple[str, list]:
        with httpx.Client(timeout=180) as client:
            def fetch(ref: str):
                url = ref if ref.startswith("http") else _gateway_base() + ref
                resp = client.get(url, headers={"Authorization": headers["Authorization"]})
                resp.raise_for_status()
                mime = resp.headers.get("content-type", "image/png").split(";")[0]
                if len(resp.content) > _MAX_IMAGE_BYTES or not mime.startswith("image/"):
                    return None
                return mime, resp.content

            r = client.post(
                f"{_gateway_base()}/v1/chat/completions",
                headers=headers,
                # NOTE: no local history — the routed OpenClaw session owns the
                # conversation (its own memory + context); prepending HAL's
                # CONVO copy would duplicate every turn in the agent context.
                json={"model": "openclaw/main",
                      "messages": _messages_with(text, system, None)},
            )
            r.raise_for_status()
            data = r.json()
            message = (data.get("choices") or [{}])[0].get("message", {})
            return split_message(message, fetch)

    reply, found = await asyncio.to_thread(_call)
    if images is not None:
        images.extend(found)
    return reply.strip()


# Seconds to wait for the agent before speaking "One moment." Quick answers skip
# the acknowledgement entirely; slow ones get it without delaying the agent call.
ACK_DELAY = float(os.environ.get("HAL_ACK_DELAY", "1.2"))


async def _ack_then(coro) -> AsyncIterator[str]:
    """Run the agent call immediately (concurrently with any spoken ack) and
    yield AGENT_WAIT only if it is still running after ACK_DELAY seconds."""
    task = asyncio.ensure_future(coro)
    try:
        done, _ = await asyncio.wait({task}, timeout=ACK_DELAY)
        if not done:
            yield "AGENT_WAIT"
        yield await task
    finally:
        if not task.done():
            task.cancel()          # barge-in / disconnect: stop the agent call


async def stream_reply(text: str, history: list[dict] | None = None,
                       persona: str | None = None,
                       backend: str = "builtin",
                       session_key: str | None = None,
                       images: list | None = None) -> AsyncIterator[str]:
    """Yield reply deltas. Images the agent returns are appended to `images`.

    backend="openclaw": every turn is a real OpenClaw agent turn in the routed
    session — the full answer arrives as one piece (non-streaming: tool chatter
    never reaches TTS).
    backend="builtin": fast path first; escalate to the gateway agent only if
    the fast model flags AGENT: (checked on the first token before anything is
    spoken — never mid-sentence).

    Escalation protocol: yields the literal piece AGENT_WAIT first (caller may
    speak a short acknowledgement), then the final answer as one piece."""
    if backend == "openclaw":
        async for piece in _ack_then(_openclaw_direct(text, persona, history, session_key, images)):
            yield piece
        return

    fast_key = _fast_key()
    if not fast_key:
        # no fast path configured: straight to the escalation brain
        async for piece in _ack_then(_agent_reply_full(text, persona, history, session_key)):
            yield piece
        return

    buf = ""
    agent_mode = None  # None = undecided, True/False once known
    system = _identity(SYSTEM_FAST, persona) + (f"\n{PERSONA_STYLE[persona]}"
                            if persona in PERSONA_STYLE else "")
    async for piece in _stream_model(FAST_BASE, fast_key, FAST_MODEL, text, system, history):
        if agent_mode is False:
            yield piece
            continue
        buf += piece
        if agent_mode is None:
            head = buf.lstrip()
            if head.upper().startswith(AGENT_FLAG):
                agent_mode = True
                break
            # decided normal once we have enough text that cannot be AGENT:
            if len(head) >= len(AGENT_FLAG) + 1:
                agent_mode = False
                yield buf
                continue
    if agent_mode is None:
        # short reply that never disambiguated: decide on the whole text
        if buf.lstrip().upper().startswith(AGENT_FLAG):
            agent_mode = True
        else:
            agent_mode = False
            yield buf
    if agent_mode is True:
        request = buf.lstrip()[len(AGENT_FLAG):].strip() or text
        async for piece in _ack_then(_agent_reply_full(request, persona, history, session_key)):
            yield piece


async def _agent_reply_full(text: str, persona: str | None = None,
                            history: list[dict] | None = None,
                            session_key: str | None = None) -> str:
    """Escalation brain: ergo on cmaclab (agentic reasoner).

    Two-stage answer: ergo reasons (reasoning_content, discarded) then answers
    (content). Non-streaming here: the full content arrives as one piece, so
    tool-chatter-style leakage can never reach TTS. Falls back to the gateway
    agent (openclaw/main, full tools) when ergo is unreachable/empty.
    """
    system = _identity(SYSTEM_VOICE, persona) + (f"\n{PERSONA_STYLE[persona]}"
                             if persona in PERSONA_STYLE else "")

    def _ergo() -> str:
        with httpx.Client(timeout=90) as client:
            r = client.post(
                f"{FAST_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {_fast_key()}"},
                json={"model": ESCALATION_MODEL,
                      "messages": _messages_with(text, system, history),
                      "max_tokens": 900},
            )
            r.raise_for_status()
            data = r.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()

    def _gateway() -> str:
        headers = {"Authorization": f"Bearer {_gateway_token()}"}
        if session_key:
            headers["x-openclaw-session-key"] = session_key
        with httpx.Client(timeout=180) as client:
            r = client.post(
                f"{_gateway_base()}/v1/chat/completions",
                headers={"Authorization": f"Bearer {_gateway_token()}"},
                json={"model": "openclaw/main",
                      "messages": _messages_with(text, system, history)},
            )
            r.raise_for_status()
            data = r.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()

    try:
        reply = await asyncio.to_thread(_ergo)
        if reply:
            # ergo has no tools: it hands real-capability requests back
            if reply.lstrip().upper().startswith(AGENT_FLAG):
                return await asyncio.to_thread(_gateway)
            return reply
    except Exception:
        logger.warning("ergo escalation failed; falling back to gateway agent", exc_info=True)
    return await asyncio.to_thread(_gateway)


async def generate_reply(text: str) -> str:
    """Non-streaming fallback (tests / offline debugging)."""
    parts: list[str] = []
    async for p in stream_reply(text):
        parts.append(p)
    return "".join(parts).strip()
