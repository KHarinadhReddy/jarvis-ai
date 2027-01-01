from __future__ import annotations

import pytest

from app.live.router import LiveRouter, LIVE_ROUTER
from app.live.context import LiveContext, gather_live_context
from app.live.router import LiveIntent


def test_router_detects_weather_intent():
    result = LIVE_ROUTER.route("What is the weather in London?")
    assert result.needs_live is True
    assert result.category == "weather"
    assert result.city == "London"


def test_router_detects_crypto_intent():
    result = LIVE_ROUTER.route("What is the price of Bitcoin?")
    assert result.needs_live is True
    assert result.category == "crypto"


def test_router_detects_news_intent():
    result = LIVE_ROUTER.route("What is the latest news about AI?")
    assert result.needs_live is True
    assert result.category == "news"


def test_router_detects_fx_intent():
    result = LIVE_ROUTER.route("Convert 100 USD to EUR")
    assert result.needs_live is True
    assert result.category == "fx"


def test_router_detects_fact_intent():
    result = LIVE_ROUTER.route("Who is the president of France?")
    assert result.needs_live is True
    assert result.category == "fact"


def test_router_passes_plain_greeting():
    result = LIVE_ROUTER.route("Hello JARVIS")
    assert result.needs_live is False
    assert result.category == "none"


def test_router_handles_search_command():
    result = LIVE_ROUTER.route("Search for the latest cricket scores")
    assert result.needs_live is True
    assert result.category == "general"


def test_router_handles_followup():
    result = LIVE_ROUTER.route(
        "What about tomorrow?",
        previous_query="What is the weather in London?",
    )
    assert result.needs_live is True
    assert result.followup is True


@pytest.mark.asyncio
async def test_gather_live_context_returns_none_for_plain_greeting():
    result = await gather_live_context("Hello JARVIS")
    assert result is None


def _ctx() -> LiveContext:
    return LiveContext(
        intent=LiveIntent(needs_live=True, category="fact", query="Who is the president of France?"),
        search_results=[],
        fetched_pages=[],
        specialist_results=[],
        router_ms=0,
        search_ms=0,
        fetch_ms=0,
        specialist_ms=0,
        total_ms=0,
    )


def test_live_context_to_xml_contains_sources():
    ctx = _ctx()
    ctx.specialist_results = [
        type("R", (), {"source": "open-meteo", "title": "Weather in London", "text": "It is 8C", "url": "https://example.com", "confidence": 0.95, "timestamp": "2026-12-06"})(),
    ]
    xml = ctx.to_xml()
    assert "<live_context>" in xml
    assert "<specialist_results>" in xml
    assert "open-meteo" in xml


def test_live_context_sources_summary():
    ctx = _ctx()
    ctx.search_results = [
        type("R", (), {"source": "serper", "title": "Test News", "url": "https://news.example.com", "snippet": "AI news", "timestamp": None})(),
    ]
    sources = ctx.sources_summary()
    assert len(sources) == 1
    assert sources[0]["source"] == "serper"
