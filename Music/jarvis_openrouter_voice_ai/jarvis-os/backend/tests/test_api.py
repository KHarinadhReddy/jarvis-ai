from __future__ import annotations

import asyncio
import io
import os

import pytest

os.environ.setdefault("DEVICE_TOKEN", "jarvis-dev-token")
os.environ.setdefault("ALLOW_MOCK", "1")
os.environ.setdefault("DEEPSEEK_API_KEY", "")
os.environ.setdefault("OPENROUTER_API_KEY", "")
# Tests must stay hermetic even when real cloud credentials exist in .env.
os.environ["LIVEKIT_URL"] = ""
os.environ["LIVEKIT_API_KEY"] = ""
os.environ["LIVEKIT_API_SECRET"] = ""
# Keep the transcription proxy hermetic even when a real key is in .env.
os.environ["GROQ_API_KEY"] = ""

from fastapi.testclient import TestClient

from app.config import Settings
from app.deps import get_provider
from app.main import app
from app.providers import MockProvider, ProviderError
from app.routes.chat import (
    ChatRequest,
    MessageIn,
    _fallback_candidates,
    _prepare,
    _stream_with_first_token_deadline,
)

app.dependency_overrides[get_provider] = lambda: MockProvider()
client = TestClient(app)
AUTH = {"Authorization": "Bearer jarvis-dev-token"}


def test_healthz_is_public_and_health_requires_token():
    live = client.get("/healthz")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}

    assert client.get("/v1/health").status_code == 401
    response = client.get("/v1/health", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "online"
    assert body["tts"] == "edge-neural"


def test_models_requires_token_and_returns_more_than_three_models():
    assert client.get("/v1/models").status_code == 401
    response = client.get("/v1/models", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    models = body.get("models") or []
    assert isinstance(models, list)
    assert len(models) > 3
    assert body["default"]


def test_previous_device_token_is_accepted_during_rotation():
    from app.security import token_is_valid

    settings = Settings(device_token="new-token", device_token_previous="old-token")
    assert token_is_valid("new-token", settings)
    assert token_is_valid("old-token", settings)
    assert not token_is_valid("jarvis-dev-token", settings)
    assert not token_is_valid("", settings)
    assert not token_is_valid("old-token", Settings(device_token="new-token"))


def test_chat_requires_token():
    response = client.post("/v1/chat/stream", json={"messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 401


def test_chat_streams_tokens():
    response = client.post(
        "/v1/chat/stream",
        headers=AUTH,
        json={"messages": [{"role": "user", "content": "status"}]},
    )
    assert response.status_code == 200
    assert "data:" in response.text
    assert '"type": "token"' in response.text
    assert '"type": "done"' in response.text


def test_vision_returns_structured_result():
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    response = client.post(
        "/v1/vision/analyze",
        headers=AUTH,
        files={"image": ("test.png", io.BytesIO(png), "image/png")},
        data={"mode": "identify", "question": "What is this?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "identify"
    assert body["result"]["description"]
    assert "confidence" in body["note"].lower()


def test_speech_plan_has_human_pacing():
    response = client.post(
        "/v1/tts/plan",
        headers=AUTH,
        json={"text": "Good morning. **Your battery is at 87 percent.** Shall I plan your day?", "language": "en-IN"},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["segments"]) >= 2
    assert "**" not in body["normalized"]
    assert "percent" in body["normalized"]
    pauses = {s["pause_after_ms"] for s in body["segments"]}
    assert len(pauses) >= 1


def test_speech_plan_detects_telugu():
    response = client.post(
        "/v1/tts/plan",
        headers=AUTH,
        json={"text": "నమస్కారం. ఈరోజు మీ షెడ్యూల్ చూపిస్తాను.", "gender": "male"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "te-IN"
    assert body["segments"][0]["voice"] == "te-IN-MohanNeural"


def test_tts_headers(monkeypatch):
    async def fake_synth(text, *, voice, rate="+0%", pitch="+0Hz", timeout_seconds=25.0):
        return b"ID3fakeaudio"

    async def no_local(text, language, gender, *, rate=None, pitch=None):
        return None

    monkeypatch.setattr("app.routes.speech.synthesize_local", no_local)
    monkeypatch.setattr("app.routes.speech.synthesize_edge", fake_synth)
    response = client.post(
        "/v1/tts",
        headers=AUTH,
        json={"text": "Systems online.", "language": "en-IN"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert response.headers["x-voice"] == "en-IN-PrabhatNeural"
    assert response.content == b"ID3fakeaudio"


def test_tts_uses_the_local_voice_when_available(monkeypatch):
    async def fake_local(text, language, gender, *, rate=None, pitch=None):
        return b"ID3local", "en_GB-alan-medium"

    monkeypatch.setattr("app.routes.speech.synthesize_local", fake_local)
    response = client.post(
        "/v1/tts",
        headers=AUTH,
        json={"text": "Systems online.", "language": "en-IN"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert response.headers["x-voice"] == "en_GB-alan-medium"
    assert response.headers["x-engine"] == "piper"
    assert response.content == b"ID3local"


def test_tts_segments_returns_audio_and_pacing(monkeypatch):
    async def fake_synth(text, *, voice, rate="+0%", pitch="+0Hz", timeout_seconds=25.0):
        return b"ID3clip"

    monkeypatch.setattr("app.routes.speech.synthesize_edge", fake_synth)
    response = client.post(
        "/v1/tts/segments",
        headers=AUTH,
        json={"text": "Good morning. Your battery is at 87 percent. Shall I plan your day?", "language": "en-IN"},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["clips"]) == 3
    assert body["clips"][0]["audio_b64"] == "SUQzY2xpcA=="
    assert all(clip["pause_after_ms"] > 0 for clip in body["clips"])


def test_openai_compatible_chat_streams_standard_chunks():
    response = client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={
            "model": "mock-jarvis",
            "stream": True,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 200
    body = response.text
    assert '"object": "chat.completion.chunk"' in body
    assert '"delta": {"role": "assistant"' in body
    assert "data: [DONE]" in body


def test_openai_compatible_chat_supports_non_streaming():
    response = client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={
            "model": "mock-jarvis",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"]


def test_transcription_reports_missing_groq_key_honestly():
    response = client.post(
        "/v1/audio/transcriptions",
        headers=AUTH,
        files={"file": ("clip.wav", b"RIFF0000WAVE", "audio/wav")},
        data={"model": "whisper-large-v3-turbo"},
    )
    assert response.status_code == 503
    assert "GROQ_API_KEY" in response.json()["detail"]


def test_openai_speech_accepts_gender_marker(monkeypatch):
    async def fake_synth(text, *, voice, rate="+0%", pitch="+0Hz", timeout_seconds=25.0):
        return b"ID3voice"

    monkeypatch.setattr("app.routes.speech.synthesize_edge", fake_synth)
    response = client.post(
        "/v1/audio/speech",
        headers=AUTH,
        json={"model": "edge-tts", "input": "Good morning.", "voice": "female"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.headers["x-voice"].endswith("NeerjaNeural")


def test_chat_accepts_tools_and_context():
    response = client.post(
        "/v1/chat/stream",
        headers=AUTH,
        json={
            "messages": [{"role": "user", "content": "turn on the flashlight"}],
            "tools": [{"type": "function", "function": {"name": "system_flashlight", "parameters": {}}}],
            "context": "Open task: buy milk",
        },
    )
    assert response.status_code == 200
    assert '"type": "done"' in response.text


def test_chat_rejects_oversized_tool_list():
    response = client.post(
        "/v1/chat/stream",
        headers=AUTH,
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [{"type": "function", "function": {"name": f"t{i}"}} for i in range(41)],
        },
    )
    assert response.status_code == 422


def test_agent_plan_returns_json():
    response = client.post(
        "/v1/agent/plan",
        headers=AUTH,
        json={"text": "Plan my day", "tools": [{"name": "calendar.read"}]},
    )
    assert response.status_code == 200
    assert "plan" in response.json()


def test_call_capabilities_require_token_and_are_honest():
    assert client.get("/v1/calls/capabilities").status_code == 401
    response = client.get("/v1/calls/capabilities", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["app_calls"] is False
    assert body["inbound_screening"] is False
    assert "No outbound calls to arbitrary phone numbers." in body["limitations"]


def test_call_routes_require_device_token():
    assert client.get("/v1/calls/rules").status_code == 401
    assert client.get("/v1/calls/contacts").status_code == 401
    assert client.post("/v1/calls/start", json={}).status_code == 401


def test_call_rules_and_contacts_roundtrip():
    rules = client.put(
        "/v1/calls/rules",
        headers=AUTH,
        json={"screening_enabled": True, "greeting": "Hello, who is calling?"},
    )
    assert rules.status_code == 200
    assert rules.json()["screening_enabled"] is True
    assert rules.json()["greeting"] == "Hello, who is calling?"

    contact = client.post(
        "/v1/calls/contacts",
        headers=AUTH,
        json={"name": "Asha", "phone": "+91 90000 00000", "approved": True},
    )
    assert contact.status_code == 200
    contact_id = contact.json()["contact"]["id"]

    listed = client.get("/v1/calls/contacts", headers=AUTH)
    assert listed.status_code == 200
    assert any(row["id"] == contact_id for row in listed.json()["contacts"])

    deleted = client.delete(f"/v1/calls/contacts/{contact_id}", headers=AUTH)
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True


def _create_unconfigured_call() -> str:
    response = client.post(
        "/v1/calls/start",
        headers=AUTH,
        json={"mode": "app", "label": "Test phone", "subject": "smoke test"},
    )
    assert response.status_code == 503
    return response.json()["call_id"]


def test_call_events_are_stored_and_readable():
    call_id = _create_unconfigured_call()
    event = client.post(
        "/v1/calls/events",
        headers=AUTH,
        json={
            "call_id": call_id,
            "type": "user_speech",
            "role": "caller",
            "text": "I am calling about the schedule.",
        },
    )
    assert event.status_code == 200
    assert event.json()["event"]["text"] == "I am calling about the schedule."

    events = client.get(f"/v1/calls/{call_id}/events", headers=AUTH)
    assert events.status_code == 200
    assert any(row["text"] == "I am calling about the schedule." for row in events.json()["events"])

    detail = client.get(f"/v1/calls/{call_id}", headers=AUTH)
    assert detail.status_code == 200
    assert detail.json()["status"] == "unconfigured"


def test_call_websocket_accepts_bearer_header_and_rejects_query_token():
    from starlette.websockets import WebSocketDisconnect

    call_id = _create_unconfigured_call()
    with client.websocket_connect(
        "/ws/calls",
        headers={"Authorization": "Bearer jarvis-dev-token"},
    ) as socket:
        sent = client.post(
            "/v1/calls/events",
            headers=AUTH,
            json={"call_id": call_id, "type": "call_status", "data": {"status": "active"}},
        )
        assert sent.status_code == 200
        event = socket.receive_json()
        assert event["call_id"] == call_id
        assert event["type"] == "call_status"

    # A query-string token must never authorize the browser socket. The socket
    # waits for a ticket message and rejects anything else with policy close.
    with client.websocket_connect("/ws/calls?token=jarvis-dev-token") as socket:
        socket.send_json({"ticket": "not-a-valid-ticket"})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1008


def test_call_websocket_rejects_bad_token():
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/calls",
            headers={"Authorization": "Bearer wrong"},
        ):
            pass


def test_webhook_rejects_invalid_signature(monkeypatch):
    import app.routes.calls as calls_route
    from app.config import Settings

    configured = Settings(
        device_token="jarvis-dev-token",
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="APIkey",
        livekit_api_secret="secret-with-at-least-32-characters",
    )
    monkeypatch.setattr(calls_route, "get_settings", lambda: configured)
    response = client.post(
        "/v1/calls/webhook",
        content=b'{"event":"room_started"}',
        headers={"Authorization": "Bearer invalid", "Content-Type": "application/json"},
    )
    assert response.status_code == 401


def _voice_settings(**overrides) -> Settings:
    values = dict(
        deepseek_api_key="",
        openrouter_api_key="",
        groq_api_key="test-groq-key",
        openrouter_model="nvidia/nemotron-3.5-super-vl:free",
        groq_model="qwen/qwen3.8-27b",
        groq_tool_model="openai/gpt-oss-120b",
        groq_fallback_models=["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
        voice_first_token_timeout_seconds=0.05,
        voice_history_messages=2,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.mark.asyncio
async def test_voice_fallback_uses_tool_model_for_tool_turns(monkeypatch):
    async def fake_catalog(settings):
        return {"details": []}

    monkeypatch.setattr("app.routes.chat.get_catalog", fake_catalog)
    selected, candidates = await _fallback_candidates(
        _voice_settings(),
        "groq/qwen/qwen3.8-27b",
        needs_tools=True,
    )
    assert selected == "groq/openai/gpt-oss-120b"
    assert candidates[0] == "groq/openai/gpt-oss-120b"
    assert "groq/qwen/qwen3.8-27b" not in candidates


@pytest.mark.asyncio
async def test_voice_fallback_keeps_qwen_for_plain_questions(monkeypatch):
    async def fake_catalog(settings):
        return {"details": []}

    monkeypatch.setattr("app.routes.chat.get_catalog", fake_catalog)
    selected, candidates = await _fallback_candidates(
        _voice_settings(),
        "nvidia/nemotron-3.5-super-vl:free",
    )
    assert candidates[0] == selected
    assert candidates[1] == "groq/qwen/qwen3.8-27b"


def test_voice_history_is_trimmed():
    request = ChatRequest(
        voice=True,
        messages=[MessageIn(role="user", content=f"message {i}") for i in range(6)],
    )
    prepared = _prepare(request, _voice_settings())
    assert prepared[0].role == "system"
    assert [item.content for item in prepared[1:]] == ["message 4", "message 5"]


@pytest.mark.asyncio
async def test_voice_deadline_times_out_without_an_answer_token():
    async def slow_stream():
        await asyncio.sleep(5)
        yield {"type": "token", "text": "late"}

    with pytest.raises(ProviderError) as caught:
        async for _ in _stream_with_first_token_deadline(slow_stream(), 0.02):
            pass
    assert caught.value.status_code == 408


@pytest.mark.asyncio
async def test_voice_deadline_does_not_count_reasoning_as_an_answer():
    async def reasoning_then_slow():
        yield {"type": "reasoning", "text": "thinking"}
        await asyncio.sleep(5)
        yield {"type": "token", "text": "late"}

    seen = []
    with pytest.raises(ProviderError):
        async for event in _stream_with_first_token_deadline(reasoning_then_slow(), 0.05):
            seen.append(event["type"])
    assert seen == ["reasoning"]


@pytest.mark.asyncio
async def test_voice_deadline_does_not_wait_for_abandoned_stream():
    closed = asyncio.Event()

    class SlowStream:
        async def __anext__(self):
            await asyncio.sleep(0.15)
            raise StopAsyncIteration

        async def aclose(self):
            closed.set()

    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(ProviderError):
        async for _ in _stream_with_first_token_deadline(SlowStream(), 0.02):
            pass
    elapsed = loop.time() - started
    assert elapsed < 0.2
    # The abandoned read is drained in the background, not cancelled on the
    # event loop, and its stream is closed once it ends.
    await asyncio.wait_for(closed.wait(), timeout=2.0)


@pytest.mark.asyncio
async def test_voice_deadline_passes_a_fast_answer():
    async def fast_stream():
        yield {"type": "token", "text": "Hi"}
        yield {"type": "done"}

    events = [
        event
        async for event in _stream_with_first_token_deadline(fast_stream(), 1.0)
    ]
    assert [event["type"] for event in events] == ["token", "done"]
