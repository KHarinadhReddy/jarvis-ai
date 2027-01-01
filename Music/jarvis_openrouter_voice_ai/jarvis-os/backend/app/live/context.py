from __future__ import annotations

import hashlib
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from xml.sax.saxutils import escape

from .config import LIVE_SETTINGS
from .data_sources import SpecialistResult
from .information_verifier import (
    VerificationReport,
    classify_source,
    domain_of,
    refresh_freshness,
)
from .query_classifier import LiveIntent, LIVE_ROUTER
from .web_scraper import FetchedPage
from .web_search import SearchResult

log = logging.getLogger("jarvis.webintel.context")


def _x(value: Any, attr: bool = False) -> str:
    """Escape untrusted text for XML, including attribute values."""
    text = escape(str(value if value is not None else ""))
    if attr:
        text = text.replace('"', "&quot;")
    return text


@dataclass(slots=True)
class LiveContext:
    """Assembled live context for injection into the model."""

    intent: LiveIntent
    search_results: list[SearchResult] = field(default_factory=list)
    fetched_pages: list[FetchedPage] = field(default_factory=list)
    specialist_results: list[SpecialistResult] = field(default_factory=list)
    cache_hits: list[str] = field(default_factory=list)
    router_ms: int = 0
    search_ms: int = 0
    fetch_ms: int = 0
    specialist_ms: int = 0
    total_ms: int = 0

    # Web Intelligence fields (all defaulted for compatibility with callers
    # that construct LiveContext directly, including the existing tests).
    verification: VerificationReport | None = None
    research: Any = None
    mode: str = "auto"
    deep: bool = False
    retrieved_at: str = ""
    phases: list[dict] = field(default_factory=list)

    def source_count(self) -> int:
        """Number of independent source domains represented in the context."""
        domains = {
            source.get("domain")
            for source in self.sources_summary()
            if source.get("domain")
        }
        return len(domains) if domains else len(self.sources_summary())

    def to_xml(self) -> str:
        """Format as an XML block for the model.

        All source text is escaped: scraped pages are untrusted and may contain
        angle brackets or text that looks like XML.
        """
        parts = ["<live_context>"]
        parts.append(f"  <query>{_x(self.intent.query)}</query>")
        parts.append(f"  <category>{_x(self.intent.category)}</category>")
        parts.append(f"  <intent_class>{_x(self.intent.intent_class)}</intent_class>")
        parts.append(f"  <mode>{_x(self.mode)}</mode>")
        if self.retrieved_at:
            parts.append(f"  <retrieved_at>{_x(self.retrieved_at)}</retrieved_at>")

        if self.verification is not None:
            v = self.verification
            parts.append(
                f'  <verification sources="{v.source_count}" '
                f'confidence="{v.confidence:.2f}" freshness="{_x(v.freshness, attr=True)}" '
                f'content_freshness="{_x(v.content_freshness, attr=True)}">'
            )
            if v.domains:
                parts.append(f"    <domains>{_x(', '.join(v.domains[:12]))}</domains>")
            if v.official_sources:
                parts.append(
                    f"    <official_sources>{_x(', '.join(v.official_sources[:6]))}</official_sources>"
                )
            if v.numeric_checks:
                parts.append("    <numeric_checks>")
                for check in v.numeric_checks[:10]:
                    agreement = check.get("agreement")
                    rendered = ", ".join(
                        f"{entry['source']} {entry['value']:g}"
                        for entry in check.get("values", [])[:4]
                    )
                    parts.append(
                        f'      <check metric="{_x(check.get("metric", ""), attr=True)}" '
                        f'agreement="{_x(str(agreement).lower(), attr=True)}">'
                        f"{_x(rendered)}</check>"
                    )
                parts.append("    </numeric_checks>")
            for contradiction in v.contradictions[:4]:
                parts.append(f"    <contradiction>{_x(contradiction)}</contradiction>")
            for note in v.notes[:4]:
                parts.append(f"    <note>{_x(note)}</note>")
            parts.append("  </verification>")

        if self.specialist_results:
            parts.append("  <specialist_results>")
            for r in self.specialist_results:
                parts.append(
                    f'    <result source="{_x(r.source, attr=True)}" '
                    f'confidence="{r.confidence:.2f}" '
                    f'tier="{_x(classify_source(r.url), attr=True)}">'
                )
                parts.append(f"      <title>{_x(r.title)}</title>")
                parts.append(f"      <text>{_x(r.text)}</text>")
                parts.append(f"      <url>{_x(r.url)}</url>")
                if r.timestamp:
                    parts.append(f"      <timestamp>{_x(r.timestamp)}</timestamp>")
                retrieved = getattr(r, "retrieved_at", "")
                if retrieved:
                    parts.append(f"      <retrieved_at>{_x(retrieved)}</retrieved_at>")
                parts.append("    </result>")
            parts.append("  </specialist_results>")

        if self.search_results:
            parts.append("  <search_results>")
            for r in self.search_results[:8]:
                source_url = getattr(r, "publisher_url", "") or r.url
                parts.append(
                    f'    <result source="{_x(r.source, attr=True)}" '
                    f'tier="{_x(classify_source(source_url), attr=True)}">'
                )
                parts.append(f"      <title>{_x(r.title)}</title>")
                parts.append(f"      <snippet>{_x(r.snippet)}</snippet>")
                publisher = getattr(r, "publisher", "")
                if publisher:
                    parts.append(f"      <publisher>{_x(publisher)}</publisher>")
                parts.append(f"      <url>{_x(r.url)}</url>")
                if r.timestamp:
                    parts.append(f"      <timestamp>{_x(r.timestamp)}</timestamp>")
                parts.append("    </result>")
            parts.append("  </search_results>")

        if self.fetched_pages:
            parts.append("  <fetched_pages>")
            for p in self.fetched_pages[:4]:
                parts.append(
                    f'    <page domain="{_x(p.domain, attr=True)}" words="{p.word_count}">'
                )
                parts.append(f"      <title>{_x(p.title)}</title>")
                parts.append(f"      <text>{_x(p.text[:3000])}</text>")
                parts.append(f"      <url>{_x(p.url)}</url>")
                if p.retrieved_at:
                    parts.append(f"      <retrieved_at>{_x(p.retrieved_at)}</retrieved_at>")
                parts.append("    </page>")
            parts.append("  </fetched_pages>")

        if self.research is not None and hasattr(self.research, "to_xml"):
            parts.append(self.research.to_xml())

        parts.append("</live_context>")
        return "\n".join(parts)

    def sources_summary(self) -> list[dict[str, Any]]:
        """Compact source list for the SSE ``sources`` event and the HUD.

        One entry per URL, preferring the richest representation: a fetched page
        over its search snippet, and a specialist result over both.
        """
        sources: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(entry: dict[str, Any]) -> None:
            key = (entry.get("url") or "").strip().rstrip("/").lower()
            if not key:
                key = f"{entry.get('type', '')}:{entry.get('title', '')}".lower()
            if key in seen:
                return
            seen.add(key)
            sources.append(entry)

        for r in self.specialist_results:
            add(
                {
                    "type": "specialist",
                    "source": r.source,
                    "title": r.title,
                    "url": r.url,
                    "domain": domain_of(r.url),
                    "tier": classify_source(r.url),
                    "retrieved_at": getattr(r, "retrieved_at", "") or self.retrieved_at,
                }
            )
        for p in self.fetched_pages:
            add(
                {
                    "type": "page",
                    "source": p.domain,
                    "title": p.title,
                    "url": p.url,
                    "domain": p.domain,
                    "tier": classify_source(p.url),
                    "retrieved_at": p.retrieved_at or self.retrieved_at,
                }
            )
        for r in self.search_results:
            publisher = getattr(r, "publisher", "") or ""
            source_url = getattr(r, "publisher_url", "") or r.url
            add(
                {
                    "type": "search",
                    "source": publisher or r.source,
                    "publisher": publisher,
                    "title": r.title,
                    "url": r.url,
                    "domain": domain_of(source_url),
                    "tier": classify_source(source_url),
                    "retrieved_at": self.retrieved_at,
                }
            )
        if self.research is not None:
            for finding in list(getattr(self.research, "findings", []) or [])[:20]:
                url = str(finding.get("url", "") or "")
                add(
                    {
                        "type": "research",
                        "source": str(finding.get("source", "research") or "research"),
                        "title": str(finding.get("title", "") or ""),
                        "url": url,
                        "domain": str(finding.get("domain", "") or domain_of(url)),
                        "tier": str(finding.get("tier", "unknown") or "unknown"),
                        "retrieved_at": self.retrieved_at,
                    }
                )
        return sources

    def phase(self, name: str, ms: int, **extra: Any) -> None:
        self.phases.append({"name": name, "ms": ms, **extra})


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_cache: dict[str, tuple[float, LiveContext]] = {}
_history: deque[dict] = deque(maxlen=max(1, LIVE_SETTINGS.history_size))
_last_retrieval: dict[str, Any] | None = None


def _cache_key(intent: LiveIntent, mode: str) -> str:
    entities = getattr(intent, "entities", {}) or {}
    base = (
        f"{intent.category}:{intent.query}:{intent.city or ''}:"
        f"{intent.date_hint or ''}:{mode}:{entities.get('metal', '')}:"
        f"{','.join(entities.get('fuels', []))}:{entities.get('purity', '')}"
    )
    return hashlib.sha256(base.encode()).hexdigest()[:32]


def _ttl_for(category: str) -> int:
    return {
        "news": LIVE_SETTINGS.cache_ttl_news,
        "crypto": LIVE_SETTINGS.cache_ttl_prices,
        "fx": LIVE_SETTINGS.cache_ttl_prices,
        "stock": LIVE_SETTINGS.cache_ttl_prices,
        "gold": LIVE_SETTINGS.cache_ttl_gold,
        "fuel": LIVE_SETTINGS.cache_ttl_fuel,
        "weather": LIVE_SETTINGS.cache_ttl_news,
        "sports": LIVE_SETTINGS.cache_ttl_news,
        "product": LIVE_SETTINGS.cache_ttl_facts,
        "fact": LIVE_SETTINGS.cache_ttl_facts,
        "general": LIVE_SETTINGS.cache_ttl_facts,
    }.get(category, LIVE_SETTINGS.cache_ttl_facts)


def get_cached(intent: LiveIntent, mode: str = "auto") -> LiveContext | None:
    key = _cache_key(intent, mode)
    now = time.time()
    entry = _cache.get(key)
    if not entry:
        return None
    expires, ctx = entry
    if now >= expires:
        _cache.pop(key, None)
        return None
    if "cache" not in ctx.cache_hits:
        ctx.cache_hits.append("cache")
    refresh_freshness(ctx.verification)
    return ctx


def set_cached(intent: LiveIntent, ctx: LiveContext, mode: str = "auto") -> None:
    _cache[_cache_key(intent, mode)] = (time.time() + _ttl_for(intent.category), ctx)


def cache_size() -> int:
    now = time.time()
    for key, (expires, _ctx) in list(_cache.items()):
        if now >= expires:
            _cache.pop(key, None)
    return len(_cache)


def clear_cache() -> None:
    """Test/operations helper."""
    _cache.clear()


def record_history(ctx: LiveContext) -> None:
    global _last_retrieval
    entry = {
        "query": ctx.intent.query,
        "category": ctx.intent.category,
        "intent_class": ctx.intent.intent_class,
        "mode": ctx.mode,
        "source_count": ctx.source_count(),
        "confidence": round(ctx.verification.confidence, 2) if ctx.verification else None,
        "freshness": ctx.verification.freshness if ctx.verification else "unknown",
        "total_ms": ctx.total_ms,
        "cache_hit": bool(ctx.cache_hits),
        "at": ctx.retrieved_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _history.append(entry)
    _last_retrieval = entry


def recent_history(limit: int = 20) -> list[dict]:
    return list(_history)[-limit:][::-1]


def last_retrieval() -> dict[str, Any] | None:
    return _last_retrieval


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def gather_live_context(
    query: str,
    previous_query: str | None = None,
    mode: str | None = None,
) -> LiveContext | None:
    """Classify the question and gather live context.

    Delegates to :mod:`web_intelligence`; the lazy import avoids a module cycle
    because the engine itself imports ``LiveContext`` from this module.
    """
    from .web_intelligence import run_web_intelligence

    return await run_web_intelligence(query, previous_query, mode=mode)
