from __future__ import annotations

import asyncio
import hashlib
import random
import re
import time
from dataclasses import asdict, dataclass
from typing import Iterable

import edge_tts

from .config import get_settings


class SpeechError(RuntimeError):
    pass


VOICE_OPTIONS: dict[str, dict[str, str]] = {
    "en-IN": {"female": "en-IN-NeerjaNeural", "male": "en-IN-PrabhatNeural"},
    "en-US": {"female": "en-US-EmmaNeural", "male": "en-US-BrianNeural"},
    "en-GB": {"female": "en-GB-SoniaNeural", "male": "en-GB-RyanNeural"},
    "te-IN": {"female": "te-IN-ShrutiNeural", "male": "te-IN-MohanNeural"},
    "hi-IN": {"female": "hi-IN-SwaraNeural", "male": "hi-IN-MadhurNeural"},
    "kn-IN": {"female": "kn-IN-SapnaNeural", "male": "kn-IN-GaganNeural"},
    "ta-IN": {"female": "ta-IN-PallaviNeural", "male": "ta-IN-ValluvarNeural"},
    "ml-IN": {"female": "ml-IN-SobhanaNeural", "male": "ml-IN-MidhunNeural"},
    "mr-IN": {"female": "mr-IN-AarohiNeural", "male": "mr-IN-ManoharNeural"},
    "bn-IN": {"female": "bn-IN-TanishaaNeural", "male": "bn-IN-BashkarNeural"},
    "gu-IN": {"female": "gu-IN-DhwaniNeural", "male": "gu-IN-NiranjanNeural"},
}

INDIC_LANGS = {"te", "hi", "kn", "ta", "ml", "mr", "bn", "gu"}


def _lang_base(language: str) -> str:
    return (language or "en-IN").strip().replace("_", "-").split("-")[0].lower()


def is_indic(language: str) -> bool:
    return _lang_base(language) in INDIC_LANGS


def detect_language(text: str, fallback: str = "en-IN") -> str:
    """Detect the dominant script. This is intentionally simple and deterministic."""
    telugu = sum(1 for ch in text if "\u0c00" <= ch <= "\u0c7f")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if telugu >= 4 and telugu >= max(2, latin // 3):
        return "te-IN"
    if latin > 0:
        return fallback if _lang_base(fallback) == "en" else "en-IN"
    return fallback


def voice_for(
    language: str,
    gender: str = "male",
    requested: str | None = None,
) -> str:
    settings = get_settings()
    if requested and requested in _all_voice_ids():
        return requested
    lang = (language or "en-IN").strip().replace("_", "-")
    table = VOICE_OPTIONS.get(lang)
    if not table:
        base = _lang_base(lang)
        table = next((v for k, v in VOICE_OPTIONS.items() if _lang_base(k) == base), None)
    if table:
        return table.get("female" if gender == "female" else "male", table["male"])
    return settings.tts_voice_en


def _all_voice_ids() -> set[str]:
    return {v for table in VOICE_OPTIONS.values() for v in table.values()} | {
        get_settings().tts_voice_en,
        get_settings().tts_voice_te,
    }


def normalize_for_speech(text: str, limit: int = 1200) -> str:
    """Remove page formatting and expand common symbols so TTS reads naturally."""
    value = text or ""
    value = re.sub(r"```.*?```", " ", value, flags=re.DOTALL)
    value = re.sub(r"`([^`]*)`", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    value = re.sub(r"https?://\S+", " link ", value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"^\s*[#>*\-•]+\s*", "", value, flags=re.MULTILINE)
    value = re.sub(r"[*_~|]+", "", value)
    value = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", "", value)
    value = re.sub(r"\be\.g\.\b", "for example", value, flags=re.IGNORECASE)
    value = re.sub(r"\bi\.e\.\b", "that is", value, flags=re.IGNORECASE)
    value = re.sub(r"\betc\.\b", "etcetera", value, flags=re.IGNORECASE)
    value = re.sub(r"₹\s?([\d,]+)", r"\1 rupees", value)
    value = re.sub(r"\$\s?([\d,.]+)", r"\1 dollars", value)
    value = re.sub(r"(\d)\s*°C", r"\1 degrees Celsius", value)
    value = re.sub(r"(\d)\s*°F", r"\1 degrees Fahrenheit", value)
    value = value.replace("%", " percent ").replace("&", " and ")
    value = re.sub(r"\s+", " ", value).strip()
    if not value:
        return ""
    if len(value) > limit:
        cut = value[:limit]
        boundary = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        value = (cut[:boundary + 1] if boundary > limit * 0.6 else cut).strip()
    if value and value[-1] not in ".!?।":
        value += "."
    return value


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?।])\s+|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


@dataclass
class SpeechSegment:
    text: str
    voice: str
    rate: str
    pitch: str
    pause_after_ms: int
    breath_after: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _jitter_percent(value: int, amount: int, rng: random.Random) -> str:
    number = value + rng.randint(-amount, amount)
    return f"{number:+d}%"


def _jitter_hz(value: int, amount: int, rng: random.Random) -> str:
    number = value + rng.randint(-amount, amount)
    return f"{number:+d}Hz"


def plan_speech(
    text: str,
    *,
    language: str = "en-IN",
    voice: str | None = None,
    gender: str = "male",
    rate: str | None = None,
    pitch: str | None = None,
) -> list[SpeechSegment]:
    normalized = normalize_for_speech(text)
    if not normalized:
        return []
    sentences = split_sentences(normalized)
    if not sentences:
        return []
    seed = int(hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    base_rate = 0
    if rate:
        match = re.match(r"([+-]?\d+)", rate)
        if match:
            base_rate = int(match.group(1))
    elif is_indic(language):
        base_rate = -6
    else:
        base_rate = -3
    base_pitch = 0
    if pitch:
        match = re.match(r"([+-]?\d+)", pitch)
        if match:
            base_pitch = int(match.group(1))

    segments: list[SpeechSegment] = []
    for index, sentence in enumerate(sentences):
        segment_lang = detect_language(sentence, fallback=language)
        segment_voice = voice or voice_for(segment_lang, gender)
        if voice:
            segment_voice = voice
        if sentence.endswith(("?", "!")):
            pause = rng.randint(300, 520)
        elif sentence.endswith((",", ";", ":")):
            pause = rng.randint(110, 210)
        else:
            pause = rng.randint(260, 470)
        if len(sentence) > 140:
            pause += rng.randint(40, 110)
        breath = index < len(sentences) - 1 and rng.random() < 0.32
        segments.append(
            SpeechSegment(
                text=sentence,
                voice=segment_voice,
                rate=_jitter_percent(base_rate, 2, rng),
                pitch=_jitter_hz(base_pitch, 2, rng),
                pause_after_ms=pause,
                breath_after=breath,
            )
        )
    return segments


# A voice that just failed is skipped for a while. Without this, every sentence
# in a reply would pay the same timeout before falling back.
_bad_voices: dict[str, float] = {}

# Cross-locale fallbacks keep the same gender and are reliably fast. The Indian
# male voice is the one that intermittently returns no audio at all.
_PREFERRED_FALLBACKS = {
    "en-IN-PrabhatNeural": "en-US-BrianNeural",
    "en-IN-NeerjaNeural": "en-US-EmmaNeural",
}


def _voice_timeout(voice: str) -> float:
    base = max(0.5, float(get_settings().tts_first_chunk_timeout_seconds))
    # Indic voices are a little slower to open their stream; do not misclassify
    # a working Telugu/Hindi voice as broken.
    if voice.startswith(("te-", "hi-", "kn-", "ta-", "ml-", "mr-", "bn-", "gu-", "pa-")):
        return max(base, 2.4)
    return base


def _voice_healthy(voice: str) -> bool:
    return _bad_voices.get(voice, 0.0) <= time.monotonic()


def _mark_voice_bad(voice: str) -> None:
    _bad_voices[voice] = time.monotonic() + max(30, int(get_settings().tts_voice_cooldown_seconds))


async def _synthesize_with_voice(
    text: str,
    *,
    voice: str,
    rate: str,
    pitch: str,
    timeout_seconds: float,
) -> bytes:
    """Read audio with a short first-chunk deadline, then a generous total one.

    Edge TTS can hold the WebSocket open for seconds and then return no audio.
    Waiting for the whole clip hides that failure; watching the first chunk lets
    JARVIS switch voices in ~1.5s instead of 4-5s.
    """
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    stream = communicate.stream()
    audio = bytearray()
    first_deadline = _voice_timeout(voice)
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(stream.__anext__(), timeout=first_deadline)
            except StopAsyncIteration:
                break
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio.extend(chunk["data"])
                break
        if not audio:
            raise SpeechError("No audio was received from Edge TTS")

        async def _rest() -> None:
            async for chunk in stream:
                if chunk.get("type") == "audio" and chunk.get("data"):
                    audio.extend(chunk["data"])

        await asyncio.wait_for(_rest(), timeout=max(first_deadline, timeout_seconds))
        return bytes(audio)
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            try:
                await close()
            except Exception:
                pass


async def synthesize_edge(
    text: str,
    *,
    voice: str,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    timeout_seconds: float = 25.0,
) -> bytes:
    """Generate MP3 bytes with Edge neural TTS. No SSML tags are sent."""
    if not text.strip():
        return b""

    chain = [voice]
    fallback = _fallback_voice(voice)
    if fallback and fallback not in chain:
        chain.append(fallback)
    # Last resort: a fast English voice with the same gender.
    for candidate in ("en-US-BrianNeural", "en-US-EmmaNeural"):
        if candidate not in chain:
            chain.append(candidate)

    last_error: Exception | None = None
    for candidate in chain:
        if not _voice_healthy(candidate):
            continue
        try:
            data = await _synthesize_with_voice(
                text,
                voice=candidate,
                rate=rate,
                pitch=pitch,
                timeout_seconds=timeout_seconds,
            )
            if data:
                return data
        except Exception as exc:
            last_error = exc
            _mark_voice_bad(candidate)
            continue
    raise SpeechError(
        "Speech synthesis failed; check the backend network and Edge TTS availability"
    ) from last_error


def _fallback_voice(voice: str) -> str:
    preferred = _PREFERRED_FALLBACKS.get(voice)
    if preferred:
        return preferred
    for table in VOICE_OPTIONS.values():
        if voice in table.values():
            return table["female"] if voice == table["male"] else table["male"]
    return get_settings().tts_voice_en


def voice_list() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for locale, table in VOICE_OPTIONS.items():
        for gender, voice in table.items():
            rows.append({"locale": locale, "gender": gender, "voice": voice})
    return rows
