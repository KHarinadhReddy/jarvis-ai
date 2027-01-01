from __future__ import annotations

import logging
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import get_settings

log = logging.getLogger("jarvis.tts.local")

# Local Piper voices are only used for languages we have a good model for.
# Everything else keeps the Edge neural voices. English uses a British male
# voice by default because that is the closest match to JARVIS.
_PIPER_VOICES: dict[tuple[str, str], str] = {
    ("en", "male"): "en_GB-alan-medium",
    ("en", "female"): "en_GB-alba-medium",
    ("te", "male"): "te_IN-venkatesh-medium",
    ("te", "female"): "te_IN-maya-medium",
}

_load_lock = threading.Lock()
_synth_lock = threading.Lock()
_loaded: dict[str, Any] = {}
_warmed = False


def _base_language(language: str | None) -> str:
    return (language or "en").strip().replace("_", "-").split("-")[0].lower()


def _voice_name(language: str | None, gender: str | None) -> str | None:
    return _PIPER_VOICES.get((_base_language(language), "female" if gender == "female" else "male"))


def _voice_dir() -> Path:
    configured = get_settings().tts_voices_dir
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parent.parent / "voices"


def _model_path(name: str) -> Path:
    return _voice_dir() / f"{name}.onnx"


def piper_available(language: str | None, gender: str | None) -> bool:
    name = _voice_name(language, gender)
    return bool(name and _model_path(name).exists())


def _load(name: str) -> Any:
    with _load_lock:
        voice = _loaded.get(name)
        if voice is None:
            from piper import PiperVoice

            path = _model_path(name)
            voice = PiperVoice.load(str(path))
            _loaded[name] = voice
            log.info("Loaded local Piper voice %s", name)
        return voice


def _encode_mp3(pcm: bytes, sample_rate: int) -> bytes:
    import lameenc

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(64)
    encoder.set_in_sample_rate(sample_rate)
    encoder.set_channels(1)
    encoder.set_quality(2)
    return bytes(encoder.encode(pcm) + encoder.flush())


def _synthesize_sync(text: str, language: str, gender: str) -> bytes | None:
    name = _voice_name(language, gender)
    if not name or not _model_path(name).exists():
        return None
    voice = _load(name)
    # Piper's onnxruntime session is safe to call from threads, but the
    # phonemizer and wave writer are not. Serializing synthesis keeps a
    # prefetched second sentence from corrupting the first one.
    with _synth_lock:
        chunks = list(voice.synthesize(text))
        if not chunks:
            return None
        sample_rate = chunks[0].sample_rate
        pcm = b"".join(chunk.audio_int16_bytes for chunk in chunks)
    return _encode_mp3(pcm, sample_rate)


@lru_cache(maxsize=64)
def _synthesize_cached(text: str, language: str, gender: str) -> bytes | None:
    return _synthesize_sync(text, language, gender)


async def synthesize_local(
    text: str,
    language: str | None,
    gender: str | None,
    *,
    rate: str | None = None,
    pitch: str | None = None,
) -> tuple[bytes, str] | None:
    """Return MP3 bytes and the voice name, or None to use Edge TTS.

    Only the default rate/pitch use the local engine. A caller that asks for a
    specific Edge effect keeps the Edge voice rather than silently dropping it.
    """
    engine = (get_settings().tts_engine or "auto").strip().lower()
    if engine not in {"auto", "piper"}:
        return None
    if rate not in (None, "", "+0%") or pitch not in (None, "", "+0Hz"):
        return None
    name = _voice_name(language, gender)
    if not name or not _model_path(name).exists():
        return None
    import asyncio

    try:
        audio = await asyncio.to_thread(_synthesize_cached, text, _base_language(language), gender or "male")
    except Exception as exc:
        log.warning("Local Piper synthesis failed for %s: %s", name, exc)
        return None
    if not audio:
        return None
    return audio, name


def warm(languages: tuple[str, ...] = ("en", "te")) -> None:
    """Load local voices in the background so the first reply does not pay for it."""
    global _warmed
    if _warmed:
        return
    _warmed = True
    for language in languages:
        for gender in ("male", "female"):
            name = _voice_name(language, gender)
            if not name or not _model_path(name).exists():
                continue
            try:
                _load(name)
            except Exception as exc:
                log.warning("Could not warm Piper voice %s: %s", name, exc)
