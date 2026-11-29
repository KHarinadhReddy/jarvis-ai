from __future__ import annotations

import io
import os

os.environ.setdefault("DEVICE_TOKEN", "jarvis-dev-token")
os.environ.setdefault("ALLOW_MOCK", "1")
os.environ.setdefault("DEEPSEEK_API_KEY", "")
os.environ.setdefault("OPENROUTER_API_KEY", "")
# Tests must stay hermetic even when real cloud credentials exist in .env.
os.environ["LIVEKIT_URL"] = ""
os.environ["LIVEKIT_API_KEY"] = ""
os.environ["LIVEKIT_API_SECRET"] = ""

from fastapi.testclient import TestClient

from app.deps import get_provider
from app.main import app
from app.providers import MockProvider

app.dependency_overrides[get_provider] = lambda: MockProvider()
client = TestClient(app)
AUTH = {"Authorization": "Bearer jarvis-dev-token"}


def test_health_is_public():
    response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "online"
    assert body["tts"] == "edge-neural"


def test_models_returns_more_than_three_models():
    response = client.get("/v1/models")
    assert response.status_code == 200
    body = response.json()
    models = body.get("models") or []
    assert isinstance(models, list)
    assert len(models) > 3
    assert body["default"]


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


def test_call_capabilities_are_public_and_honest():
    response = client.get("/v1/calls/capabilities")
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


def test_call_websocket_broadcasts_live_events():
    call_id = _create_unconfigured_call()
    with client.websocket_connect(f"/ws/calls?token=jarvis-dev-token") as socket:
        sent = client.post(
            "/v1/calls/events",
            headers=AUTH,
            json={"call_id": call_id, "type": "call_status", "data": {"status": "active"}},
        )
        assert sent.status_code == 200
        event = socket.receive_json()
        assert event["call_id"] == call_id
        assert event["type"] == "call_status"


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
