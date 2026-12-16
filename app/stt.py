"""Streaming STT via faster-whisper (CPU, tiny model for speed).

Prime directive: partials must beat the user to the end of their sentence.
Model choice: tiny-int8 → ~1-2s RTF on 4 vCPU; swap to base-int8 if accuracy
demands and latency budget allows.
"""
from __future__ import annotations

import asyncio
import io
import wave

_MODEL = None


def _get_model():
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel("tiny.en", device="cpu", compute_type="int8")
    return _MODEL


def _pcm16k_from_any(data: bytes) -> tuple[bytes, int]:
    """Best-effort: accept raw s16le @16k mono, or a WAV container."""
    if data[:4] == b"RIFF":
        with wave.open(io.BytesIO(data), "rb") as w:
            return w.readframes(w.getnframes()), w.getframerate()
    return data, 16000


def _transcribe_sync(pcm: bytes, sr: int) -> str:
    model = _get_model()
    import numpy as np
    audio = np.frombuffer(pcm, dtype=np.int16).astype("float32") / 32768.0
    if sr != 16000:
        # cheap decimation for 48k->16k (browser AudioWorklet resamples client-side
        # in v0; this is a fallback)
        step = max(1, sr // 16000)
        audio = audio[::step]
    if audio.size == 0:
        return ""
    segments, _ = model.transcribe(audio, language="en", beam_size=1,
                                   vad_filter=False, without_timestamps=True)
    return " ".join(s.text.strip() for s in segments).strip()


class Transcriber:
    async def transcribe(self, pcm_bytes: bytes) -> str:
        if not pcm_bytes:
            return ""
        pcm, sr = _pcm16k_from_any(pcm_bytes)
        if len(pcm) < 3200:  # <0.1s of audio: skip
            return ""
        return await asyncio.to_thread(_transcribe_sync, pcm, sr)
