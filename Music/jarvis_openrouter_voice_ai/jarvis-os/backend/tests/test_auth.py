from __future__ import annotations

import os

import pytest

os.environ.setdefault("DEVICE_TOKEN", "jarvis-dev-token")
os.environ.setdefault("ALLOW_MOCK", "1")
os.environ.setdefault("DEEPSEEK_API_KEY", "")
os.environ.setdefault("OPENROUTER_API_KEY", "")
os.environ["LIVEKIT_URL"] = ""
os.environ["LIVEKIT_API_KEY"] = ""
os.environ["LIVEKIT_API_SECRET"] = ""
os.environ["GROQ_API_KEY"] = ""

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import AuthContext, AuthError, get_auth_store
from app.config import Settings, get_settings
from app.main import app

AUTH = {"Authorization": "Bearer jarvis-dev-token"}
ADMIN = AUTH


def _client() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _pair_new_device(client: TestClient, name: str = "Test phone") -> dict:
    code_response = client.post("/v1/auth/pair-code", headers=ADMIN, json={"ttl_seconds": 600})
    assert code_response.status_code == 200, code_response.text
    code = code_response.json()["code"]
    assert len(code) == 8 and code.isdigit()
    paired = client.post(
        "/v1/auth/pair",
        json={"code": code, "device_name": name, "platform": "android"},
    )
    assert paired.status_code == 200, paired.text
    return paired.json()


def _start_session(client: TestClient, credential: str) -> tuple[dict, str]:
    response = client.post(
        "/v1/auth/session",
        json={"token": credential},
    )
    assert response.status_code == 200, response.text
    cookie_header = response.headers.get("set-cookie", "")
    csrf = response.json()["csrf_token"]
    return response.json(), cookie_header


# --------------------------------------------------------------- public surface
def test_only_healthz_is_public():
    client = _client()
    assert client.get("/healthz").status_code == 200
    for path in ("/", "/docs", "/redoc", "/openapi.json", "/webintel", "/models", "/calls"):
        response = client.get(path)
        assert response.status_code == 401, f"{path} should require auth, got {response.status_code}"
    assert client.get("/v1/health").status_code == 401
    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/app/latest").status_code == 401
    assert client.get("/v1/app/apk").status_code == 401
    assert client.post("/v1/chat", json={"messages": [{"role": "user", "content": "hi"}]}).status_code == 401
    assert client.post("/v1/auth/pair-code", json={"ttl_seconds": 600}).status_code == 401
    assert client.get("/v1/auth/devices").status_code == 401


def test_login_page_is_minimal_and_has_no_operator_data():
    client = _client()
    response = client.get("/login")
    assert response.status_code == 200
    body = response.text
    assert "localStorage" not in body
    assert "jarvis-dev-token" not in body
    assert "Access credential" in body


def test_docs_work_only_with_auth():
    client = _client()
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/docs", headers=AUTH).status_code == 200
    assert client.get("/openapi.json", headers=AUTH).status_code == 200


# --------------------------------------------------------------- device pairing
def test_pairing_code_is_single_use_and_issues_device_specific_tokens():
    client = _client()
    first = _pair_new_device(client, "Phone A")
    second = _pair_new_device(client, "Phone B")
    assert first["device_id"].startswith("dev_")
    assert second["device_id"] != first["device_id"]
    assert first["access_token"].startswith("jv_at_")
    assert first["refresh_token"].startswith("jv_rt_")
    assert first["token_type"] == "bearer"
    assert first["expires_in"] == 900
    assert first["refresh_expires_in"] == 2_592_000

    # The pairing code cannot be reused after it has minted one device.
    code_response = client.post("/v1/auth/pair-code", headers=ADMIN, json={"ttl_seconds": 600})
    code = code_response.json()["code"]
    assert client.post("/v1/auth/pair", json={"code": code}).status_code == 200
    reuse = client.post("/v1/auth/pair", json={"code": code})
    assert reuse.status_code == 401

    # Individual access tokens work and identify their own device.
    headers_a = {"Authorization": f"Bearer {first['access_token']}"}
    headers_b = {"Authorization": f"Bearer {second['access_token']}"}
    assert client.get("/v1/health", headers=headers_a).status_code == 200
    assert client.get("/v1/health", headers=headers_b).status_code == 200
    device_a = client.get("/v1/auth/device", headers=headers_a).json()
    device_b = client.get("/v1/auth/device", headers=headers_b).json()
    assert device_a["device_id"] == first["device_id"]
    assert device_b["device_id"] == second["device_id"]
    assert device_a["device_id"] != device_b["device_id"]


def test_invalid_and_expired_pairing_codes_are_rejected(monkeypatch):
    client = _client()
    assert client.post("/v1/auth/pair", json={"code": "00000000"}).status_code == 401
    assert client.post("/v1/auth/pair", json={"code": "not-a-code"}).status_code == 401

    code = client.post("/v1/auth/pair-code", headers=ADMIN, json={"ttl_seconds": 60}).json()["code"]
    clock = [1_000_000.0]
    monkeypatch.setattr("app.auth.time.time", lambda: clock[0])
    store = get_auth_store(get_settings())
    # The code was created before the clock override using real time, so mint
    # a fresh code under the controlled clock and advance past its expiry.
    pairing = store.create_pairing_code(60)
    clock[0] += 61
    assert client.post("/v1/auth/pair", json={"code": pairing.code}).status_code == 401
    assert code  # silence unused local


def test_refresh_token_rotates_and_reuse_revokes_device():
    client = _client()
    paired = _pair_new_device(client, "Rotation phone")
    old_access = paired["access_token"]
    old_refresh = paired["refresh_token"]

    refreshed = client.post(
        "/v1/auth/refresh",
        headers={"Authorization": f"Bearer {old_refresh}"},
    )
    assert refreshed.status_code == 200, refreshed.text
    rotated = refreshed.json()
    assert rotated["device_id"] == paired["device_id"]
    assert rotated["access_token"] != old_access
    assert rotated["refresh_token"] != old_refresh
    assert client.get("/v1/health", headers={"Authorization": f"Bearer {rotated['access_token']}"}).status_code == 200

    # Replaying the already-rotated refresh token is treated as theft and
    # revokes the whole device, including the newest tokens.
    replay = client.post(
        "/v1/auth/refresh",
        headers={"Authorization": f"Bearer {old_refresh}"},
    )
    assert replay.status_code == 401
    assert client.get("/v1/health", headers={"Authorization": f"Bearer {rotated['access_token']}"}).status_code == 401
    assert client.post(
        "/v1/auth/refresh",
        headers={"Authorization": f"Bearer {rotated['refresh_token']}"},
    ).status_code == 401


def test_logout_revokes_access_and_refresh_tokens():
    client = _client()
    paired = _pair_new_device(client, "Logout phone")
    access = {"Authorization": f"Bearer {paired['access_token']}"}
    refresh = {"Authorization": f"Bearer {paired['refresh_token']}"}
    assert client.get("/v1/health", headers=access).status_code == 200
    assert client.post("/v1/auth/logout", headers=access).status_code == 200
    assert client.get("/v1/health", headers=access).status_code == 401
    assert client.post("/v1/auth/refresh", headers=refresh).status_code == 401


def test_admin_can_list_and_revoke_individual_device():
    client = _client()
    keep = _pair_new_device(client, "Keep me")
    remove = _pair_new_device(client, "Remove me")
    listed = client.get("/v1/auth/devices", headers=ADMIN)
    assert listed.status_code == 200
    ids = {row["device_id"] for row in listed.json()["devices"]}
    assert {keep["device_id"], remove["device_id"]} <= ids
    assert "refresh_token" not in listed.text
    assert "access_token" not in listed.text

    deleted = client.delete(f"/v1/auth/devices/{remove['device_id']}", headers=ADMIN)
    assert deleted.status_code == 200
    assert deleted.json()["revoked"] is True
    assert client.get(
        "/v1/health",
        headers={"Authorization": f"Bearer {remove['access_token']}"},
    ).status_code == 401
    assert client.get(
        "/v1/health",
        headers={"Authorization": f"Bearer {keep['access_token']}"},
    ).status_code == 200


def test_access_token_expiry_and_revocation_are_enforced(monkeypatch):
    store = get_auth_store(get_settings())
    settings = Settings(
        device_token="unit-static",
        access_token_ttl_seconds=60,
        refresh_token_ttl_seconds=600,
    )
    clock = [2_000_000.0]
    monkeypatch.setattr("app.auth.time.time", lambda: clock[0])
    pairing = store.create_pairing_code(60)
    bundle = store.pair_device(pairing.code, "Clock phone", "test", settings)
    assert store.validate_access_token(bundle.access_token, settings) is not None
    clock[0] += 61
    assert store.validate_access_token(bundle.access_token, settings) is None
    # A still-valid refresh token can recover after the access token expired.
    rotated = store.rotate_refresh_token(bundle.refresh_token, settings)
    assert rotated.device_id == bundle.device_id
    store.revoke_device(bundle.device_id)
    assert store.validate_access_token(rotated.access_token, settings) is None


def test_no_implicit_default_device_token():
    assert Settings.model_fields["device_token"].default == ""
    settings = Settings(device_token="", device_token_previous="")
    # Static auth is disabled when no explicit token is configured.
    store = get_auth_store(settings)
    assert not store.is_static_token("jarvis-dev-token", settings)
    assert store.validate_access_token("jarvis-dev-token", settings) is None


# --------------------------------------------------------------- browser sessions
def test_browser_session_cookie_flags_csrf_and_protected_pages():
    client = _client()
    body, set_cookie = _start_session(client, "jarvis-dev-token")
    assert body["ok"] is True
    assert body["csrf_token"]
    lowered = set_cookie.lower()
    assert "jarvis_session=" in lowered
    assert "httponly" in lowered
    assert "secure" in lowered
    assert "samesite=strict" in lowered
    assert "path=/" in lowered

    # The cookie authenticates pages and API calls without bearer headers.
    for path in ("/", "/models", "/webintel", "/calls", "/v1/health", "/docs"):
        response = client.get(path)
        assert response.status_code == 200, f"{path} failed with {response.status_code}"
    webintel = client.get("/webintel").text
    calls = client.get("/calls").text
    assert "localStorage" not in webintel
    assert "localStorage" not in calls
    assert "/ws/calls?token=" not in calls
    assert "ws-ticket" in calls
    assert "X-CSRF-Token" in webintel

    session = client.get("/v1/auth/session")
    assert session.status_code == 200
    assert session.json()["authenticated"] is True
    assert session.json()["csrf_token"] == body["csrf_token"]


def test_browser_session_requires_csrf_and_same_origin_for_unsafe_methods():
    client = _client()
    body, _ = _start_session(client, "jarvis-dev-token")
    csrf = body["csrf_token"]

    # Cookie alone is rejected for state-changing calls.
    assert client.put(
        "/v1/calls/rules",
        json={"screening_enabled": True, "greeting": "hi"},
    ).status_code == 403
    assert client.put(
        "/v1/calls/rules",
        headers={"X-CSRF-Token": "wrong", "Origin": "https://testserver"},
        json={"screening_enabled": True, "greeting": "hi"},
    ).status_code == 403
    assert client.put(
        "/v1/calls/rules",
        headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
        json={"screening_enabled": True, "greeting": "hi"},
    ).status_code == 403
    ok = client.put(
        "/v1/calls/rules",
        headers={"X-CSRF-Token": csrf, "Origin": "https://testserver"},
        json={"screening_enabled": True, "greeting": "hi"},
    )
    assert ok.status_code == 200
    assert ok.json()["screening_enabled"] is True

    # Session cookie creation itself does not accept the wrong credential.
    other = _client()
    assert other.post("/v1/auth/session", json={"token": "wrong"}).status_code == 401


def test_browser_session_revocation_and_logout():
    client = _client()
    body, _ = _start_session(client, "jarvis-dev-token")
    csrf = body["csrf_token"]
    cookie = client.cookies.get("jarvis_session")
    assert cookie
    assert client.post(
        "/v1/auth/logout",
        headers={"X-CSRF-Token": csrf, "Origin": "https://testserver"},
    ).status_code == 200
    assert client.get("/v1/health").status_code == 401
    # The revoked cookie cannot be replayed by another client.
    other = _client()
    other.cookies.set("jarvis_session", cookie)
    assert other.get("/v1/health").status_code == 401
    assert other.get("/webintel").status_code == 401


def test_browser_can_login_with_pair_access_token_and_device_revocation_kills_session():
    client = _client()
    paired = _pair_new_device(client, "Browser option")
    _start_session(client, paired["access_token"])
    assert client.get("/v1/health").status_code == 200
    # Revoking the device cancels its browser sessions too.
    admin = _client()
    assert admin.delete(f"/v1/auth/devices/{paired['device_id']}", headers=ADMIN).status_code == 200
    assert client.get("/v1/health").status_code == 401


def test_session_ttl_expiry():
    store = get_auth_store(get_settings())
    clock = [3_000_000.0]
    import app.auth as auth_module

    real_time = auth_module.time.time
    auth_module.time.time = lambda: clock[0]
    try:
        bundle = store.create_session("static", None, ttl_seconds=60)
        assert store.validate_session(bundle.session_token) is not None
        clock[0] += 61
        assert store.validate_session(bundle.session_token) is None
    finally:
        auth_module.time.time = real_time


# --------------------------------------------------------------- WS tickets
def test_ws_ticket_flow_single_use_and_legacy_query_rejected():
    client = _client()
    call_id_response = client.post(
        "/v1/calls/start",
        headers=AUTH,
        json={"mode": "app", "label": "Ticket test", "subject": "ws"},
    )
    assert call_id_response.status_code == 503
    call_id = call_id_response.json()["call_id"]

    issued = client.post("/v1/auth/ws-ticket", headers=AUTH)
    assert issued.status_code == 200
    ticket = issued.json()["ticket"]
    assert ticket.startswith("jv_ws_")
    assert issued.json()["expires_in"] == 30

    with client.websocket_connect("/ws/calls") as socket:
        socket.send_json({"ticket": ticket})
        sent = client.post(
            "/v1/calls/events",
            headers=AUTH,
            json={"call_id": call_id, "type": "call_status", "data": {"status": "active"}},
        )
        assert sent.status_code == 200
        event = socket.receive_json()
        assert event["call_id"] == call_id
        assert event["type"] == "call_status"

    # Same ticket cannot be used twice.
    with client.websocket_connect("/ws/calls") as socket:
        socket.send_json({"ticket": ticket})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1008

    # Query string ticket/token is not accepted.
    with client.websocket_connect(f"/ws/calls?ticket={ticket}") as socket:
        socket.send_json({"ticket": ticket})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1008


def test_ws_ticket_requires_csrf_when_using_browser_session():
    client = _client()
    body, _ = _start_session(client, "jarvis-dev-token")
    csrf = body["csrf_token"]
    assert client.post("/v1/auth/ws-ticket").status_code == 403
    assert client.post(
        "/v1/auth/ws-ticket",
        headers={"X-CSRF-Token": csrf, "Origin": "https://testserver"},
    ).status_code == 200


def test_expired_ws_ticket_is_rejected(monkeypatch):
    store = get_auth_store(get_settings())
    clock = [4_000_000.0]
    monkeypatch.setattr("app.auth.time.time", lambda: clock[0])
    ticket, ttl = store.issue_ws_ticket(AuthContext(kind="static"), 30)
    assert ttl == 30
    clock[0] += 31
    assert store.consume_ws_ticket(ticket) is None


def test_pair_device_expiry_and_invalid_codes():
    store = get_auth_store(get_settings())
    settings = Settings(device_token="unit-static")
    with pytest.raises(AuthError):
        store.pair_device("00000000", "x", "test", settings)
    import app.auth as auth_module

    clock = [6_000_000.0]
    real_time = auth_module.time.time
    auth_module.time.time = lambda: clock[0]
    try:
        code = store.create_pairing_code(60)
        clock[0] += 61
        with pytest.raises(AuthError):
            store.pair_device(code.code, "late", "test", settings)
    finally:
        auth_module.time.time = real_time
