from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from ..config import Settings, get_settings
from ..deps import get_provider
from ..providers import AIProvider, ChatMessage, ProviderError, resolve_provider
from ..security import check_chat_limit, check_upload_limit, require_device
from .chat import (
    _MAX_ATTEMPTS,
    _cool_down,
    _display_model,
    _fallback_candidates,
    _friendly_error,
    _retryable,
)

log = logging.getLogger("jarvis.openai_compat")
router = APIRouter(
    tags=["openai-compatible"],
    dependencies=[Depends(require_device), Depends(check_chat_limit)],
)

# The call agent talks to this backend with the OpenAI SDK. Keeping the wire
# format standard means the same model selection, fallback chain, and Edge TTS
# serve chat, voice, vision, and calls without duplicating keys on the worker.


class OAIMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str
    content: Any = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class OAIChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = ""
    messages: list[OAIMessage]
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    temperature: float | None = None


def _requested_model(request: OAIChatRequest, settings: Settings) -> str:
    value = (request.model or "").strip()
    # The call agent sends "auto" when the user has not pinned a model.
    if not value or value.lower() == "auto":
        return settings.provider_model or settings.openrouter_model
    return value


def _messages(request: OAIChatRequest) -> list[ChatMessage]:
    prepared: list[ChatMessage] = []
    for item in request.messages:
        role = "system" if item.role == "developer" else item.role
        prepared.append(
            ChatMessage(
                role=role,
                content=item.content,
                tool_calls=item.tool_calls,
                tool_call_id=item.tool_call_id,
                name=item.name,
            )
        )
    return prepared


def _chunk(model: str, *, delta: dict[str, Any] | None = None, finish: str | None = None, chunk_id: str) -> str:
    payload = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _error_event(message: str, status: int) -> str:
    payload = {
        "error": {
            "message": message,
            "type": "provider_error",
            "code": status,
        }
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/v1/chat/completions")
async def chat_completions(
    request: OAIChatRequest,
    provider: AIProvider = Depends(get_provider),
    settings: Settings = Depends(get_settings),
):
    """OpenAI-compatible chat endpoint used by the free LiveKit call agent.

    Streaming is the normal path. If a selected model fails before producing any
    text, the request moves to the next candidate just like the phone client.
    """
    selected = _requested_model(request, settings)
    provider = resolve_provider(provider, settings, selected)
    if provider.name == "unconfigured":
        raise HTTPException(status_code=503, detail="AI provider is not configured on the server")
    messages = _messages(request)
    max_tokens = request.max_tokens or request.max_completion_tokens or 900
    max_tokens = max(64, min(int(max_tokens), 8192))

    if provider.name == "mock":
        candidates = [provider.model]
    else:
        selected, candidates = await _fallback_candidates(
            settings,
            selected,
            needs_tools=bool(request.tools),
        )

    if not request.stream:
        last_error: ProviderError | None = None
        for model_id in candidates:
            current = provider if provider.name == "mock" else resolve_provider(provider, settings, model_id)
            try:
                text = await current.complete(
                    messages,
                    thinking=False,
                    model=None if provider.name == "mock" else current.model,
                    max_tokens=max_tokens,
                )
                return {
                    "id": f"chatcmpl-{uuid.uuid4().hex}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model_id,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                }
            except ProviderError as exc:
                last_error = exc
                _cool_down(model_id)
                if not _retryable(exc):
                    break
        raise HTTPException(
            status_code=last_error.status_code if last_error else 503,
            detail=_friendly_error(last_error),
        )

    async def generate():
        chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        last_error: ProviderError | None = None
        tried: list[str] = []
        for index, model_id in enumerate(candidates[: max(1, _MAX_ATTEMPTS)]):
            current = provider if provider.name == "mock" else resolve_provider(provider, settings, model_id)
            tried.append(model_id)
            started = False
            tool_calls: list[dict[str, Any]] = []

            def start() -> str:
                nonlocal started
                if started:
                    return ""
                started = True
                return _chunk(
                    model_id,
                    delta={"role": "assistant", "content": ""},
                    chunk_id=chunk_id,
                )

            try:
                async for event in current.stream_chat(
                    messages,
                    thinking=False,
                    model=None if provider.name == "mock" else current.model,
                    tools=request.tools or None,
                    max_tokens=max_tokens,
                ):
                    kind = event.get("type")
                    if kind == "token":
                        text = event.get("text") or ""
                        if not text:
                            continue
                        yield start()
                        yield _chunk(
                            model_id,
                            delta={"content": text},
                            chunk_id=chunk_id,
                        )
                    elif kind == "tool_call":
                        call = event.get("tool_call") or {}
                        call = dict(call)
                        if not call.get("id"):
                            call["id"] = f"call_{uuid.uuid4().hex[:24]}"
                        call.setdefault("type", "function")
                        call.setdefault("function", {"name": "", "arguments": "{}"})
                        yield start()
                        tool_calls.append(call)
                        yield _chunk(
                            model_id,
                            delta={"tool_calls": [{**call, "index": len(tool_calls) - 1}]},
                            chunk_id=chunk_id,
                        )
                yield start()
                yield _chunk(
                    model_id,
                    finish="tool_calls" if tool_calls else "stop",
                    chunk_id=chunk_id,
                )
                yield "data: [DONE]\n\n"
                return
            except ProviderError as exc:
                last_error = exc
                _cool_down(model_id)
                if started:
                    # Audio may already be playing. End the turn cleanly rather
                    # than tearing down the call with a second partial answer.
                    log.warning("Stream failed after output (model=%s): %s", model_id, exc)
                    yield _chunk(model_id, finish="stop", chunk_id=chunk_id)
                    yield "data: [DONE]\n\n"
                    return
                if not _retryable(exc):
                    break
                log.info(
                    "Model %s failed before output (%s); trying %s",
                    model_id,
                    exc.status_code,
                    candidates[index + 1] if index + 1 < len(candidates) else "nothing",
                )
                continue
            except Exception:
                log.exception("Unexpected call-agent streaming failure (model=%s)", model_id)
                if started:
                    yield _chunk(model_id, finish="stop", chunk_id=chunk_id)
                    yield "data: [DONE]\n\n"
                    return
                break

        yield _error_event(_friendly_error(last_error), last_error.status_code if last_error else 503)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.post(
    "/v1/audio/transcriptions",
    response_model=None,
    dependencies=[Depends(check_upload_limit)],
)
async def transcriptions(
    file: UploadFile = File(...),
    model: str = Form(""),
    language: str = Form(""),
    response_format: str = Form("json"),
    prompt: str = Form(""),
    temperature: str = Form(""),
):
    """Proxy Groq Whisper so the call worker never needs its own Groq key.

    Groq's free tier is fast and supports Telugu/English code-switching. When the
    key is missing this returns an honest 503 instead of pretending to transcribe.
    """
    settings = get_settings()
    if not settings.groq_api_key:
        raise HTTPException(
            status_code=503,
            detail="GROQ_API_KEY is not configured on the backend, so call audio cannot be transcribed.",
        )
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The audio file was empty")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Audio is larger than Groq's 25 MB limit")

    groq_model = (model or settings.groq_stt_model).strip()
    if groq_model.lower().startswith("groq/"):
        groq_model = groq_model.split("/", 1)[1]
    fields: dict[str, str] = {
        "model": groq_model,
        "response_format": response_format or "json",
    }
    if language:
        # Whisper wants an ISO-639-1 code; the phone may send en-IN or te-IN.
        fields["language"] = language.replace("_", "-").split("-")[0].lower()
    if prompt:
        fields["prompt"] = prompt[:1000]
    if temperature:
        fields["temperature"] = temperature

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)) as client:
            response = await client.post(
                f"{settings.groq_base_url.rstrip('/')}/audio/transcriptions",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                data=fields,
                files={"file": (file.filename or "audio.wav", data, file.content_type or "audio/wav")},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Groq transcription network error: {type(exc).__name__}") from exc

    if response.status_code >= 400:
        body = response.text[:400]
        log.warning("Groq transcription failed (%s): %s", response.status_code, body)
        raise HTTPException(status_code=502, detail=f"Groq transcription failed: {body}")

    if (response_format or "json") == "text":
        return PlainTextResponse(response.text)
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Groq returned an unreadable transcription") from exc
    return JSONResponse(payload)
