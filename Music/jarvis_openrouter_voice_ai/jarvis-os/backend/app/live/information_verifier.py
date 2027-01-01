from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterable, Sequence
from urllib.parse import urlparse

from .config import LIVE_SETTINGS

log = logging.getLogger("jarvis.webintel.verify")

# ---------------------------------------------------------------------------
# Source tiers
# ---------------------------------------------------------------------------

OFFICIAL_DOMAINS = {
    "gov.in",
    "nic.in",
    "rbi.org.in",
    "sebi.gov.in",
    "nseindia.com",
    "bseindia.com",
    "pib.gov.in",
    "who.int",
    "worldbank.org",
    "imf.org",
    "un.org",
    "europa.eu",
    "arxiv.org",
    "nasa.gov",
    "isro.gov.in",
}

ESTABLISHED_DOMAINS = {
    "reuters.com",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "thehindu.com",
    "indianexpress.com",
    "economictimes.indiatimes.com",
    "livemint.com",
    "moneycontrol.com",
    "business-standard.com",
    "ndtv.com",
    "timesofindia.indiatimes.com",
    "goodreturns.in",
    "yahoo.com",
    "finance.yahoo.com",
    "coingecko.com",
    "open-meteo.com",
    "frankfurter.dev",
    "frankfurter.app",
    "wikipedia.org",
    "bloomberg.com",
    "cnbc.com",
    "ft.com",
    "wsj.com",
    "nature.com",
    "science.org",
    "ieee.org",
    "techcrunch.com",
    "theverge.com",
    "arstechnica.com",
    "electrek.co",
    "insideevs.com",
    "techxplore.com",
    # International outlets and research organizations commonly surfaced by
    # Google News. Suffix matching also covers country subdomains.
    "weforum.org",
    "hbs.edu",
    "businessinsider.com",
    "businessinsider.in",
    "forbes.com",
    "cnn.com",
    "nytimes.com",
    "washingtonpost.com",
    "theguardian.com",
    "aljazeera.com",
    "indiatoday.in",
    "hindustantimes.com",
    "firstpost.com",
    "thewire.in",
    "scroll.in",
    "marketwatch.com",
    "investopedia.com",
    "axios.com",
    "politico.com",
    "pewresearch.org",
    "ourworldindata.org",
    "brookings.edu",
    "rand.org",
    "mckinsey.com",
    "gartner.com",
    "statista.com",
}

TIER_OFFICIAL = "official"
TIER_ESTABLISHED = "established"
TIER_UNKNOWN = "unknown"


def domain_of(url: str | None) -> str:
    """Return a bare domain (no ``www.``) for a URL."""
    if not url:
        return ""
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def classify_source(url: str | None) -> str:
    """Classify a source URL as official, established, or unknown.

    Matching is suffix based so ``finance.yahoo.com`` and ``in.finance.yahoo.com``
    both count as Yahoo, and every ``*.gov.in`` host counts as official.
    """
    host = domain_of(url)
    if not host:
        return TIER_UNKNOWN
    for official in OFFICIAL_DOMAINS:
        if host == official or host.endswith("." + official):
            return TIER_OFFICIAL
    for established in ESTABLISHED_DOMAINS:
        if host == established or host.endswith("." + established):
            return TIER_ESTABLISHED
    return TIER_UNKNOWN


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VerificationReport:
    """Compact, honest summary of how well a live answer is supported."""

    source_count: int = 0
    domains: list[str] = field(default_factory=list)
    official_sources: list[str] = field(default_factory=list)
    established_sources: list[str] = field(default_factory=list)
    numeric_checks: list[dict[str, Any]] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    freshness: str = "unknown"  # live | recent | dated | stale | unknown
    content_freshness: str = "unknown"
    content_at: str = ""
    retrieved_at: str = ""
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_count": self.source_count,
            "domains": self.domains,
            "official_sources": self.official_sources,
            "established_sources": self.established_sources,
            "numeric_checks": self.numeric_checks,
            "contradictions": self.contradictions,
            "notes": self.notes,
            "freshness": self.freshness,
            "content_freshness": self.content_freshness,
            "content_at": self.content_at,
            "retrieved_at": self.retrieved_at,
            "confidence": round(self.confidence, 2),
        }

    def summary(self) -> str:
        """One short paragraph suitable for the model prompt."""
        parts = [f"{self.source_count} independent source(s)"]
        if self.official_sources:
            parts.append(f"official: {', '.join(self.official_sources[:3])}")
        if self.established_sources:
            parts.append(f"established: {', '.join(self.established_sources[:3])}")
        if self.retrieved_at:
            parts.append(f"retrieved {self.retrieved_at}")
        parts.append(f"freshness: {self.freshness}")
        agreed = [c["metric"] for c in self.numeric_checks if c.get("agreement") is True]
        if agreed:
            parts.append(f"numbers cross-checked: {', '.join(agreed[:4])}")
        if self.contradictions:
            parts.append("CONFLICT: " + "; ".join(self.contradictions[:2]))
        if self.notes:
            parts.append("; ".join(self.notes[:3]))
        return ". ".join(parts) + "."


# ---------------------------------------------------------------------------
# Metric extraction
# ---------------------------------------------------------------------------

_GOLD_RE = re.compile(r"\b(24|22|18)K:\s*₹\s*([\d,]+(?:\.\d+)?)")
_SILVER_RE = re.compile(r"₹\s*([\d,]+(?:\.\d+)?)\s*per gram", re.IGNORECASE)
_FUEL_RE = re.compile(r"\b(Petrol|Diesel|CNG|LPG):\s*₹\s*([\d.]+)", re.IGNORECASE)
_CRYPTO_USD_RE = re.compile(r"Price:\s*\$([\d,.]+)")
_CRYPTO_INR_RE = re.compile(r"Price \(INR\):\s*₹([\d,.]+)")
_FX_RE = re.compile(r"1\s+([A-Z]{3})\s*=\s*([\d.]+)\s+([A-Z]{3})")
_STOCK_RE = re.compile(r"Price:\s*([\d,.]+)\s+([A-Z]{2,4})\b")
_TEMP_RE = re.compile(r"Temperature:\s*(-?[\d.]+)\s*°C")


def _to_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _location_scope(title: str) -> str:
    """Extract the trailing location from titles like 'Fuel prices in Delhi'."""
    match = re.search(r"\bin\s+([A-Za-z][A-Za-z .'-]{1,40})$", title)
    if not match:
        return ""
    return match.group(1).strip().lower().replace(" ", "_")


def _metric_values(specialists: Sequence[Any]) -> dict[str, list[dict[str, Any]]]:
    """Extract labelled numbers from specialist result text.

    Only metrics with an explicit label are compared. This deliberately avoids
    comparing a 24K gold rate with a 22K rate, or a per-gram price with a
    per-kilogram price, which would create false contradictions. City-scoped
    metrics keep Delhi and Mumbai fuel prices from being compared.
    """
    metrics: dict[str, list[dict[str, Any]]] = {}

    def add(metric: str, value: float | None, source: str, title: str) -> None:
        if value is None:
            return
        metrics.setdefault(metric, []).append(
            {"value": value, "source": source, "title": title}
        )

    for item in specialists:
        text = str(getattr(item, "text", "") or "")
        source = str(getattr(item, "source", "") or "unknown")
        title = str(getattr(item, "title", "") or "")
        scope = _location_scope(title)
        suffix = f"@{scope}" if scope else ""

        for karat, raw in _GOLD_RE.findall(text):
            add(f"gold_{karat}k_per_gram{suffix}", _to_float(raw), source, title)
        for raw in _SILVER_RE.findall(text):
            # Only the first per-gram value is the headline silver rate.
            if "silver" in text.lower():
                add(f"silver_per_gram{suffix}", _to_float(raw), source, title)
                break
        for fuel, raw in _FUEL_RE.findall(text):
            add(f"fuel_{fuel.lower()}_per_litre{suffix}", _to_float(raw), source, title)
        for raw in _CRYPTO_USD_RE.findall(text):
            add("crypto_usd", _to_float(raw), source, title)
            break
        for raw in _CRYPTO_INR_RE.findall(text):
            add("crypto_inr", _to_float(raw), source, title)
            break
        for base, raw, quote in _FX_RE.findall(text):
            add(f"fx_{base}_{quote}", _to_float(raw), source, title)
        stock_symbol = re.search(r"\(([A-Z0-9.&-]{1,15})\)", text)
        stock_scope = f"@{stock_symbol.group(1).lower()}" if stock_symbol else ""
        for raw, currency in _STOCK_RE.findall(text):
            add(f"stock_price_{currency}{stock_scope}", _to_float(raw), source, title)
        for raw in _TEMP_RE.findall(text):
            add(f"weather_temperature_c{suffix}", _to_float(raw), source, title)
    return metrics


def _number_variants(value: float) -> list[str]:
    """Format a number the way public pages commonly print it."""
    variants = set()
    if value == int(value):
        whole = int(value)
        variants.add(f"{whole}")
        variants.add(f"{whole:,}")
    else:
        variants.add(f"{value:g}")
        variants.add(f"{value:.2f}")
        variants.add(f"{value:,.2f}")
    return [v for v in variants if v]


def _corroborating_domains(
    value: float,
    external_texts: Iterable[tuple[str, str]],
    exclude_domain: str,
) -> list[str]:
    """Find independent pages that print the same number."""
    variants = _number_variants(value)
    found: list[str] = []
    for domain, text in external_texts:
        if not domain or domain == exclude_domain:
            continue
        if any(v in text for v in variants):
            if domain not in found:
                found.append(domain)
    return found


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def _parse_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return None
        # ISO 8601 (including a trailing Z)
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            # RFC 822, used by RSS feeds
            try:
                dt = parsedate_to_datetime(text)
            except (TypeError, ValueError):
                # Plain date
                try:
                    dt = datetime.strptime(text[:10], "%Y-%m-%d")
                except ValueError:
                    return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _freshness_of(age: timedelta | None) -> str:
    if age is None:
        return "unknown"
    seconds = max(0.0, age.total_seconds())
    if seconds <= 15 * 60:
        return "live"
    if seconds <= 24 * 3600:
        return "recent"
    if seconds <= 7 * 24 * 3600:
        return "dated"
    return "stale"


def freshness_for(timestamp: Any, now: datetime | None = None) -> str:
    """Public helper: label how fresh a timestamp is right now."""
    now = now or datetime.now(timezone.utc)
    parsed = _parse_time(timestamp)
    return _freshness_of(now - parsed) if parsed else "unknown"


def refresh_freshness(
    report: VerificationReport | None,
    now: datetime | None = None,
) -> None:
    """Recompute age labels when a cached report is returned.

    Without this, a context cached for six hours would still tell the model it
    was retrieved "live". The original retrieval timestamp is preserved.
    """
    if report is None:
        return
    now = now or datetime.now(timezone.utc)
    report.freshness = freshness_for(report.retrieved_at, now)
    if report.content_at:
        report.content_freshness = freshness_for(report.content_at, now)


def _newest_time(values: Iterable[Any]) -> datetime | None:
    newest: datetime | None = None
    for value in values:
        parsed = _parse_time(value)
        if parsed and (newest is None or parsed > newest):
            newest = parsed
    return newest


# ---------------------------------------------------------------------------
# Main verifier
# ---------------------------------------------------------------------------


def verify_results(
    *,
    specialist_results: Sequence[Any] = (),
    search_results: Sequence[Any] = (),
    fetched_pages: Sequence[Any] = (),
    category: str = "general",
    now: datetime | None = None,
) -> VerificationReport:
    """Build a verification report from retrieved sources.

    The report never upgrades an unsupported claim to "verified". A number is
    marked as agreed only when a second independent source prints the same
    value within the configured tolerance, or when two specialist sources
    report the same labelled metric.
    """
    now = now or datetime.now(timezone.utc)
    report = VerificationReport(retrieved_at=now.isoformat(timespec="seconds"))

    domains: list[str] = []
    official: list[str] = []
    established: list[str] = []
    retrieved_times: list[Any] = []
    content_times: list[Any] = []

    def add_source(url: str | None, retrieved_at: Any = None, timestamp: Any = None) -> None:
        domain = domain_of(url)
        if domain and domain not in domains:
            domains.append(domain)
            tier = classify_source(url)
            if tier == TIER_OFFICIAL and domain not in official:
                official.append(domain)
            elif tier == TIER_ESTABLISHED and domain not in established:
                established.append(domain)
        if retrieved_at:
            retrieved_times.append(retrieved_at)
        if timestamp:
            content_times.append(timestamp)

    for item in specialist_results:
        add_source(
            getattr(item, "url", None),
            getattr(item, "retrieved_at", None),
            getattr(item, "timestamp", None),
        )
    for item in search_results:
        # Google News exposes the publisher's homepage separately from its
        # redirect link. Prefer the publisher domain for attribution and tier.
        source_url = getattr(item, "publisher_url", "") or getattr(item, "url", None)
        add_source(source_url, None, getattr(item, "timestamp", None))
    for page in fetched_pages:
        add_source(getattr(page, "url", None), getattr(page, "retrieved_at", None))

    # Search results were retrieved now, even when the result has no page fetch.
    if search_results:
        retrieved_times.append(now.isoformat(timespec="seconds"))

    report.domains = domains
    report.official_sources = official
    report.established_sources = established
    report.source_count = len(domains)

    # Freshness of the retrieval itself, and of dated news content.
    newest_retrieval = _newest_time(retrieved_times)
    report.freshness = _freshness_of(now - newest_retrieval) if newest_retrieval else "unknown"
    newest_content = _newest_time(content_times)
    report.content_freshness = (
        _freshness_of(now - newest_content) if newest_content else "unknown"
    )
    report.content_at = (
        newest_content.isoformat(timespec="seconds") if newest_content else ""
    )

    # Numeric checks.
    metrics = _metric_values(specialist_results)
    external_texts: list[tuple[str, str]] = []
    for page in fetched_pages:
        external_texts.append(
            (domain_of(getattr(page, "url", None)), str(getattr(page, "text", "") or ""))
        )
    for item in search_results:
        external_texts.append(
            (domain_of(getattr(item, "url", None)), str(getattr(item, "snippet", "") or ""))
        )

    tolerance = (
        LIVE_SETTINGS.verify_fx_tolerance
        if category == "fx"
        else LIVE_SETTINGS.verify_price_tolerance
    )
    source_domains: dict[str, str] = {
        str(getattr(item, "source", "") or "unknown"): domain_of(
            getattr(item, "url", None)
        )
        for item in specialist_results
    }

    for metric, values in metrics.items():
        # Deduplicate identical source/value pairs (some APIs repeat a field).
        unique: list[dict[str, Any]] = []
        seen: set[tuple[str, float]] = set()
        for entry in values:
            key = (entry["source"], entry["value"])
            if key not in seen:
                seen.add(key)
                unique.append(entry)
        if not unique:
            continue

        agreement: bool | None = None
        corroborated: list[str] = []
        if len(unique) >= 2:
            low = min(entry["value"] for entry in unique)
            high = max(entry["value"] for entry in unique)
            agreement = (high - low) <= abs(low) * tolerance
            if not agreement:
                rendered = ", ".join(
                    f"{entry['source']} {entry['value']:g}" for entry in unique[:3]
                )
                report.contradictions.append(f"{metric} differs between sources ({rendered})")
        else:
            entry = unique[0]
            corroborated = _corroborating_domains(
                entry["value"],
                external_texts,
                source_domains.get(entry["source"], ""),
            )
            agreement = True if corroborated else None
            if corroborated:
                report.notes.append(
                    f"{metric} cross-checked on {', '.join(corroborated[:2])}"
                )

        report.numeric_checks.append(
            {
                "metric": metric,
                "values": [
                    {"source": entry["source"], "value": entry["value"]}
                    for entry in unique
                ],
                "agreement": agreement,
                "tolerance": tolerance,
                "corroborated_by": corroborated,
            }
        )

    # Confidence is a transparent heuristic, not a probability claim.
    confidence = 0.35
    confidence += min(0.3, 0.1 * report.source_count)
    if official:
        confidence += 0.15
    if established:
        confidence += 0.1
    if report.freshness in ("live", "recent"):
        confidence += 0.1
    if any(check.get("agreement") is True for check in report.numeric_checks):
        confidence += 0.1
    if report.contradictions:
        confidence -= 0.2
    if report.source_count == 0:
        confidence = 0.05
    report.confidence = max(0.05, min(0.99, confidence))

    if report.source_count == 0:
        report.notes.append("No independent sources were retrieved")
    elif report.source_count == 1:
        report.notes.append("Only one independent source; treat as provisional")
    if category in ("gold", "fuel", "stock", "crypto", "fx") and report.freshness not in (
        "live",
        "recent",
    ):
        report.notes.append("Price data is cached; confirm before acting on it")

    return report
