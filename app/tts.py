"""Streaming TTS via piper (local, fast, CPU). Wire format: 16 kHz mono s16le.

Sentence-chunked upstream: main.py calls synthesize() per sentence so first
audio leaves ~100-300ms after the reply is decided.
piper-tts 1.9.x API: voice.synthesize(text) -> Iterable[AudioChunk]
(2026-12-16: 'import piper' deprecated in favour of 'piper_tts'.)
"""
from __future__ import annotations

import asyncio
import struct
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent
VOICE = _HERE / "data" / "voices" / "en_US-lessac-medium.onnx"

_VOICE = None


def _get_voice():
    global _VOICE
    if _VOICE is None:
        if not VOICE.exists():
            raise RuntimeError(f"piper voice missing: {VOICE}. Run scripts/setup_voice.sh")
        from piper_tts import PiperVoice
        _VOICE = PiperVoice.load(str(VOICE))
    return _VOICE


def _resample_16k(pcm_s16le: bytes, sr_in: int, sr_out: int = 16000) -> bytes:
    if sr_in == sr_out or not pcm_s16le:
        return pcm_s16le
    n = len(pcm_s16le) // 2
    if n == 0:
        return b""
    samples = struct.unpack(f"<{n}h", pcm_s16le)
    ratio = sr_in / sr_out
    out_n = int(n / ratio)
    out = bytearray()
    for i in range(out_n):
        pos = i * ratio
        i0 = int(pos)
        i1 = min(i0 + 1, n - 1)
        frac = pos - i0
        v = int(samples[i0] * (1 - frac) + samples[i1] * frac)
        out += struct.pack("<h", max(-32768, min(32767, v)))
    return bytes(out)


def _synth_sync(text: str) -> bytes:
    voice = _get_voice()
    chunks = list(voice.synthesize(text.strip()))
    if not chunks:
        return b""
    pcm = b"".join(c.audio_int16_bytes for c in chunks)
    sr = chunks[0].sample_rate
    return _resample_16k(pcm, sr)


class Speaker:
    async def synthesize(self, text: str) -> bytes:
        if not text.strip():
            return b""
        return await asyncio.to_thread(_synth_sync, text)
