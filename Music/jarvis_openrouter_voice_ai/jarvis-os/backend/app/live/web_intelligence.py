from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from .config import LIVE_SETTINGS
from .context import (
    LiveContext,
    cache_size,
    get_cached,
    last_retrieval,
    recent_history,
    record_history,
    set_cached,
)
from .data_sources import run_specialists
from .information_verifier import verify_results
from .query_classifier import LIVE_ROUTER, LiveIntent
from .research_engine import run_deep_research
from .web_scraper import fetch_pages
from .web_search import SearchResult, search_products, search_web

log = logging.getLogger("jarvis.webintel")

# Standard retrieval is intentionally bounded. Deep research is explicit and
# gets its own, larger budget.
STANDARD_BUDGET_SECONDS = 3.5
SPECIALIST_CAP_SECONDS = 3.5
SEARCH_CAP_SECONDS = 2.8

_SEARCH_FIRST = {"news", "sports", "general", "product", "technical_docs"}
_SPECIALIST_ONLY = {"weather", "crypto", "fx", "stock", "gold", "fuel", "fact"}
_FETCH_CATEGORIES = {"news", "sports", "general", "product", "technical_docs"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _remaining(deadline: float) -> float:
    return max(0.0, deadline - time.perf_counter())


async def _run_specialists(intent: LiveIntent, cap: float) -> list:
    try:
        return await asyncio.wait_for(run_specialists(intent), timeout=max(0.2, cap))
    except asyncio.TimeoutError:
        log.warning("Specialists timed out for %s", intent.category)
        return []
    except Exception as exc:
        log.warning("Specialists failed: %s", exc)
        return []


async def _run_search(intent: LiveIntent, cap: float) -> list[SearchResult]:
    try:
        if intent.category == "product":
            return await asyncio.wait_for(
                search_products(
                    intent.query,
                    max_results=LIVE_SETTINGS.max_search_results,
                    timeout=min(2.6, max(0.4, cap)),
                ),
                timeout=max(0.2, cap),
            )
        return await asyncio.wait_for(
            search_web(
                intent.query,
                category=intent.category,
                timeout=min(2.6, max(0.4, cap)),
            ),
            timeout=max(0.2, cap),
        )
    except asyncio.TimeoutError:
        log.warning("Search timed out for %s", intent.category)
        return []
    except Exception as exc:
        log.warning("Search failed: %s", exc)
        return []


async def _run_fetch(urls: list[str], cap: float) -> list:
    if not urls or cap < 0.4:
        return []
    try:
        return await asyncio.wait_for(
            fetch_pages(urls, limit=LIVE_SETTINGS.max_pages_to_fetch),
            timeout=cap,
        )
    except asyncio.TimeoutError:
        log.warning("Page fetch timed out")
        return []
    except Exception as exc:
        log.warning("Page fetch failed: %s", exc)
        return []


def _verification_inputs(research: Any) -> list[SearchResult]:
    """Turn deep-research findings into search-like objects for the verifier."""
    if research is None:
        return []
    items: list[SearchResult] = []
    for finding in getattr(research, "findings", []) or []:
        items.append(
            SearchResult(
                title=str(finding.get("title", "")),
                url=str(finding.get("url", "")),
                snippet=str(finding.get("snippet", "")),
                source=str(finding.get("source", "research")),
                timestamp=None,
                publisher=str(finding.get("publisher", "")),
                publisher_url=str(finding.get("publisher_url", "")),
            )
        )
    return items


async def _gather_standard(intent: LiveIntent, deadline: float) -> dict[str, Any]:
    """Gather sources for one live question within the standard budget."""
    specialists: list = []
    search_results: list[SearchResult] = []
    pages: list = []
    specialist_ms = 0
    search_ms = 0
    fetch_ms = 0

    category = intent.category
    # Categories with a fast, authoritative specialist run it first. A failed
    # specialist falls back to web search rather than returning nothing.
    if category in _SPECIALIST_ONLY:
        started = time.perf_counter()
        specialists = await _run_specialists(
            intent, min(SPECIALIST_CAP_SECONDS, _remaining(deadline))
        )
        specialist_ms = round((time.perf_counter() - started) * 1000)
        if not specialists:
            started = time.perf_counter()
            search_results = await _run_search(
                intent, min(SEARCH_CAP_SECONDS, _remaining(deadline))
            )
            search_ms = round((time.perf_counter() - started) * 1000)
    else:
        started = time.perf_counter()
        search_results = await _run_search(
            intent, min(SEARCH_CAP_SECONDS, _remaining(deadline))
        )
        search_ms = round((time.perf_counter() - started) * 1000)

    # Fetch full pages only for search-first categories, and only while there is
    # budget left. Market/weather answers come from structured specialists.
    if (
        search_results
        and category in _FETCH_CATEGORIES
        and _remaining(deadline) > 0.5
    ):
        candidates = [
            r
            for r in search_results
            if r.url and getattr(r, "source", "") != "google_news"
        ]
        urls = [r.url for r in candidates[: LIVE_SETTINGS.max_pages_to_fetch]]
        started = time.perf_counter()
        pages = await _run_fetch(
            urls, min(LIVE_SETTINGS.fetch_timeout + 0.9, _remaining(deadline))
        )
        fetch_ms = round((time.perf_counter() - started) * 1000)

    return {
        "specialists": specialists,
        "search_results": search_results,
        "pages": pages,
        "specialist_ms": specialist_ms,
        "search_ms": search_ms,
        "fetch_ms": fetch_ms,
        "research": None,
    }


async def _gather_deep(intent: LiveIntent) -> dict[str, Any]:
    started = time.perf_counter()
    research = await run_deep_research(intent, timeout=LIVE_SETTINGS.deep_timeout)
    elapsed = round((time.perf_counter() - started) * 1000)
    return {
        "specialists": list(getattr(research, "specialists", []) or []),
        "search_results": [],
        "pages": list(getattr(research, "pages", []) or []),
        "specialist_ms": 0,
        "search_ms": elapsed,
        "fetch_ms": 0,
        "research": research,
    }


async def run_web_intelligence(
    query: str,
    previous_query: str | None = None,
    mode: str | None = None,
) -> LiveContext | None:
    """Main entry point for live retrieval.

    Returns ``None`` when the question is timeless and needs no web data. Never
    raises for ordinary network failures: a context with a low-confidence
    verification report is better than breaking the chat request.
    """
    overall_start = time.perf_counter()

    # Step 1: classify
    router_start = time.perf_counter()
    try:
        intent = LIVE_ROUTER.route(query, previous_query, mode=mode)
    except Exception:
        log.exception("Live classifier failed")
        return None
    router_ms = round((time.perf_counter() - router_start) * 1000)
    if not intent.needs_live:
        return None

    # Deep research can be disabled server-side; fall back to standard live.
    deep = bool(intent.deep and LIVE_SETTINGS.deep_research_enabled)
    if intent.deep and not deep:
        intent.deep = False
        intent.mode = "auto"
        if intent.intent_class == "deep_research":
            intent.intent_class = "real_time"
    run_mode = "deep" if deep else "auto"
    intent.mode = run_mode

    # Step 2: cache
    cached = get_cached(intent, run_mode)
    if cached is not None:
        cached.router_ms = router_ms
        cached.total_ms = round((time.perf_counter() - overall_start) * 1000)
        cached.phase("cache", 0, hit=True)
        return cached

    phases: list[dict] = [{"name": "classify", "ms": router_ms, "intent": intent.category}]
    deadline = overall_start + (
        LIVE_SETTINGS.deep_timeout if deep else STANDARD_BUDGET_SECONDS
    )

    # Step 3: gather
    if deep:
        gathered = await _gather_deep(intent)
        phases.append(
            {
                "name": "research",
                "ms": gathered["search_ms"],
                "sources": len(gathered["research"].findings),
            }
        )
    else:
        gathered = await _gather_standard(intent, deadline)
        if gathered["specialist_ms"]:
            phases.append(
                {
                    "name": "specialists",
                    "ms": gathered["specialist_ms"],
                    "results": len(gathered["specialists"]),
                }
            )
        if gathered["search_ms"]:
            phases.append(
                {
                    "name": "search",
                    "ms": gathered["search_ms"],
                    "results": len(gathered["search_results"]),
                }
            )
        if gathered["fetch_ms"]:
            phases.append(
                {
                    "name": "fetch",
                    "ms": gathered["fetch_ms"],
                    "pages": len(gathered["pages"]),
                }
            )

    # Step 4: verify
    verify_start = time.perf_counter()
    verification = verify_results(
        specialist_results=gathered["specialists"],
        search_results=(
            gathered["search_results"]
            if not deep
            else _verification_inputs(gathered["research"])
        ),
        fetched_pages=gathered["pages"],
        category=intent.category,
    )
    phases.append(
        {
            "name": "verify",
            "ms": round((time.perf_counter() - verify_start) * 1000),
            "sources": verification.source_count,
            "confidence": round(verification.confidence, 2),
        }
    )

    ctx = LiveContext(
        intent=intent,
        search_results=gathered["search_results"],
        fetched_pages=gathered["pages"],
        specialist_results=gathered["specialists"],
        router_ms=router_ms,
        search_ms=gathered["search_ms"],
        fetch_ms=gathered["fetch_ms"],
        specialist_ms=gathered["specialist_ms"],
        total_ms=round((time.perf_counter() - overall_start) * 1000),
        verification=verification,
        research=gathered["research"],
        mode=run_mode,
        deep=deep,
        retrieved_at=_now_iso(),
        phases=phases,
    )

    # Never cache a failed/empty retrieval. A transient provider timeout should
    # not make the next identical question return nothing for the whole TTL.
    if verification.source_count > 0:
        set_cached(intent, ctx, run_mode)
    record_history(ctx)
    log.info(
        "webintel %s %s sources=%d confidence=%.2f %dms",
        intent.category,
        run_mode,
        verification.source_count,
        verification.confidence,
        ctx.total_ms,
    )
    return ctx


# ---------------------------------------------------------------------------
# Status for the GUI HUD
# ---------------------------------------------------------------------------


def _provider_names() -> tuple[list[str], list[str]]:
    providers = []
    keyed = []
    if LIVE_SETTINGS.serper_api_key:
        providers.append("serper")
        keyed.append("serper")
    if LIVE_SETTINGS.brave_api_key:
        providers.append("brave")
        keyed.append("brave")
    providers.extend(["google_news", "duckduckgo"])
    return providers, keyed


def status() -> dict[str, Any]:
    """Non-secret status snapshot for ``/v1/webintel/status`` and the HUD."""
    providers, keyed = _provider_names()
    return {
        "enabled": LIVE_SETTINGS.live_web_enabled,
        "deep_research_enabled": LIVE_SETTINGS.deep_research_enabled,
        "mode": "hybrid",
        "search_providers": providers,
        "keyed_providers": keyed,
        "zero_key_fallbacks": [p for p in providers if p not in keyed],
        "cache_entries": cache_size(),
        "history": recent_history(20),
        "last_retrieval": last_retrieval(),
        "specialists": {
            "weather": LIVE_SETTINGS.specialist_weather,
            "crypto": LIVE_SETTINGS.specialist_crypto,
            "fx": LIVE_SETTINGS.specialist_fx,
            "wikipedia": LIVE_SETTINGS.specialist_wikipedia,
            "gold": LIVE_SETTINGS.specialist_gold,
            "fuel": LIVE_SETTINGS.specialist_fuel,
            "stock": LIVE_SETTINGS.specialist_stock,
            "papers": LIVE_SETTINGS.specialist_papers,
        },
        "scraper": {
            "robots": LIVE_SETTINGS.robots_enabled,
            "jsonld": LIVE_SETTINGS.jsonld_enabled,
            "playwright": LIVE_SETTINGS.playwright_enabled,
            "retries": LIVE_SETTINGS.fetch_retries,
        },
        "limits": {
            "standard_budget_seconds": STANDARD_BUDGET_SECONDS,
            "deep_budget_seconds": LIVE_SETTINGS.deep_timeout,
            "max_search_results": LIVE_SETTINGS.max_search_results,
            "max_pages_to_fetch": LIVE_SETTINGS.max_pages_to_fetch,
            "deep_max_sources": LIVE_SETTINGS.deep_max_sources,
        },
        "capabilities": [
            "universal_search",
            "live_prices",
            "news",
            "weather",
            "crypto",
            "fx",
            "stocks",
            "gold_silver",
            "fuel",
            "products",
            "research_papers",
            "source_verification",
            "deep_research",
        ],
    }
