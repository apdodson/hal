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
import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator

import httpx

_CFG = Path("/root/.openclaw/openclaw.json")
_ENV = Path("/root/.openclaw/workspace/.env")

logger = logging.getLogger("hal.brain")

FAST_MODEL = "GLM-5.3-Flash"
FAST_BASE = "https://litellm.cmaclab.com/v1"
ESCALATION_MODEL = "ergo"  # Amazon's agentic reasoner: thinks on a separate
# channel (reasoning_content), speaks only in content — no TTS leakage.
AGENT_FLAG = "AGENT:"  # fast model emits this prefix when tools are needed

SYSTEM_FAST = (
    "You are H.A.L., a voice-first assistant. Reply conversationally in 2-4 "
    "short sentences unless asked for detail. No markdown, no emoji, plain "
    "spoken prose — this text is read aloud. "
    "If and only if the request needs real capabilities you do not have "
    "(calendar, files, email, messages, web search, shell, project data), "
    "reply with exactly 'AGENT:' followed by the user's request — nothing else. "
    "Never mention this handoff; the user just gets the answer."
)

SYSTEM_VOICE = (
    "You are H.A.L., a voice-first assistant. Reply conversationally in 2-4 "
    "short sentences unless asked for detail. No markdown, no emoji, plain "
    "spoken prose — this text is read aloud."
)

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
    if os.environ.get("CMACLAB_API_KEY"):
        return os.environ["CMACLAB_API_KEY"]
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
    cfg = json.loads(_CFG.read_text())
    return cfg["gateway"]["auth"]["token"]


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


async def _openclaw_direct(text: str, persona: str | None = None,
                           history: list[dict] | None = None,
                           session_key: str | None = None) -> str:
    """openclaw backend: every voice/typed turn IS an OpenClaw agent turn.

    Runs in the gateway agent with full tools + memory, landing in a persistent
    visible session (x-openclaw-session-key) — the same conversation continues
    from the web UI, Telegram, or any other client. Persona style rides on top;
    skill/tool chatter never reaches TTS (non-streaming surface).
    """
    system = SYSTEM_VOICE + (f"\n{PERSONA_STYLE[persona]}"
                             if persona in PERSONA_STYLE else "")
    headers = {"Authorization": f"Bearer {_gateway_token()}"}
    if session_key:
        headers["x-openclaw-session-key"] = session_key

    def _call() -> str:
        with httpx.Client(timeout=180) as client:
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
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()

    return await asyncio.to_thread(_call)


async def stream_reply(text: str, history: list[dict] | None = None,
                       persona: str | None = None,
                       backend: str = "builtin",
                       session_key: str | None = None) -> AsyncIterator[str]:
    """Yield reply deltas.

    backend="openclaw": every turn is a real OpenClaw agent turn in the routed
    session — the full answer arrives as one piece (non-streaming: tool chatter
    never reaches TTS).
    backend="builtin": fast path first; escalate to the gateway agent only if
    the fast model flags AGENT: (checked on the first token before anything is
    spoken — never mid-sentence).

    Escalation protocol: yields the literal piece AGENT_WAIT first (caller may
    speak a short acknowledgement), then the final answer as one piece."""
    if backend == "openclaw":
        yield "AGENT_WAIT"
        yield await _openclaw_direct(text, persona, history, session_key)
        return

    fast_key = _fast_key()
    if not fast_key:
        # no fast path configured: straight to the escalation brain
        yield "AGENT_WAIT"
        yield await _agent_reply_full(text, persona, history, session_key)
        return

    buf = ""
    agent_mode = None  # None = undecided, True/False once known
    system = SYSTEM_FAST + (f"\n{PERSONA_STYLE[persona]}"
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
        yield "AGENT_WAIT"
        yield await _agent_reply_full(request, persona, history, session_key)


async def _agent_reply_full(text: str, persona: str | None = None,
                            history: list[dict] | None = None,
                            session_key: str | None = None) -> str:
    """Escalation brain: ergo on cmaclab (agentic reasoner).

    Two-stage answer: ergo reasons (reasoning_content, discarded) then answers
    (content). Non-streaming here: the full content arrives as one piece, so
    tool-chatter-style leakage can never reach TTS. Falls back to the gateway
    agent (openclaw/main, full tools) when ergo is unreachable/empty.
    """
    system = SYSTEM_VOICE + (f"\n{PERSONA_STYLE[persona]}"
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
