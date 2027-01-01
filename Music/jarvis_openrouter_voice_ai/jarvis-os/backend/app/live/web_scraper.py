from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from .config import LIVE_SETTINGS

log = logging.getLogger("jarvis.webintel.scraper")


@dataclass(slots=True)
class FetchedPage:
    url: str
    title: str
    text: str
    domain: str
    word_count: int
    fetch_ms: int
    retrieved_at: str = ""
    structured: dict = field(default_factory=dict)


# Private IP ranges to block (SSRF protection)
_PRIVATE_IP_PATTERNS = [
    re.compile(r"^127\."),
    re.compile(r"^10\."),
    re.compile(r"^172\.(1[6-9]|2[0-9]|3[0-1])\."),
    re.compile(r"^192\.168\."),
    re.compile(r"^169\.254\."),
    re.compile(r"^::1$"),
    re.compile(r"^fe80::"),
    re.compile(r"^fd"),  # ULA
]


def _is_private_ip(host: str) -> bool:
    """Check if a hostname resolves to a private IP."""
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = info[4][0]
            for pattern in _PRIVATE_IP_PATTERNS:
                if pattern.match(ip):
                    return True
    except Exception:
        pass
    return False


def _validate_url(url: str) -> bool:
    """Validate URL is safe to fetch (no private IPs, no localhost, etc.)."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.hostname or ""
        if not host:
            return False
        if host.lower() in ("localhost", "localhost.localdomain"):
            return False
        if _is_private_ip(host):
            return False
        return True
    except Exception:
        return False


# robots.txt cache: host -> (expires_at, parser | None)
_robots_cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}
# One lock per host so parallel page fetches share a single robots.txt request.
_robots_locks: dict[str, asyncio.Lock] = {}


async def _allowed_by_robots(url: str) -> bool:
    """Respect robots.txt for public pages. Cached per host."""
    if not LIVE_SETTINGS.robots_enabled:
        return True
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    lock = _robots_locks.setdefault(host, asyncio.Lock())
    async with lock:
        now = time.time()
        cached = _robots_cache.get(host)
        if cached and now < cached[0]:
            parser = cached[1]
        else:
            parser = None
            try:
                async with httpx.AsyncClient(timeout=1.5, follow_redirects=True) as client:
                    resp = await client.get(
                        f"{parsed.scheme}://{parsed.netloc}/robots.txt",
                        headers={"User-Agent": LIVE_SETTINGS.user_agent},
                    )
                if resp.status_code == 200 and "text" in resp.headers.get("content-type", "text/plain"):
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(resp.text.splitlines())
            except Exception as exc:
                log.debug("robots.txt unavailable for %s: %s", host, exc)
            _robots_cache[host] = (now + LIVE_SETTINGS.robots_cache_ttl, parser)
    if parser is None:
        return True
    try:
        return parser.can_fetch(LIVE_SETTINGS.user_agent, url)
    except Exception:
        return True


async def _fetch_html_playwright(url: str) -> str | None:
    """Optional JS rendering. Disabled by default; lazy-imports Playwright."""
    if not LIVE_SETTINGS.playwright_enabled:
        return None
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.debug("Playwright is not installed")
        return None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page(user_agent=LIVE_SETTINGS.user_agent)
                await page.goto(
                    url,
                    timeout=int(max(3.0, LIVE_SETTINGS.fetch_timeout * 1000)),
                    wait_until="domcontentloaded",
                )
                return await page.content()
            finally:
                await browser.close()
    except Exception as exc:
        log.debug("Playwright fetch failed for %s: %s", url, exc)
        return None


async def _fetch_html(url: str) -> tuple[str, int] | None:
    """Fetch raw HTML with size and redirect limits, one retry on failure."""
    if not _validate_url(url):
        log.warning("Blocked unsafe URL: %s", url)
        return None
    if not await _allowed_by_robots(url):
        log.info("robots.txt disallows %s", url)
        return None

    headers = {
        "User-Agent": LIVE_SETTINGS.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    }
    limits = httpx.Limits(max_connections=2, max_keepalive_connections=0)
    timeout = httpx.Timeout(LIVE_SETTINGS.fetch_timeout, connect=3.0)

    attempts = max(1, 1 + LIVE_SETTINGS.fetch_retries)
    for attempt in range(attempts):
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                limits=limits,
                follow_redirects=True,
                max_redirects=3,
            ) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return None
            content_type = resp.headers.get("content-type", "").lower()
            if content_type and not any(
                allowed in content_type
                for allowed in ("text/html", "application/xhtml", "text/plain", "application/xml")
            ):
                return None
            content = resp.content
            if len(content) > LIVE_SETTINGS.fetch_max_bytes:
                content = content[: LIVE_SETTINGS.fetch_max_bytes]
            return content.decode("utf-8", errors="replace"), len(content)
        except Exception as exc:
            if attempt + 1 < attempts:
                await asyncio.sleep(0.15)
                continue
            log.debug("Fetch failed for %s: %s", url, exc)
            return None
    return None


def _extract_text(html: str) -> tuple[str, str]:
    """Extract main content text and title (trafilatura, BeautifulSoup fallback)."""
    title = ""
    text = ""
    try:
        import trafilatura

        extracted = trafilatura.extract(
            html,
            include_comments=False,
            include_tables=True,
            no_fallback=False,
        )
        if extracted:
            text = extracted.strip()
            metadata = trafilatura.extract_metadata(html)
            if metadata and metadata.title:
                title = metadata.title.strip()
    except Exception:
        pass
    if not text:
        try:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(
                ["script", "style", "nav", "footer", "header", "aside", "noscript", "iframe"]
            ):
                tag.decompose()
            main = soup.find("main") or soup.find("article") or soup.find(role="main") or soup.body
            if main:
                text = main.get_text(separator="\n", strip=True)
            else:
                text = soup.get_text(separator="\n", strip=True)
            title_tag = soup.find("title")
            if title_tag:
                title = title_tag.get_text(strip=True)
        except Exception:
            pass
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return title, text.strip()


def _extract_jsonld(html: str) -> dict:
    """Pull product/article structured data from JSON-LD blocks."""
    if not LIVE_SETTINGS.jsonld_enabled:
        return {}
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for script in soup.find_all("script", type="application/ld+json"):
            raw = script.string or script.get_text()
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except Exception:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("@type", ""))
                if kind in ("Product", "Offer", "AggregateOffer", "Article", "NewsArticle", "BlogPosting"):
                    return item
    except Exception:
        pass
    return {}


def _structured_summary(item: dict) -> dict:
    """Flatten the useful parts of a JSON-LD item."""
    summary: dict = {}
    if not item:
        return summary
    if item.get("name"):
        summary["name"] = str(item["name"])[:200]
    if item.get("headline"):
        summary["headline"] = str(item["headline"])[:200]
    if item.get("datePublished"):
        summary["date_published"] = str(item["datePublished"])[:40]
    offers = item.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict):
        if offers.get("price") is not None:
            summary["price"] = str(offers.get("price"))
        if offers.get("priceCurrency"):
            summary["currency"] = str(offers.get("priceCurrency"))
        if offers.get("availability"):
            summary["availability"] = str(offers.get("availability")).rsplit("/", 1)[-1]
    return summary


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def fetch_page(url: str) -> FetchedPage | None:
    """Fetch and extract a single page."""
    started = time.perf_counter()
    result = await _fetch_html(url)
    if not result:
        return None
    html, _byte_count = result
    title, text = _extract_text(html)
    # JS-rendered pages often yield almost nothing from static HTML.
    if len(text) < 200 and LIVE_SETTINGS.playwright_enabled:
        rendered = await _fetch_html_playwright(url)
        if rendered:
            title2, text2 = _extract_text(rendered)
            if len(text2) > len(text):
                html, title, text = rendered, title2 or title, text2
    if not text or len(text) < 100:
        return None
    domain = urlparse(url).netloc.lower().replace("www.", "")
    elapsed = round((time.perf_counter() - started) * 1000)
    structured = _structured_summary(_extract_jsonld(html))
    return FetchedPage(
        url=url,
        title=title or domain,
        text=text[:6000],
        domain=domain,
        word_count=len(text.split()),
        fetch_ms=elapsed,
        retrieved_at=_now_iso(),
        structured=structured,
    )


async def fetch_pages(urls: list[str], limit: int | None = None) -> list[FetchedPage]:
    """Fetch multiple pages in parallel with a hard cap."""
    if not urls:
        return []
    cap = limit if limit is not None else LIVE_SETTINGS.max_pages_to_fetch
    semaphore = asyncio.Semaphore(LIVE_SETTINGS.max_parallel_pages)

    async def _fetch_one(url: str) -> FetchedPage | None:
        async with semaphore:
            return await fetch_page(url)

    tasks = [_fetch_one(u) for u in urls[:cap]]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    pages = []
    for r in results:
        if isinstance(r, FetchedPage):
            pages.append(r)
        elif isinstance(r, Exception):
            log.debug("Fetch task error: %s", r)
    return pages
