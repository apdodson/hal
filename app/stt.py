"""Streaming STT via faster-whisper (CPU, int8) for speed and recall.

Prime directive: partials must beat the user to the end of their sentence.
Model: base.en int8 (upgraded from tiny.en 2026-12-17 — tiny hallucinated
plausible words on short/noisy clips: "are you working now" -> "Intercepted").
base.en keeps ~0.5-1s warm RTF on 4 vCPU while cutting false words sharply.
"""
from __future__ import annotations

import asyncio
import io
import wave

_MODEL = None

# Whisper hallucinates on near-silent/brief audio (well-documented): it emits
# stock phrases instead of nothing. Known stock outputs, plus a length gate.
_HALLUCINATION_STOCK = {
    "thank you.", "thanks for watching!", "thank you for watching!",
    "you", "thank you.", "bye.", "okay.", "oh, thank you.",
    "i'm sorry.", "i'm sorry, but i cannot answer that question.",
    "intercepted.", "hello.", "hello there.", "subtitles by",
    "please subscribe!", "see you next time!",
}


def _get_model():
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel("base.en", device="cpu", compute_type="int8")
    return _MODEL


def _pcm16k_from_any(data: bytes) -> tuple[bytes, int]:
    """Best-effort: accept raw s16le @16k mono, or a WAV container."""
    if data[:4] == b"RIFF":
        with wave.open(io.BytesIO(data), "rb") as w:
            return w.readframes(w.getnframes()), w.getframerate()
    return data, 16000


def _clean(text: str, dur_s: float) -> str:
    """Hallucination gates: stock-phrase filter + too-short-audio gate."""
    t = text.strip().lower().rstrip(".!?, ")
    if dur_s < 0.35 and not t:
        return ""
    if not t:
        return ""
    # very short clips (<0.8s) can't carry a real sentence: only accept if the
    # text is longer than a hallucinated stock phrase would be
    if dur_s < 0.8 and len(t.split()) <= 2:
        return ""
    if t in _HALLUCINATION_STOCK or (t + ".") in _HALLUCINATION_STOCK:
        return ""
    return text.strip()


def _transcribe_sync(pcm: bytes, sr: int) -> str:
    model = _get_model()
    import numpy as np
    audio = np.frombuffer(pcm, dtype=np.int16).astype("float32") / 32768.0
    if sr != 16000:
        step = max(1, round(sr / 16000))
        audio = audio[::step]
    dur_s = len(audio) / 16000.0
    if dur_s < 0.15:
        return ""
    segments, _info = model.transcribe(
        audio, language="en", beam_size=1, vad_filter=True,
        condition_on_previous_text=False,  # stops cross-chunk hallucination
        no_speech_threshold=0.6, log_prob_threshold=-1.0,
    )
    text = " ".join(s.text for s in segments).strip()
    return _clean(text, dur_s)


class Transcriber:
    async def transcribe(self, pcm16k: bytes) -> str:
        if len(pcm16k) < 4800:  # <0.15s @16k s16le
            return ""
        return await asyncio.to_thread(_transcribe_sync, pcm16k, 16000)
