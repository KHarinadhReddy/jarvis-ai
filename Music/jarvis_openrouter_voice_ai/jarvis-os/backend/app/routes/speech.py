from __future__ import annotations

import base64
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..local_tts import synthesize_local
from ..security import check_tts_limit, require_device
from ..speech import (
    SpeechError,
    detect_language,
    normalize_for_speech,
    plan_speech,
    synthesize_edge,
    voice_for,
    voice_list,
)

log = logging.getLogger("jarvis.speech")
router = APIRouter(tags=["speech"], dependencies=[Depends(require_device)])


class TtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    language: str | None = None
    voice: str | None = None
    gender: Literal["male", "female"] = "male"
    rate: str | None = None
    pitch: str | None = None


class OpenAISpeechRequest(BaseModel):
    """The exact shape the LiveKit OpenAI TTS plugin sends.

    Keeping this compatible lets the free call agent reuse the backend's Edge
    voices instead of the LiveKit inference gateway that is returning 401.
    """

    model: str = "edge-tts"
    input: str = Field(min_length=1, max_length=4000)
    voice: str | None = None
    response_format: str = "mp3"
    speed: float = 1.0
    language: str | None = None
    instructions: str | None = None


@router.get("/v1/tts/voices")
async def voices() -> dict:
    return {"voices": voice_list()}


@router.post("/v1/tts/plan")
async def plan(request: TtsRequest) -> dict:
    normalized = normalize_for_speech(request.text)
    if not normalized:
        raise HTTPException(status_code=400, detail="No readable text")
    language = request.language or detect_language(normalized)
    segments = plan_speech(
        normalized,
        language=language,
        voice=request.voice,
        gender=request.gender,
        rate=request.rate,
        pitch=request.pitch,
    )
    return {
        "language": language,
        "normalized": normalized,
        "segments": [s.to_dict() for s in segments],
        "note": "Pauses and breaths are scheduled by the client; confidence is never invented.",
    }


@router.post("/v1/tts/segments")
async def tts_segments(
    request: TtsRequest,
    _: None = Depends(check_tts_limit),
) -> dict:
    """Return one MP3 per sentence plus its pause/breath plan.

    The Android client schedules real silence and breath sounds between these
    clips, so the human-like pacing survives the trip over HTTP.
    """
    normalized = normalize_for_speech(request.text)
    if not normalized:
        raise HTTPException(status_code=400, detail="No readable text")
    language = request.language or detect_language(normalized)
    voice = voice_for(language, request.gender, request.voice)
    segments = plan_speech(
        normalized,
        language=language,
        voice=voice,
        gender=request.gender,
        rate=request.rate,
        pitch=request.pitch,
    )[:14]
    if not segments:
        raise HTTPException(status_code=400, detail="No speakable segments")
    clips: list[dict] = []
    try:
        for seg in segments:
            audio = await synthesize_edge(seg.text, voice=seg.voice, rate=seg.rate, pitch=seg.pitch)
            if not audio:
                raise SpeechError("Speech service returned an empty clip")
            clips.append(
                {
                    "text": seg.text,
                    "voice": seg.voice,
                    "audio_b64": base64.b64encode(audio).decode("ascii"),
                    "pause_after_ms": seg.pause_after_ms,
                    "breath_after": seg.breath_after,
                }
            )
    except SpeechError as exc:
        log.warning("Segmented TTS failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "language": language,
        "normalized": normalized,
        "clips": clips,
        "note": "Client plays clips in order and inserts the scheduled pause and optional breath.",
    }


@router.post("/v1/tts/segments/stream")
async def tts_segments_stream(
    request: TtsRequest,
    _: None = Depends(check_tts_limit),
) -> StreamingResponse:
    """Stream one MP3 per sentence as soon as it is synthesized.

    The phone can start speaking the first sentence while the backend is still
    generating the rest, instead of waiting for the whole JSON blob.
    """
    normalized = normalize_for_speech(request.text)
    if not normalized:
        raise HTTPException(status_code=400, detail="No readable text")
    language = request.language or detect_language(normalized)
    voice = voice_for(language, request.gender, request.voice)
    segments = plan_speech(
        normalized,
        language=language,
        voice=voice,
        gender=request.gender,
        rate=request.rate,
        pitch=request.pitch,
    )[:14]
    if not segments:
        raise HTTPException(status_code=400, detail="No speakable segments")

    async def generate():
        yield f"data: {json.dumps({'type': 'meta', 'language': language, 'voice': voice, 'count': len(segments)}, ensure_ascii=False)}\n\n"
        for index, seg in enumerate(segments):
            try:
                audio = await synthesize_edge(seg.text, voice=seg.voice, rate=seg.rate, pitch=seg.pitch)
            except SpeechError as exc:
                log.warning("Streaming TTS failed at segment %s: %s", index, exc)
                yield f"data: {json.dumps({'type': 'error', 'message': str(exc), 'index': index}, ensure_ascii=False)}\n\n"
                return
            clip = {
                "type": "clip",
                "index": index,
                "text": seg.text,
                "voice": seg.voice,
                "audio_b64": base64.b64encode(audio).decode("ascii"),
                "pause_after_ms": seg.pause_after_ms,
                "breath_after": seg.breath_after,
            }
            yield f"data: {json.dumps(clip, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.post("/v1/audio/speech")
async def openai_compatible_speech(
    request: OpenAISpeechRequest,
    _: None = Depends(check_tts_limit),
) -> Response:
    """OpenAI-compatible speech endpoint used by the free LiveKit call agent.

    The worker points the OpenAI TTS plugin at this route, so calls use the same
    Edge voices as chat and no LiveKit inference credits are required.
    """
    normalized = normalize_for_speech(request.input)
    if not normalized:
        raise HTTPException(status_code=400, detail="No readable text")
    language = request.language or detect_language(normalized)
    # The call agent sends "male"/"female" instead of a fixed Edge voice so a
    # Telugu sentence still gets a Telugu voice while English keeps the chosen
    # gender. A real Edge voice ID is still honoured when one is supplied.
    gender = request.voice if request.voice in {"male", "female"} else "male"
    known_voices = {row.get("voice") for row in voice_list()}
    requested = request.voice if request.voice in known_voices else None
    voice = voice_for(language, gender, requested)
    speed = max(-50, min(50, int(round((float(request.speed or 1.0) - 1.0) * 100))))
    rate = f"{speed:+d}%"
    segments = plan_speech(normalized, language=language, voice=voice, rate=rate)
    if not segments:
        raise HTTPException(status_code=400, detail="No speakable segments")
    try:
        audio = b"".join(
            [await synthesize_edge(seg.text, voice=seg.voice, rate=seg.rate, pitch=seg.pitch) for seg in segments]
        )
    except SpeechError as exc:
        log.warning("OpenAI-compatible TTS failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not audio:
        raise HTTPException(status_code=502, detail="Speech service returned no audio")
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store", "X-Voice": segments[0].voice, "X-Language": language},
    )


@router.post("/v1/tts")
async def tts(
    request: TtsRequest,
    _: None = Depends(check_tts_limit),
) -> Response:
    normalized = normalize_for_speech(request.text)
    if not normalized:
        raise HTTPException(status_code=400, detail="No readable text")
    language = request.language or detect_language(normalized)
    # The local Piper voice answers in a few hundred milliseconds. Edge is
    # still used for languages without a local voice, or when the caller asks
    # for a specific rate/pitch effect.
    local = await synthesize_local(
        normalized,
        language,
        request.gender,
        rate=request.rate,
        pitch=request.pitch,
    )
    if local is not None:
        audio, local_voice = local
        return Response(
            content=audio,
            media_type="audio/mpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Voice": local_voice,
                "X-Language": language,
                "X-Engine": "piper",
                "X-Segment-Count": "1",
                "X-Pause-After-Ms": "0",
                "X-Breath-After": "0",
            },
        )
    voice = voice_for(language, request.gender, request.voice)
    segments = plan_speech(
        normalized,
        language=language,
        voice=voice,
        gender=request.gender,
        rate=request.rate,
        pitch=request.pitch,
    )
    if not segments:
        raise HTTPException(status_code=400, detail="No speakable segments")
    try:
        audio = b"".join(
            [await synthesize_edge(seg.text, voice=seg.voice, rate=seg.rate, pitch=seg.pitch) for seg in segments]
        )
    except SpeechError as exc:
        log.warning("TTS failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not audio:
        raise HTTPException(status_code=502, detail="Speech service returned no audio")
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Voice": segments[0].voice,
            "X-Language": language,
            "X-Segment-Count": str(len(segments)),
            "X-Pause-After-Ms": str(segments[-1].pause_after_ms),
            "X-Breath-After": "1" if segments[-1].breath_after else "0",
        },
    )
