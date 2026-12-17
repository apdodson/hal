"""Streaming TTS via piper (local, fast, CPU). Wire format: 16 kHz mono s16le.

Sentence-chunked upstream: main.py calls synthesize() per sentence so first
audio leaves ~100-300ms after the reply is decided.
piper-tts 1.9.x API: voice.synthesize(text, syn_config) -> Iterable[AudioChunk]

Personas (user brief 2026-12-16):
  hal    — HAL 9000: calm, low, monotone, slow, measured pauses, intimate
  jarvis — JARVIS: crisp RP British, brisk, polished, warm-formal
  kitt   — KITT: General American, precise, quick-witted, faintly prim
Each persona = voice model + synthesis params (length_scale = pace: higher is
slower; noise_scale = pitch/prosody variation: lower is flatter; noise_w =
phoneme-width variation; sentence_silence = pause between sentences).
Voices load lazily per persona (three models ≈ 250 MB RAM worst case).
"""
from __future__ import annotations

import asyncio
import struct
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent
_VOICES_DIR = _HERE / "data" / "voices"

PERSONAS: dict[str, dict] = {
    "hal": {
        # norman: deep male US voice (lessac is female — wrong for HAL 9000)
        "voice": "en_US-norman-medium",
        # slower, flat, intimate; measured pauses
        "length_scale": 1.18, "noise_scale": 0.45, "noise_w_scale": 0.4,
        "sentence_silence": 0.55,
    },
    "jarvis": {
        "voice": "en_GB-alan-medium",
        # brisk but unhurried, standard variation, short polite pauses
        "length_scale": 0.98, "noise_scale": 0.7, "noise_w_scale": 0.7,
        "sentence_silence": 0.28,
    },
    "kitt": {
        "voice": "en_US-ryan-high",
        # quick-witted, precise, brighter timbre from the high-quality model
        "length_scale": 0.92, "noise_scale": 0.8, "noise_w_scale": 0.75,
        "sentence_silence": 0.22,
    },
}
DEFAULT_PERSONA = "hal"

_VOICE_CACHE: dict[str, object] = {}


def _get_voice(persona: str):
    from piper_tts import PiperVoice
    if persona not in _VOICE_CACHE:
        path = _VOICES_DIR / (PERSONAS[persona]["voice"] + ".onnx")
        if not path.exists():
            raise RuntimeError(f"piper voice missing: {path}. Run scripts/setup_voice.sh")
        _VOICE_CACHE[persona] = PiperVoice.load(str(path))
    return _VOICE_CACHE[persona]


def _resample_16k(pcm_s16le: bytes, sr_in: int, sr_out: int = 16000) -> bytes:
    """High-quality resample (numpy linear interp) + edge fades.

    The old per-sample struct loop was slow AND produced boundary clicks;
    fades kill the last crackle source at sentence-chunk boundaries.
    """
    if sr_in == sr_out or not pcm_s16le:
        return pcm_s16le
    import numpy as np
    n = len(pcm_s16le) // 2
    if n == 0:
        return b""
    samples = np.frombuffer(pcm_s16le[: n * 2], dtype=np.int16).astype(np.float64)
    ratio = sr_in / sr_out
    out_n = int(n / ratio)
    if out_n <= 0:
        return b""
    pos = np.arange(out_n) * ratio
    i0 = np.floor(pos).astype(int)
    i1 = np.minimum(i0 + 1, n - 1)
    frac = pos - i0
    out = samples[i0] * (1 - frac) + samples[i1] * frac
    # 2ms fade in/out per buffer: kills clicks when buffers butt together
    fade = min(out_n, int(sr_out * 0.002))
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade)
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
    return np.clip(out, -32768, 32767).astype(np.int16).tobytes()


def _synth_sync(text: str, persona: str) -> bytes:
    spec = PERSONAS.get(persona, PERSONAS[DEFAULT_PERSONA])
    voice = _get_voice(persona if persona in PERSONAS else DEFAULT_PERSONA)
    from piper_tts import SynthesisConfig
    cfg = SynthesisConfig(
        length_scale=spec["length_scale"],
        noise_scale=spec["noise_scale"],
        noise_w_scale=spec["noise_w_scale"],
        sentence_silence=spec["sentence_silence"],
    )
    chunks = list(voice.synthesize(text.strip(), syn_config=cfg))
    if not chunks:
        return b""
    pcm = b"".join(c.audio_int16_bytes for c in chunks)
    sr = chunks[0].sample_rate
    return _resample_16k(pcm, sr)


class Speaker:
    async def synthesize(self, text: str, persona: str = DEFAULT_PERSONA) -> bytes:
        if not text.strip():
            return b""
        return await asyncio.to_thread(_synth_sync, text, persona)
