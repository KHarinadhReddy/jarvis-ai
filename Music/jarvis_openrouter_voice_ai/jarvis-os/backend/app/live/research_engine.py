from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit
from xml.sax.saxutils import escape

from .config import LIVE_SETTINGS
from .information_verifier import TIER_ESTABLISHED, TIER_OFFICIAL, classify_source, domain_of
from .query_classifier import RESEARCH_COMMAND_RE
from .web_scraper import FetchedPage, fetch_pages
from .web_search import SearchResult, search_web

log = logging.getLogger("jarvis.webintel.research")


@dataclass(slots=True)
class ResearchReport:
    """Structured deep-research output."""

    query: str
    subqueries: list[str] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    pages: list[FetchedPage] = field(default_factory=list)
    specialists: list = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    retrieved_at: str = ""
    elapsed_ms: int = 0

    @property
    def source_count(self) -> int:
        domains: set[str] = set()
        for finding in self.findings:
            if finding.get("domain"):
                domains.add(finding["domain"])
        for page in self.pages:
            if page.domain:
                domains.add(page.domain)
        for item in self.specialists:
            domain = domain_of(getattr(item, "url", None))
            if domain:
                domains.add(domain)
        return len(domains)

    def to_xml(self) -> str:
        parts = ["<research_report>"]
        parts.append(f"  <query>{escape(self.query)}</query>")
        if self.subqueries:
            parts.append("  <subqueries>")
            for subquery in self.subqueries:
                parts.append(f"    <subquery>{escape(subquery)}</subquery>")
            parts.append("  </subqueries>")
        if self.findings:
            parts.append("  <findings>")
            for finding in self.findings[:20]:
                parts.append(
                    f'    <finding tier="{escape(str(finding.get("tier", "unknown")))}">'
                )
                parts.append(f"      <title>{escape(str(finding.get('title', '')))}</title>")
                parts.append(f"      <url>{escape(str(finding.get('url', '')))}</url>")
                parts.append(f"      <domain>{escape(str(finding.get('domain', '')))}</domain>")
                snippet = str(finding.get("snippet", "") or "")
                if snippet:
                    parts.append(f"      <snippet>{escape(snippet[:500])}</snippet>")
                parts.append("    </finding>")
            parts.append("  </findings>")
        if self.pages:
            parts.append("  <extracted_pages>")
            for page in self.pages:
                parts.append(
                    f'    <page domain="{escape(page.domain)}" words="{page.word_count}">'
                )
                parts.append(f"      <title>{escape(page.title)}</title>")
                parts.append(f"      <text>{escape(page.text[:2200])}</text>")
                parts.append(f"      <url>{escape(page.url)}</url>")
                parts.append("    </page>")
            parts.append("  </extracted_pages>")
        if self.gaps:
            parts.append("  <gaps>")
            for gap in self.gaps:
                parts.append(f"    <gap>{escape(gap)}</gap>")
            parts.append("  </gaps>")
        parts.append("</research_report>")
        return "\n".join(parts)


def expand_query(query: str, max_subqueries: int | None = None) -> list[str]:
    """Turn one research question into a small set of complementary queries."""
    base = re.sub(r"\s+", " ", query).strip()
    if not base:
        return []
    # Drop the spoken research command so the engine searches the topic itself.
    base = RESEARCH_COMMAND_RE.sub("", base).strip()
    if not base:
        base = re.sub(r"\s+", " ", query).strip()
    limit = max_subqueries or LIVE_SETTINGS.deep_max_subqueries
    lower = base.lower()

    variants = [base]
    if not any(word in lower for word in ("latest", "news", "today", "current", "2026")):
        variants.append(f"{base} latest developments")
    if not any(word in lower for word in ("analysis", "explained", "overview", "guide")):
        variants.append(f"{base} explained analysis")
    if not any(word in lower for word in ("official", "report", "data", "statistics")):
        variants.append(f"{base} official report data")
    if not any(word in lower for word in ("compare", "vs", "versus", "alternatives")):
        variants.append(f"{base} comparison alternatives")

    seen: set[str] = set()
    unique: list[str] = []
    for variant in variants:
        key = variant.lower()
        if key not in seen:
            seen.add(key)
            unique.append(variant)
    return unique[: max(1, limit)]


def _canonical_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))
    except Exception:
        return url.strip()


def _tier_rank(tier: str) -> int:
    if tier == TIER_OFFICIAL:
        return 0
    if tier == TIER_ESTABLISHED:
        return 1
    return 2


def _dedupe_findings(findings: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for finding in findings:
        key = _canonical_url(str(finding.get("url", "")))
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    unique.sort(key=lambda item: (_tier_rank(str(item.get("tier", "unknown"))), item.get("title", "")))
    return unique


async def _search_one(subquery: str, timeout: float) -> list[SearchResult]:
    try:
        return await asyncio.wait_for(
            search_web(
                subquery,
                max_results=max(3, LIVE_SETTINGS.max_search_results),
                timeout=timeout,
            ),
            timeout=timeout + 0.5,
        )
    except asyncio.TimeoutError:
        log.warning("Deep-research subquery timed out: %s", subquery)
        return []
    except Exception as exc:
        log.warning("Deep-research subquery failed: %s", exc)
        return []


async def _specialists(intent, timeout: float) -> list:
    from .data_sources import run_specialists

    try:
        return await asyncio.wait_for(run_specialists(intent), timeout=timeout)
    except asyncio.TimeoutError:
        log.warning("Deep-research specialists timed out")
        return []
    except Exception as exc:
        log.warning("Deep-research specialists failed: %s", exc)
        return []


async def run_deep_research(intent, *, timeout: float | None = None) -> ResearchReport:
    """Run multi-query search, extraction, and specialist lookups in parallel.

    The caller (``web_intelligence``) owns verification and answer generation.
    This function only gathers material and records where it came from.
    """
    started = time.perf_counter()
    budget = timeout or LIVE_SETTINGS.deep_timeout
    subqueries = expand_query(getattr(intent, "query", ""))
    report = ResearchReport(
        query=str(getattr(intent, "query", "")),
        subqueries=subqueries,
        retrieved_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )

    search_timeout = min(4.0, max(2.5, budget / 3))
    specialist_timeout = min(5.0, max(2.0, budget / 2))

    semaphore = asyncio.Semaphore(2)

    async def limited_search(subquery: str) -> list[SearchResult]:
        async with semaphore:
            return await _search_one(subquery, search_timeout)

    search_tasks = [limited_search(subquery) for subquery in subqueries]
    search_results, specialists = await asyncio.gather(
        asyncio.gather(*search_tasks, return_exceptions=True),
        _specialists(intent, specialist_timeout),
    )
    report.specialists = list(specialists or [])

    findings: list[dict] = []
    seen_urls: set[str] = set()
    for index, batch in enumerate(search_results):
        if isinstance(batch, BaseException):
            continue
        subquery = subqueries[index] if index < len(subqueries) else report.query
        for item in batch:
            url = str(getattr(item, "url", "") or "")
            key = _canonical_url(url)
            if not key or key in seen_urls:
                continue
            seen_urls.add(key)
            publisher_url = str(getattr(item, "publisher_url", "") or "")
            source_url = publisher_url or url
            findings.append(
                {
                    "title": str(getattr(item, "title", "") or ""),
                    "url": url,
                    "snippet": str(getattr(item, "snippet", "") or ""),
                    "domain": domain_of(source_url),
                    "tier": classify_source(source_url),
                    "publisher": str(getattr(item, "publisher", "") or ""),
                    "publisher_url": publisher_url,
                    "subquery": subquery,
                    "source": str(getattr(item, "source", "") or ""),
                }
            )
    report.findings = _dedupe_findings(findings)

    # Fetch the best-ranked pages. Leave room in the budget for verification and
    # the model's first token; never spend the whole deep-research window here.
    elapsed = time.perf_counter() - started
    remaining = max(0.0, budget - elapsed - 1.0)
    if report.findings and remaining > 0.5:
        urls = [
            finding["url"]
            for finding in report.findings
            if finding.get("source") != "google_news"
        ][: LIVE_SETTINGS.deep_max_sources]
        if urls:
            try:
                report.pages = await asyncio.wait_for(
                    fetch_pages(urls, limit=LIVE_SETTINGS.deep_max_sources),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                log.warning("Deep-research page extraction timed out")
            except Exception as exc:
                log.warning("Deep-research page extraction failed: %s", exc)

    if report.source_count < 3:
        report.gaps.append("Fewer than three independent sources were retrieved.")
    if not report.pages:
        report.gaps.append("Full page extraction was unavailable; findings rely on snippets.")
    if not any(finding.get("tier") == TIER_OFFICIAL for finding in report.findings):
        report.gaps.append("No official source was found; prefer primary sources for decisions.")
    if not any(finding.get("tier") == TIER_ESTABLISHED for finding in report.findings):
        report.gaps.append("No established news or reference outlet was found.")

    report.elapsed_ms = round((time.perf_counter() - started) * 1000)
    return report
