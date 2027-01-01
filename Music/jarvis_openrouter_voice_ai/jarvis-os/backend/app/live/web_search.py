from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import httpx

from .config import LIVE_SETTINGS

log = logging.getLogger("jarvis.webintel.search")


@dataclass(slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    source: str
    timestamp: str | None = None
    publisher: str = ""
    publisher_url: str = ""


class SearchProvider:
    """Base class for search providers."""

    name: str = "base"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        raise NotImplementedError

    def _dedupe(self, results: list[SearchResult]) -> list[SearchResult]:
        seen = set()
        unique = []
        for r in results:
            key = r.url.lower().rstrip("/")
            if key not in seen:
                seen.add(key)
                unique.append(r)
        return unique


class SerperProvider(SearchProvider):
    """Serper.dev — 2,500 free queries/month, fast, structured results."""

    name = "serper"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.base_url = "https://google.serper.dev/search"
        self.shopping_url = "https://google.serper.dev/shopping"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        if not self.api_key:
            return []
        headers = {"X-API-KEY": self.api_key, "Content-Type": "application/json"}
        payload = {"q": query, "num": min(max_results, 10)}
        try:
            async with httpx.AsyncClient(timeout=LIVE_SETTINGS.search_timeout) as client:
                resp = await client.post(self.base_url, headers=headers, json=payload)
            if resp.status_code != 200:
                log.warning("Serper search failed: %s %s", resp.status_code, resp.text[:200])
                return []
            data = resp.json()
            results = []
            for item in data.get("organic", [])[:max_results]:
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("link", ""),
                        snippet=item.get("snippet", ""),
                        source="serper",
                        timestamp=item.get("date"),
                    )
                )
            return self._dedupe(results)
        except Exception as exc:
            log.warning("Serper search error: %s", exc)
            return []

    async def shopping(self, query: str, max_results: int) -> list[SearchResult]:
        """Shopping results with prices (Serper free tier includes shopping)."""
        if not self.api_key:
            return []
        headers = {"X-API-KEY": self.api_key, "Content-Type": "application/json"}
        payload = {"q": query, "num": min(max_results, 10)}
        try:
            async with httpx.AsyncClient(timeout=LIVE_SETTINGS.search_timeout) as client:
                resp = await client.post(self.shopping_url, headers=headers, json=payload)
            if resp.status_code != 200:
                log.warning("Serper shopping failed: %s", resp.status_code)
                return []
            data = resp.json()
            results = []
            for item in data.get("shopping", [])[:max_results]:
                price = item.get("price", "")
                source = item.get("source", "")
                snippet = " · ".join(part for part in (price, source) if part)
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("link", ""),
                        snippet=snippet or item.get("snippet", ""),
                        source="serper_shopping",
                    )
                )
            return self._dedupe(results)
        except Exception as exc:
            log.warning("Serper shopping error: %s", exc)
            return []


class BraveProvider(SearchProvider):
    """Brave Search API — 2,000 free queries/month."""

    name = "brave"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.base_url = "https://api.search.brave.com/res/v1/web/search"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        if not self.api_key:
            return []
        headers = {"Accept": "application/json", "X-Subscription-Token": self.api_key}
        params = {"q": query, "count": min(max_results, 20)}
        try:
            async with httpx.AsyncClient(timeout=LIVE_SETTINGS.search_timeout) as client:
                resp = await client.get(self.base_url, headers=headers, params=params)
            if resp.status_code != 200:
                log.warning("Brave search failed: %s %s", resp.status_code, resp.text[:200])
                return []
            data = resp.json()
            results = []
            for item in data.get("web", {}).get("results", [])[:max_results]:
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("url", ""),
                        snippet=item.get("description", ""),
                        source="brave",
                        timestamp=item.get("age"),
                    )
                )
            return self._dedupe(results)
        except Exception as exc:
            log.warning("Brave search error: %s", exc)
            return []


class DuckDuckGoProvider(SearchProvider):
    """Zero-key fallback: DuckDuckGo Lite HTML scrape (lighter, easier to parse)."""

    name = "duckduckgo"

    def __init__(self):
        self.base_url = "https://lite.duckduckgo.com/lite/"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        headers = {"User-Agent": LIVE_SETTINGS.user_agent}
        data = {"q": query}
        try:
            async with httpx.AsyncClient(timeout=LIVE_SETTINGS.search_timeout) as client:
                resp = await client.post(self.base_url, headers=headers, data=data)
            if resp.status_code != 200:
                return []
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(resp.text, "html.parser")
            results = []
            table = soup.find("table")
            if not table:
                return []
            rows = table.find_all("tr")
            i = 0
            while i < len(rows) - 1 and len(results) < max_results:
                row = rows[i]
                cells = row.find_all("td")
                if len(cells) >= 2:
                    link_tag = cells[1].find("a")
                    if link_tag and link_tag.get("href"):
                        title = link_tag.get_text(strip=True)
                        url = link_tag["href"]
                        if i + 1 < len(rows):
                            snippet_row = rows[i + 1]
                            snippet_cells = snippet_row.find_all("td")
                            snippet = (
                                snippet_cells[1].get_text(strip=True)
                                if len(snippet_cells) > 1
                                else ""
                            )
                        else:
                            snippet = ""
                        if title and url:
                            results.append(
                                SearchResult(
                                    title=title,
                                    url=url,
                                    snippet=snippet[:300],
                                    source="duckduckgo",
                                )
                            )
                i += 1
            return self._dedupe(results)
        except Exception as exc:
            log.warning("DuckDuckGo search error: %s", exc)
            return []


class GoogleNewsProvider(SearchProvider):
    """Zero-key fallback: Google News RSS for fresh headlines."""

    name = "google_news"

    def __init__(self):
        self.base_url = "https://news.google.com/rss/search"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        params = {"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
        resp = None
        last_error: Exception | None = None
        try:
            async with httpx.AsyncClient(timeout=LIVE_SETTINGS.search_timeout) as client:
                for attempt in range(2):
                    try:
                        resp = await client.get(self.base_url, params=params)
                        if resp.status_code in (429, 503) and attempt == 0:
                            # Google occasionally rate-limits parallel subqueries.
                            await asyncio.sleep(0.4)
                            continue
                        break
                    except Exception as exc:  # transient network reset / EOF
                        last_error = exc
                        if attempt == 0:
                            await asyncio.sleep(0.2)
                            continue
                        break
        except Exception as exc:
            last_error = exc
        if resp is None:
            log.warning("Google News search error: %s", last_error)
            return []
        try:
            if resp.status_code != 200:
                return []
            import xml.etree.ElementTree as ET

            root = ET.fromstring(resp.content)
            results = []
            for item in root.findall(".//item")[:max_results]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                desc = item.findtext("description", "")
                pub_date = item.findtext("pubDate", "")
                desc = re.sub(r"<[^>]+>", "", desc)
                source_el = item.find("source")
                publisher = (source_el.text or "").strip() if source_el is not None else ""
                publisher_url = source_el.get("url", "") if source_el is not None else ""
                results.append(
                    SearchResult(
                        title=title,
                        url=link,
                        snippet=desc[:300],
                        source="google_news",
                        timestamp=pub_date,
                        publisher=publisher,
                        publisher_url=publisher_url,
                    )
                )
            return self._dedupe(results)
        except Exception as exc:
            log.warning("Google News search error: %s", exc)
            return []


def build_search_providers() -> list[SearchProvider]:
    """Build the search provider chain in priority order."""
    providers: list[SearchProvider] = []
    if LIVE_SETTINGS.serper_api_key:
        providers.append(SerperProvider(LIVE_SETTINGS.serper_api_key))
    if LIVE_SETTINGS.brave_api_key:
        providers.append(BraveProvider(LIVE_SETTINGS.brave_api_key))
    # Zero-key fallbacks. Google News is the reliable one from most networks;
    # DuckDuckGo is kept as a general-web fallback when its endpoint responds.
    providers.append(GoogleNewsProvider())
    providers.append(DuckDuckGoProvider())
    return providers


async def search_web(
    query: str,
    max_results: int | None = None,
    category: str = "general",
    timeout: float | None = None,
) -> list[SearchResult]:
    """
    Search the web using the provider chain.

    Tries providers in order until we get results or exhaust the chain.
    Paid providers get the full timeout; zero-key fallbacks get 0.8s to stay fast.
    """
    if max_results is None:
        max_results = LIVE_SETTINGS.max_search_results

    providers = build_search_providers()
    if not providers:
        return []

    budget = timeout if timeout is not None else LIVE_SETTINGS.search_timeout
    deadline = time.perf_counter() + max(0.1, budget)
    all_results: list[SearchResult] = []
    for i, provider in enumerate(providers):
        remaining = deadline - time.perf_counter()
        if remaining < 0.35:
            break
        is_paid = provider.name in ("serper", "brave")
        if is_paid:
            provider_timeout = remaining
        elif provider.name == "google_news":
            # The RSS endpoint is reliable but occasionally takes ~1.5-2.2s from
            # India. It is the main zero-key fallback for news, so give it room
            # without letting it consume the whole standard budget.
            provider_timeout = min(2.5, remaining)
        else:
            # A short fallback is pointless once the budget is nearly gone, and
            # cancelling a hung DuckDuckGo connect can itself overrun the budget.
            if remaining < 0.9:
                break
            provider_timeout = min(0.8, remaining)

        try:
            results = await asyncio.wait_for(
                provider.search(query, max_results),
                timeout=provider_timeout,
            )
            if results:
                all_results.extend(results)
                if len(all_results) >= max_results:
                    break
        except asyncio.TimeoutError:
            log.warning("Search provider %s timed out after %.1fs", provider.name, provider_timeout)
        except Exception as exc:
            log.warning("Search provider %s error: %s", provider.name, exc)

    return providers[0]._dedupe(all_results)[:max_results]


async def search_site(query: str, domain: str, max_results: int | None = None) -> list[SearchResult]:
    """Search restricted to one site (official-source preference)."""
    return await search_web(f"{query} site:{domain}", max_results)


async def search_products(
    query: str,
    max_results: int | None = None,
    timeout: float | None = None,
) -> list[SearchResult]:
    """Product search with prices when Serper shopping is available."""
    if max_results is None:
        max_results = LIVE_SETTINGS.max_search_results
    if LIVE_SETTINGS.serper_api_key:
        provider = SerperProvider(LIVE_SETTINGS.serper_api_key)
        try:
            results = await asyncio.wait_for(
                provider.shopping(query, max_results),
                timeout=timeout or LIVE_SETTINGS.search_timeout,
            )
            if results:
                return results
        except Exception as exc:
            log.debug("Shopping search failed: %s", exc)
    return await search_web(f"{query} price India", max_results, timeout=timeout)
