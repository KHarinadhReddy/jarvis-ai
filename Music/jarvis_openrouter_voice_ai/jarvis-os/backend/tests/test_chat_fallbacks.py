from __future__ import annotations

import pytest

from app.config import Settings
from app.providers import ProviderError, build_provider
from app.routes import chat


def _settings(**overrides) -> Settings:
    values = {
        "openrouter_api_key": "sk-or-test",
        "openrouter_model": "nvidia/nemotron-3.5-super-vl:free",
        "groq_api_key": "gsk-test",
        "groq_model": "llama-3.3-70b-versatile",
        "groq_fallback_models": ["llama-3.1-8b-instant"],
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.asyncio
async def test_selected_paid_model_is_tried_first_then_groq(monkeypatch):
    async def fake_catalog(settings):
        return {
            "details": [
                {"id": "nvidia/nemotron-3.5-super-vl:free", "free": True},
                {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "free": True},
                {"id": "google/gemma-4-31b-it:free", "free": True},
            ]
        }

    monkeypatch.setattr(chat, "get_catalog", fake_catalog)
    selected, candidates = await chat._fallback_candidates(
        _settings(), "anthropic/claude-sonnet-4.5"
    )

    assert selected == "anthropic/claude-sonnet-4.5"
    assert candidates[0] == "anthropic/claude-sonnet-4.5"
    assert candidates[1] == "groq/llama-3.3-70b-versatile"
    assert len(candidates) <= chat._MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_groq_fallback_skips_the_catalogue_round_trip(monkeypatch):
    calls = 0

    async def fake_catalog(settings):
        nonlocal calls
        calls += 1
        return {"details": [{"id": "free/ok:free", "free": True}]}

    monkeypatch.setattr(chat, "get_catalog", fake_catalog)
    _, candidates = await chat._fallback_candidates(_settings(), "paid/model")

    assert calls == 0
    assert candidates[0] == "paid/model"
    assert any(model.startswith("groq/") for model in candidates)


@pytest.mark.asyncio
async def test_catalogue_is_used_when_no_fast_fallback_exists(monkeypatch):
    async def fake_catalog(settings):
        return {"details": [{"id": "free/ok:free", "free": True}]}

    monkeypatch.setattr(chat, "get_catalog", fake_catalog)
    _, candidates = await chat._fallback_candidates(
        _settings(groq_api_key="", groq_fallback_models=[]), "paid/model"
    )

    assert "free/ok:free" in candidates


@pytest.mark.asyncio
async def test_cooling_model_is_skipped(monkeypatch):
    async def fake_catalog(settings):
        return {"details": [{"id": "free/ok:free", "free": True}]}

    monkeypatch.setattr(chat, "get_catalog", fake_catalog)
    chat._cooldowns.clear()
    chat._cool_down("bad/model")
    try:
        _, candidates = await chat._fallback_candidates(_settings(), "bad/model")
        assert candidates[0] == "groq/llama-3.3-70b-versatile"
    finally:
        chat._cooldowns.clear()


def test_only_real_daily_limit_errors_mention_the_daily_cap():
    upstream = ProviderError("Provider returned error", 429)
    assert "daily" not in chat._friendly_error(upstream).lower()

    daily = ProviderError("free-models-per-day limit reached", 429)
    assert "daily" in chat._friendly_error(daily).lower()


def test_tpm_413_is_retryable_and_friendly():
    exc = ProviderError(
        "Provider returned HTTP 413: {'error':{'message':'Request too large for model openai/gpt-oss-20b in organization org_x on tokens per minute (TPM): Limit 8000'}}",
        413,
    )
    assert chat._retryable(exc) is True
    msg = chat._friendly_error(exc)
    assert "token-per-minute" in msg.lower() or "tpm" in msg.lower() or "tried another model" in msg.lower()
    assert "org_" not in msg
    assert "Request too large for model" not in msg


def test_payload_413_has_friendly_message():
    exc = ProviderError("Request body too large", 413)
    assert chat._retryable(exc) is True
    msg = chat._friendly_error(exc)
    assert "too large" in msg.lower()


def test_groq_prefix_routes_to_groq_provider():
    provider = build_provider(_settings(), "groq/llama-3.3-70b-versatile")
    assert provider.name == "groq"
    assert provider.model == "llama-3.3-70b-versatile"
