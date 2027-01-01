from __future__ import annotations

import hashlib
import json
import os

os.environ.setdefault("DEVICE_TOKEN", "jarvis-dev-token")
os.environ.setdefault("ALLOW_MOCK", "1")
os.environ.setdefault("DEEPSEEK_API_KEY", "")
os.environ.setdefault("OPENROUTER_API_KEY", "")
os.environ["LIVEKIT_URL"] = ""
os.environ["LIVEKIT_API_KEY"] = ""
os.environ["LIVEKIT_API_SECRET"] = ""
os.environ["GROQ_API_KEY"] = ""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.routes import app_update

client = TestClient(app)
AUTH = {"Authorization": "Bearer jarvis-dev-token"}


def _write_release(tmp_path, version_code=7, version_name="0.7.0", payload=b"fake-apk-bytes", name="app-debug.apk"):
    apk = tmp_path / name
    apk.write_bytes(payload)
    meta = {
        "versionCode": version_code,
        "versionName": version_name,
        "sizeBytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "builtAt": "2026-12-18T10:00:00Z",
        "notes": "dev build",
        "apk": name,
    }
    (tmp_path / "latest.json").write_text(json.dumps(meta), encoding="utf-8")
    return apk


def _settings(tmp_path):
    return Settings(updates_dir=str(tmp_path), updates_lan_port=8123)


def test_app_update_requires_device_token():
    assert client.get("/v1/app/latest").status_code == 401
    assert client.get("/v1/app/apk").status_code == 401
    assert client.get("/v1/app/latest", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_app_latest_without_release(tmp_path, monkeypatch):
    monkeypatch.setattr(app_update, "releases_dir", lambda settings: tmp_path)
    response = client.get("/v1/app/latest?versionCode=1", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is False
    assert body["version_code"] == 0
    assert client.get("/v1/app/apk", headers=AUTH).status_code == 404


def test_app_latest_reports_newer_and_same_version(tmp_path, monkeypatch):
    payload = b"apk-payload" * 100
    _write_release(tmp_path, version_code=7, version_name="0.7.0", payload=payload)
    monkeypatch.setattr(app_update, "releases_dir", lambda settings: tmp_path)
    monkeypatch.setattr(app_update, "_local_ipv4_addresses", lambda: ["192.168.1.5"])

    response = client.get("/v1/app/latest?versionCode=6", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["version_code"] == 7
    assert body["version_name"] == "0.7.0"
    assert body["size_bytes"] == len(payload)
    assert body["sha256"] == hashlib.sha256(payload).hexdigest()
    assert body["download_path"] == "/v1/app/apk"
    assert body["lan_urls"] == ["http://192.168.1.5:8000/v1/app/apk"]

    same = client.get("/v1/app/latest?versionCode=7", headers=AUTH).json()
    assert same["available"] is False
    newer = client.get("/v1/app/latest?versionCode=8", headers=AUTH).json()
    assert newer["available"] is False


def test_app_latest_omits_lan_urls_in_cloud_mode(tmp_path, monkeypatch):
    payload = b"apk-payload" * 100
    _write_release(tmp_path, version_code=7, version_name="0.7.0", payload=payload)
    monkeypatch.setattr(app_update, "releases_dir", lambda settings: tmp_path)
    monkeypatch.setattr(app_update, "_local_ipv4_addresses", lambda: ["192.168.1.5"])
    cloud = Settings(
        updates_dir=str(tmp_path),
        updates_lan_port=8123,
        updates_lan_urls_enabled=False,
    )
    import asyncio

    body = asyncio.run(app_update.app_latest(version_code=6, settings=cloud))
    assert body["available"] is True
    assert body["lan_urls"] == []


def test_app_apk_streams_file(tmp_path, monkeypatch):
    payload = b"PK\x03\x04fake-apk" * 50
    _write_release(tmp_path, version_code=3, version_name="0.3.0", payload=payload)
    monkeypatch.setattr(app_update, "releases_dir", lambda settings: tmp_path)

    response = client.get("/v1/app/apk", headers=AUTH)
    assert response.status_code == 200
    assert response.content == payload
    assert response.headers["content-type"] == app_update.APK_MEDIA_TYPE
    assert "jarvis-0.3.0.apk" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"


def test_app_latest_rejects_escaping_apk_name(tmp_path, monkeypatch):
    _write_release(tmp_path)
    outside = tmp_path.parent / "outside.apk"
    outside.write_bytes(b"nope")
    (tmp_path / "latest.json").write_text(
        json.dumps({"versionCode": 9, "apk": "../outside.apk"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(app_update, "releases_dir", lambda settings: tmp_path)
    body = client.get("/v1/app/latest?versionCode=1", headers=AUTH).json()
    assert body["available"] is False
    assert client.get("/v1/app/apk", headers=AUTH).status_code == 404


def test_releases_dir_defaults_and_custom(tmp_path):
    default = app_update.releases_dir(Settings(updates_dir=""))
    assert default.name == "releases"
    custom = app_update.releases_dir(_settings(tmp_path))
    assert custom == tmp_path.resolve()
