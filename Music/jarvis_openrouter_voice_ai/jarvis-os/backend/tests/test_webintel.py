from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from app.live.context import (
    LiveContext,
    clear_cache,
    get_cached,
    set_cached,
)
from app.live.data_sources import parse_fuel_page, parse_gold_rates, parse_silver_rates
from app.live.information_verifier import (
    VerificationReport,
    classify_source,
    freshness_for,
    refresh_freshness,
    verify_results,
)
from app.live.query_classifier import LiveIntent, LIVE_ROUTER
from app.live import web_intelligence as web_intelligence_module
from app.live.research_engine import _dedupe_findings, expand_query, run_deep_research
from app.live.web_intelligence import status
from app.live.web_scraper import _extract_jsonld, _structured_summary, _validate_url
from app.live.web_search import SearchResult


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------


def test_gold_query_has_purity_city_and_market_class():
    intent = LIVE_ROUTER.route("What is the gold rate in Bangalore today?")
    assert intent.needs_live is True
    assert intent.category == "gold"
    assert intent.city == "bangalore"
    assert intent.intent_class == "market_financial"
    assert intent.entities["metal"] == "gold"


def test_gold_query_detects_22k_purity():
    intent = LIVE_ROUTER.route("22K gold price per 10 gram in Delhi")
    assert intent.category == "gold"
    assert intent.entities["purity"] == "22k"
    assert intent.city == "delhi"


def test_fuel_query_detects_fuel_type_and_city():
    intent = LIVE_ROUTER.route("petrol price in Delhi today")
    assert intent.category == "fuel"
    assert intent.city == "delhi"
    assert "petrol" in intent.entities["fuels"]


def test_product_query_is_product_research():
    intent = LIVE_ROUTER.route("best laptop under 60000")
    assert intent.category == "product"
    assert intent.intent_class == "product_research"
    assert intent.entities["budget"] == 60000


def test_deep_research_phrase_triggers_deep_mode():
    intent = LIVE_ROUTER.route("research the impact of AI on jobs")
    assert intent.needs_live is True
    assert intent.deep is True
    assert intent.mode == "deep"
    assert intent.intent_class == "deep_research"


def test_explicit_client_deep_mode_overrides_heuristics():
    intent = LIVE_ROUTER.route("solid state batteries", mode="deep")
    assert intent.deep is True
    assert intent.mode == "deep"
    assert intent.intent_class == "deep_research"


def test_standard_mode_suppresses_research_phrasing():
    intent = LIVE_ROUTER.route("research the impact of AI on jobs", mode="standard")
    assert intent.deep is False
    assert intent.intent_class == "real_time"
    assert intent.needs_live is True
    assert intent.query == "the impact of AI on jobs"


def test_technical_docs_query_is_classified():
    intent = LIVE_ROUTER.route("How to install FastAPI?")
    assert intent.needs_live is True
    assert intent.intent_class == "technical_docs"


def test_greeting_still_needs_no_live_data():
    intent = LIVE_ROUTER.route("Hello JARVIS")
    assert intent.needs_live is False
    assert intent.category == "none"


# ---------------------------------------------------------------------------
# Parsers (fixtures mirror the real Goodreturns pages)
# ---------------------------------------------------------------------------


GOLD_FIXTURE = (
    "Today's gold price in India stands at ₹13,200 per gram for 24 karat gold "
    "(99.9% purity), ₹12,100 per gram for 22 karat gold (91.6% purity), and "
    "₹9,900 per gram for 18 karat gold (75% purity). "
    "24K Gold /g ₹13,200 22K Gold /g ₹12,100 18K Gold /g ₹9,900"
)

SILVER_FIXTURE = "Silver /g ₹175 Silver /kg ₹1,75,000"


def test_parse_gold_rates_reads_all_three_purities():
    rates = parse_gold_rates(GOLD_FIXTURE)
    assert rates == {24: 13200.0, 22: 12100.0, 18: 9900.0}


def test_parse_silver_rates_reads_gram_and_kg():
    gram, kg = parse_silver_rates(SILVER_FIXTURE)
    assert gram == 175.0
    assert kg == 175000.0


def test_parse_fuel_page_reads_city_date_and_price():
    title = (
        "Petrol Price in New Delhi, Petrol Rate Today (4th Dec, 2026), "
        "Rs. 102.12/Ltr - Goodreturns"
    )
    parsed = parse_fuel_page(title, "", "petrol")
    assert parsed == ("New Delhi", "4th Dec, 2026", 102.12)


def test_parse_fuel_page_handles_date_without_comma():
    title = (
        "Diesel Price in Bangalore, Diesel Rate Today (6th Dec 2026) "
        "Rs. 99.56/Ltr - Goodreturns"
    )
    parsed = parse_fuel_page(title, "", "diesel")
    assert parsed == ("Bangalore", "6th Dec 2026", 99.56)


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


@dataclass
class FakeSpecialist:
    source: str
    title: str
    text: str
    url: str
    retrieved_at: str
    timestamp: str | None = None
    confidence: float = 0.8


@dataclass
class FakePage:
    url: str
    domain: str
    title: str
    text: str
    word_count: int = 100
    retrieved_at: str = ""


def test_source_tiers_are_suffix_based():
    assert classify_source("https://www.rbi.org.in/rates") == "official"
    assert classify_source("https://in.finance.yahoo.com/quote/X") == "established"
    assert classify_source("https://random-blog.example/post") == "unknown"


def test_gold_numbers_agree_within_tolerance():
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    one = FakeSpecialist(
        source="goodreturns",
        title="Gold rate in Bangalore",
        text="24K: ₹13,200 per gram\n22K: ₹12,100 per gram",
        url="https://www.goodreturns.in/gold-rates/bangalore.html",
        retrieved_at=now,
    )
    two = FakeSpecialist(
        source="other",
        title="Gold rate in Bangalore",
        text="24K: ₹13,300 per gram\n22K: ₹12,150 per gram",
        url="https://example.com/gold",
        retrieved_at=now,
    )
    report = verify_results(specialist_results=[one, two], category="gold")
    checks = {check["metric"]: check for check in report.numeric_checks}
    assert checks["gold_24k_per_gram@bangalore"]["agreement"] is True
    assert checks["gold_22k_per_gram@bangalore"]["agreement"] is True
    assert report.contradictions == []


def test_gold_numbers_beyond_tolerance_are_a_contradiction():
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    one = FakeSpecialist(
        source="a",
        title="Gold rate in Delhi",
        text="24K: ₹13,200 per gram",
        url="https://a.example/gold",
        retrieved_at=now,
    )
    two = FakeSpecialist(
        source="b",
        title="Gold rate in Delhi",
        text="24K: ₹15,000 per gram",
        url="https://b.example/gold",
        retrieved_at=now,
    )
    report = verify_results(specialist_results=[one, two], category="gold")
    assert report.contradictions
    assert "gold_24k_per_gram@delhi" in report.contradictions[0]


def test_fuel_prices_in_different_cities_are_not_contradictions():
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    delhi = FakeSpecialist(
        source="goodreturns",
        title="Fuel prices in New Delhi",
        text="Petrol: ₹102.12 per litre",
        url="https://www.goodreturns.in/petrol-price-in-new-delhi.html",
        retrieved_at=now,
    )
    mumbai = FakeSpecialist(
        source="goodreturns",
        title="Fuel prices in Mumbai",
        text="Petrol: ₹111.21 per litre",
        url="https://www.goodreturns.in/petrol-price-in-mumbai.html",
        retrieved_at=now,
    )
    report = verify_results(specialist_results=[delhi, mumbai], category="fuel")
    assert report.contradictions == []
    metrics = {check["metric"] for check in report.numeric_checks}
    assert "fuel_petrol_per_litre@new_delhi" in metrics
    assert "fuel_petrol_per_litre@mumbai" in metrics


def test_single_source_is_marked_provisional():
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    item = FakeSpecialist(
        source="coingecko",
        title="Crypto price: Bitcoin",
        text="Price: $43,666.00",
        url="https://www.coingecko.com/en/coins/bitcoin",
        retrieved_at=now,
    )
    report = verify_results(specialist_results=[item], category="crypto")
    assert report.source_count == 1
    assert any("provisional" in note for note in report.notes)
    assert report.confidence < 0.8


def test_freshness_labels_and_cache_refresh():
    now = datetime.now(timezone.utc)
    assert freshness_for((now - timedelta(seconds=30)).isoformat(), now) == "live"
    assert freshness_for((now - timedelta(hours=30)).isoformat(), now) == "dated"

    report = VerificationReport(
        retrieved_at=(now - timedelta(hours=30)).isoformat(timespec="seconds"),
        freshness="live",
        content_at=(now - timedelta(hours=30)).isoformat(timespec="seconds"),
        content_freshness="live",
    )
    refresh_freshness(report, now)
    assert report.freshness == "dated"
    assert report.content_freshness == "dated"


# ---------------------------------------------------------------------------
# Context / XML / cache
# ---------------------------------------------------------------------------


def test_context_escapes_untrusted_xml():
    ctx = LiveContext(
        intent=LiveIntent(needs_live=True, category="news", query="test"),
        specialist_results=[
            FakeSpecialist(
                source="example",
                title="<b>Title</b>",
                text="<script>alert(1)</script> & more",
                url="https://example.com/a?x=1&y=2",
                retrieved_at="2026-12-06T00:00:00+00:00",
            )
        ],
    )
    xml = ctx.to_xml()
    assert "<script>alert(1)</script>" not in xml
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xml
    assert "&amp; more" in xml


def test_sources_summary_prefers_fetched_page_over_duplicate_search_hit():
    ctx = LiveContext(
        intent=LiveIntent(needs_live=True, category="news", query="test"),
        search_results=[
            SearchResult(
                title="Story",
                url="https://news.example.com/story",
                snippet="snippet",
                source="google_news",
                publisher="Example News",
                publisher_url="https://news.example.com",
            )
        ],
        fetched_pages=[
            FakePage(
                url="https://news.example.com/story",
                domain="news.example.com",
                title="Story",
                text="full text",
            )
        ],
    )
    sources = ctx.sources_summary()
    assert len(sources) == 1
    assert sources[0]["type"] == "page"
    assert ctx.source_count() == 1


def test_cache_marks_hit_and_refreshes_stale_freshness():
    clear_cache()
    now = datetime.now(timezone.utc)
    intent = LiveIntent(needs_live=True, category="gold", query="gold rate")
    ctx = LiveContext(
        intent=intent,
        verification=VerificationReport(
            retrieved_at=(now - timedelta(hours=2)).isoformat(timespec="seconds"),
            freshness="live",
        ),
        retrieved_at=(now - timedelta(hours=2)).isoformat(timespec="seconds"),
    )
    set_cached(intent, ctx, "auto")
    cached = get_cached(intent, "auto")
    assert cached is ctx
    assert cached.cache_hits == ["cache"]
    assert cached.verification.freshness == "recent"
    clear_cache()


def test_status_exposes_no_secret_values():
    snapshot = status()
    assert "serper_api_key" not in snapshot
    assert "brave_api_key" not in snapshot
    assert "search_providers" in snapshot
    assert "deep_research_enabled" in snapshot


# ---------------------------------------------------------------------------
# Scraper helpers
# ---------------------------------------------------------------------------


def test_private_and_local_urls_are_blocked():
    assert _validate_url("http://127.0.0.1/admin") is False
    assert _validate_url("http://localhost:8000/") is False
    assert _validate_url("file:///etc/passwd") is False
    assert _validate_url("http://192.168.1.1/") is False


def test_jsonld_product_is_flattened():
    html = """
    <html><head><script type="application/ld+json">
    {"@type":"Product","name":"Phone","offers":{"price":"19999",
     "priceCurrency":"INR","availability":"https://schema.org/InStock"}}
    </script></head></html>
    """
    summary = _structured_summary(_extract_jsonld(html))
    assert summary["name"] == "Phone"
    assert summary["price"] == "19999"
    assert summary["currency"] == "INR"
    assert summary["availability"] == "InStock"


# ---------------------------------------------------------------------------
# Research engine
# ---------------------------------------------------------------------------


def test_expand_query_strips_research_command_and_dedupes():
    variants = expand_query("research the state of solid state batteries")
    assert variants[0] == "the state of solid state batteries"
    assert len(variants) == len(set(v.lower() for v in variants))
    assert 1 <= len(variants) <= 4


def test_dedupe_findings_prefers_official_sources():
    findings = [
        {"title": "Blog", "url": "https://blog.example/a", "tier": "unknown"},
        {"title": "RBI", "url": "https://rbi.org.in/a", "tier": "official"},
        {"title": "Reuters", "url": "https://reuters.com/a", "tier": "established"},
        {"title": "Duplicate", "url": "https://rbi.org.in/a/", "tier": "official"},
    ]
    unique = _dedupe_findings(findings)
    assert [item["title"] for item in unique] == ["RBI", "Reuters", "Blog"]


@pytest.mark.asyncio
async def test_deep_research_assembles_findings_and_gaps(monkeypatch):
    async def fake_search(query, max_results=5, category="general", timeout=None):
        return [
            SearchResult(
                title=f"Result for {query}",
                url=f"https://example.com/{abs(hash(query))}",
                snippet="snippet",
                source="fake",
            )
        ]

    async def fake_specialists(intent, timeout):
        return []

    async def fake_fetch(urls, limit=None):
        return []

    monkeypatch.setattr("app.live.research_engine.search_web", fake_search)
    monkeypatch.setattr("app.live.research_engine._specialists", fake_specialists)
    monkeypatch.setattr("app.live.research_engine.fetch_pages", fake_fetch)

    intent = LiveIntent(
        needs_live=True,
        category="general",
        query="solid state batteries",
        deep=True,
        mode="deep",
    )
    report = await run_deep_research(intent, timeout=5.0)
    assert report.findings
    assert report.gaps  # no pages and fewer than three domains in this fixture
    assert report.elapsed_ms >= 0


@pytest.mark.asyncio
async def test_empty_retrieval_is_not_cached(monkeypatch):
    """A failed/empty retrieval must not be cached for the next turn."""

    async def fake_gather(intent, deadline):
        return {
            "specialists": [],
            "search_results": [],
            "pages": [],
            "specialist_ms": 0,
            "search_ms": 0,
            "fetch_ms": 0,
            "research": None,
        }

    monkeypatch.setattr("app.live.web_intelligence._gather_standard", fake_gather)

    ctx = await web_intelligence_module.run_web_intelligence(
        "latest news about empty retrieval cache probe",
        mode="standard",
    )
    assert ctx is not None
    assert ctx.source_count() == 0
    # The empty result is returned immediately but must not be cached.
    assert web_intelligence_module.get_cached(ctx.intent, "auto") is None
