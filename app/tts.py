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
        # libritts_r speaker 296 (user-picked from audition sweep): deep male US,
        # calm and even — closest to the Douglas Rain profile of the auditioned pool
        "voice": "en_US-libritts_r-medium",
        "speaker_id": "296",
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
        # libritts_r speaker 329 (user-picked): mid-high American male; shaped
        # toward the stage/Mid-Atlantic profile (see _character_pass)
        "voice": "en_US-libritts_r-medium",
        "speaker_id": "329",
        # measured, clipped stage rhythm (was 0.92 quick-witted)
        "length_scale": 1.05, "noise_scale": 0.75, "noise_w_scale": 0.7,
        "sentence_silence": 0.3,
    },
}
DEFAULT_PERSONA = "hal"

_VOICE_CACHE: dict[str, object] = {}
_MAX_LOADED_VOICES = 2  # box is RAM-tight: whisper + 3 piper models = swap


def _get_voice(persona: str):
    from piper_tts import PiperVoice
    # cache key = voice FILE (not persona): hal + kitt share the libritts_r
    # bank (different speaker_ids) — one 78MB model in RAM instead of two
    vname = PERSONAS[persona]["voice"]
    if vname not in _VOICE_CACHE:
        # evict least-recently-used voice if at capacity
        if len(_VOICE_CACHE) >= _MAX_LOADED_VOICES:
            oldest = next(iter(_VOICE_CACHE))
            _VOICE_CACHE.pop(oldest, None)
        path = _VOICES_DIR / (vname + ".onnx")
        if not path.exists():
            raise RuntimeError(f"piper voice missing: {path}. Run scripts/setup_voice.sh")
        _VOICE_CACHE[vname] = PiperVoice.load(str(path))
    return _VOICE_CACHE[vname]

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


def _character_pass(pcm: bytes, persona: str) -> bytes:
    """DSP character pass per persona (no cloning — archetype styling only).

    hal  : pitch down 3 semitones + close-mic EQ (dark, intimate, smooth)
    jarvis: crisper consonants (bright presence lift), light room tail
    kitt : formant-up sheen + faint '80s digital colouring (soft clip + wow)
    """
    import numpy as np
    n = len(pcm) // 2
    if n == 0:
        return pcm
    x = np.frombuffer(pcm[: n * 2], dtype=np.int16).astype(np.float32) / 32768.0
    sr = 16000

    if persona == "hal":
        # pitch down 3 semitones via resample (keeps duration: overlap Add-style
        # simple: resample then time-stretch back with linear interp)
        factor = 2 ** (-1 / 12)  # us296 is already deep (91Hz): -1st only
        idx = np.arange(0, len(x), factor)
        shifted = np.interp(idx, np.arange(len(x)), x).astype(np.float32)
        # time-compress back to original length (tempo change, pitch stays low)
        if len(shifted) > 1:
            t = np.linspace(0, len(shifted) - 1, len(x))
            x = np.interp(t, np.arange(len(shifted)), shifted).astype(np.float32)
        # close-mic: darken highs, tighten lows (simple one-pole LPF ~3.4kHz)
        alpha = np.exp(-2 * np.pi * 3400 / sr)
        y = np.zeros_like(x)
        acc = 0.0
        for i, v in enumerate(x):
            acc += alpha * (v - acc)
            y[i] = acc
        x = 0.92 * x + 0.08 * y  # subtle darkness blend, keep clarity
    elif persona == "kitt":
        # stage/Mid-Atlantic shaping (user-approved audition DSP):
        # crisp consonants + bright nasal presence + light '80s sheen
        y = np.copy(x)
        y[1:] = x[1:] - 0.38 * x[:-1]          # consonant crispness (pre-emph)
        x = 0.72 * x + 0.28 * y
        def _lpf(sig, fc):
            a = np.exp(-2 * np.pi * fc / sr)
            out = np.zeros_like(sig); acc = 0.0
            for i, v in enumerate(sig):
                acc += a * (v - acc); out[i] = acc
            return out
        band = _lpf(x, 3800) - _lpf(x, 2200)   # 2.2-3.8kHz presence band
        x = x + 0.55 * band                    # nasal brightness
        x = np.tanh(x * 1.12) / np.tanh(1.12)  # light soft-clip sheen
        x = 0.96 * x + 0.04 * np.tanh(2.0 * x) * 0.5
    elif persona == "jarvis":
        # crisp presence lift: pre-emphasis (high-shelf)
        y = np.copy(x)
        y[1:] = x[1:] - 0.22 * x[:-1]
        x = 0.85 * x + 0.15 * y

    # normalise peak to 0.89 to protect the wire format
    peak = np.max(np.abs(x)) or 1.0
    if peak > 0.89:
        x *= 0.89 / peak
    return np.clip(x * 32767, -32768, 32767).astype(np.int16).tobytes()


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
    if spec.get("speaker_id"):
        cfg = SynthesisConfig(
            length_scale=spec["length_scale"],
            noise_scale=spec["noise_scale"],
            noise_w_scale=spec["noise_w_scale"],
            sentence_silence=spec["sentence_silence"],
            speaker_id=spec["speaker_id"],
        )
    chunks = list(voice.synthesize(text.strip(), syn_config=cfg))
    if not chunks:
        return b""
    pcm = b"".join(c.audio_int16_bytes for c in chunks)
    sr = chunks[0].sample_rate
    pcm = _resample_16k(pcm, sr)
    return _character_pass(pcm, persona if persona in PERSONAS else DEFAULT_PERSONA)


_PHRASE_CACHE: dict[tuple[str, str], bytes] = {}   # short fixed phrases ("One moment.")


class Speaker:
    async def synthesize(self, text: str, persona: str = DEFAULT_PERSONA) -> bytes:
        if not text.strip():
            return b""
        # short, repeated phrases (acknowledgements) are rendered once per persona
        key = (persona, text.strip())
        if len(key[1]) <= 40 and key in _PHRASE_CACHE:
            return _PHRASE_CACHE[key]
        pcm = await asyncio.to_thread(_synth_sync, text, persona)
        if len(key[1]) <= 40 and len(_PHRASE_CACHE) < 64:
            _PHRASE_CACHE[key] = pcm
        return pcm
