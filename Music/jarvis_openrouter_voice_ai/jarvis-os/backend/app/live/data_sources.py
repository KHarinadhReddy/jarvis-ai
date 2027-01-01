from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote_plus

import httpx

from .config import LIVE_SETTINGS
from .web_scraper import fetch_page

log = logging.getLogger("jarvis.webintel.sources")


@dataclass(slots=True)
class SpecialistResult:
    source: str
    title: str
    text: str
    url: str
    confidence: float = 1.0
    timestamp: str | None = None
    retrieved_at: str = ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_amount(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


async def _safe_get(url: str, params: dict | None = None, headers: dict | None = None) -> dict | None:
    """Safe JSON GET with timeout and error handling."""
    h = {"User-Agent": LIVE_SETTINGS.user_agent}
    if headers:
        h.update(headers)
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
            resp = await client.get(url, params=params, headers=h)
        if resp.status_code == 200:
            return resp.json()
    except Exception as exc:
        log.debug("Source request failed: %s - %s", url, exc)
    return None


# ---------------------------------------------------------------- weather
async def get_weather(city: str) -> SpecialistResult | None:
    """Open-Meteo — free, no key, global weather."""
    if not LIVE_SETTINGS.specialist_weather:
        return None
    geo_url = "https://geocoding-api.open-meteo.com/v1/search"
    geo_data = await _safe_get(geo_url, {"name": city, "count": 1, "language": "en", "format": "json"})
    if not geo_data or not geo_data.get("results"):
        return None
    loc = geo_data["results"][0]
    lat, lon = loc["latitude"], loc["longitude"]
    name = f"{loc['name']}, {loc.get('country', '')}"

    weather_url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
        "hourly": "temperature_2m,weather_code,precipitation_probability",
        "forecast_hours": 12,
        "timezone": "auto",
    }
    data = await _safe_get(weather_url, params)
    if not data or "current" not in data:
        return None

    current = data["current"]
    temp = current.get("temperature_2m")
    feels = current.get("apparent_temperature")
    humidity = current.get("relative_humidity_2m")
    wind = current.get("wind_speed_10m")
    code = current.get("weather_code")

    weather_codes = {
        0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
        45: "fog", 48: "depositing rime fog",
        51: "light drizzle", 53: "moderate drizzle", 55: "dense drizzle",
        56: "light freezing drizzle", 57: "dense freezing drizzle",
        61: "slight rain", 63: "moderate rain", 65: "heavy rain",
        66: "light freezing rain", 67: "heavy freezing rain",
        71: "slight snow", 73: "moderate snow", 75: "heavy snow",
        77: "snow grains",
        80: "slight rain showers", 81: "moderate rain showers", 82: "violent rain showers",
        85: "slight snow showers", 86: "heavy snow showers",
        95: "thunderstorm", 96: "thunderstorm with slight hail", 99: "thunderstorm with heavy hail",
    }
    desc = weather_codes.get(code, "unknown")

    lines = [
        f"Weather in {name} (as of {current.get('time', 'now')}):",
        f"  Temperature: {temp}°C (feels like {feels}°C)",
        f"  Condition: {desc}",
        f"  Humidity: {humidity}%",
        f"  Wind: {wind} km/h",
    ]
    hourly = data.get("hourly", {})
    if hourly.get("temperature_2m"):
        lines.append("\nNext hours:")
        for i in range(min(6, len(hourly["temperature_2m"]))):
            t = hourly["time"][i]
            temp_h = hourly["temperature_2m"][i]
            precip = hourly.get("precipitation_probability", [0])[i]
            code_h = hourly.get("weather_code", [0])[i]
            lines.append(f"  {t[-5:]}: {temp_h}°C, {weather_codes.get(code_h, '?')}, rain {precip}%")

    return SpecialistResult(
        source="open-meteo",
        title=f"Weather for {name}",
        text="\n".join(lines),
        url=f"https://open-meteo.com/en/docs#latitude={lat}&longitude={lon}",
        confidence=0.95,
        timestamp=current.get("time"),
        retrieved_at=_now_iso(),
    )


# ---------------------------------------------------------------- crypto
async def get_crypto(symbol: str) -> SpecialistResult | None:
    """CoinGecko — free, no key, crypto prices."""
    if not LIVE_SETTINGS.specialist_crypto:
        return None
    symbol_map = {
        "btc": "bitcoin", "bitcoin": "bitcoin",
        "eth": "ethereum", "ethereum": "ethereum",
        "sol": "solana", "solana": "solana",
        "ada": "cardano", "cardano": "cardano",
        "doge": "dogecoin", "dogecoin": "dogecoin",
        "xrp": "ripple", "ripple": "ripple",
        "dot": "polkadot", "polkadot": "polkadot",
        "avax": "avalanche-2", "avalanche": "avalanche-2",
        "matic": "polygon", "polygon": "polygon",
        "link": "chainlink", "chainlink": "chainlink",
        "uni": "uniswap", "uniswap": "uniswap",
    }
    cg_id = symbol_map.get(symbol.lower(), symbol.lower())
    url = f"https://api.coingecko.com/api/v3/coins/{cg_id}"
    params = {
        "localization": "false",
        "tickers": "false",
        "market_data": "true",
        "community_data": "false",
        "developer_data": "false",
    }
    data = await _safe_get(url, params)
    if not data or "market_data" not in data:
        return None
    md = data["market_data"]
    price_usd = md.get("current_price", {}).get("usd")
    price_inr = md.get("current_price", {}).get("inr")
    change_24h = md.get("price_change_percentage_24h")
    market_cap = md.get("market_cap", {}).get("usd")
    volume = md.get("total_volume", {}).get("usd")

    lines = [
        f"{data.get('name', cg_id)} ({data.get('symbol', '').upper()})",
        f"  Price: ${price_usd:,.4f}" if price_usd else "  Price: unavailable",
        f"  Price (INR): ₹{price_inr:,.0f}" if price_inr else "",
        f"  24h change: {change_24h:+.2f}%" if change_24h else "  24h change: unavailable",
        f"  Market cap: ${market_cap:,.0f}" if market_cap else "",
        f"  24h volume: ${volume:,.0f}" if volume else "",
    ]
    return SpecialistResult(
        source="coingecko",
        title=f"Crypto price: {data.get('name', cg_id)}",
        text="\n".join(filter(None, lines)),
        url=f"https://www.coingecko.com/en/coins/{cg_id}",
        confidence=0.9,
        timestamp=data.get("last_updated"),
        retrieved_at=_now_iso(),
    )


# ---------------------------------------------------------------- FX
async def get_fx(base: str, target: str) -> SpecialistResult | None:
    """Frankfurter — free, no key, FX rates."""
    if not LIVE_SETTINGS.specialist_fx:
        return None
    url = "https://api.frankfurter.dev/v1/latest"
    params = {"from": base.upper(), "to": target.upper()}
    data = await _safe_get(url, params)
    if not data or "rates" not in data:
        return None
    rate = data["rates"].get(target.upper())
    if rate is None:
        return None
    lines = [
        f"Exchange rate (as of {data.get('date', 'now')}):",
        f"  1 {base.upper()} = {rate:.6f} {target.upper()}",
    ]
    return SpecialistResult(
        source="frankfurter",
        title=f"FX rate: {base.upper()} → {target.upper()}",
        text="\n".join(lines),
        url="https://api.frankfurter.dev",
        confidence=0.95,
        timestamp=data.get("date"),
        retrieved_at=_now_iso(),
    )


# ---------------------------------------------------------------- Wikipedia
async def get_wikipedia(query: str) -> SpecialistResult | None:
    """Wikipedia REST API — free, no key, facts."""
    if not LIVE_SETTINGS.specialist_wikipedia:
        return None
    search_url = "https://en.wikipedia.org/w/api.php"
    search_params = {
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": 1,
        "format": "json",
    }
    search_data = await _safe_get(search_url, search_params)
    if not search_data or not search_data.get("query", {}).get("search"):
        return None
    page_title = search_data["query"]["search"][0]["title"]

    extract_url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote_plus(page_title)
    extract_data = await _safe_get(extract_url)
    if not extract_data or not extract_data.get("extract"):
        return None

    return SpecialistResult(
        source="wikipedia",
        title=extract_data.get("title", page_title),
        text=extract_data["extract"][:2000],
        url=extract_data.get("content_urls", {}).get("desktop", {}).get(
            "page", f"https://en.wikipedia.org/wiki/{quote_plus(page_title)}"
        ),
        confidence=0.85,
        timestamp=extract_data.get("timestamp"),
        retrieved_at=_now_iso(),
    )


# ---------------------------------------------------------------- gold / silver
_GOLD_HISTORY_RE = re.compile(
    r"([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})\s*₹\s*([\d,]+)\s*\(([+-]?\d+)\)\s*₹\s*([\d,]+)"
)
_GOLD_PER_GRAM_RE = re.compile(
    r"₹\s*([\d,]+(?:\.\d+)?)\s*per gram for (24|22|18) karat"
)
_GOLD_TICKER_RE = re.compile(
    r"(24|22|18)K Gold\s*/\s*g\s*₹\s*([\d,]+(?:\.\d+)?)"
)
_SILVER_GRAM_RE = re.compile(r"Silver\s*/\s*g\s*₹\s*([\d,]+(?:\.\d+)?)")
_SILVER_KG_RE = re.compile(r"Silver\s*/\s*kg\s*₹\s*([\d,]+(?:\.\d+)?)")


def parse_gold_rates(text: str) -> dict[int, float]:
    """Parse 24K/22K/18K per-gram rates from a Goodreturns gold page."""
    rates: dict[int, float] = {}
    for raw, karat in _GOLD_PER_GRAM_RE.findall(text):
        value = _parse_amount(raw)
        if value:
            rates[int(karat)] = value
    for karat, raw in _GOLD_TICKER_RE.findall(text):
        value = _parse_amount(raw)
        if value:
            rates[int(karat)] = value
    return rates


def parse_silver_rates(text: str) -> tuple[float | None, float | None]:
    """Return (per gram, per kg) silver rates from a Goodreturns page."""
    gram_match = _SILVER_GRAM_RE.search(text)
    kg_match = _SILVER_KG_RE.search(text)
    gram_val = _parse_amount(gram_match.group(1)) if gram_match else None
    kg_val = _parse_amount(kg_match.group(1)) if kg_match else None
    if gram_val is None and kg_val is not None:
        gram_val = kg_val / 1000.0
    if kg_val is None and gram_val is not None:
        kg_val = gram_val * 1000.0
    return gram_val, kg_val


async def get_gold_silver(
    metal: str = "gold",
    city: str | None = None,
    want_history: bool = False,
) -> SpecialistResult | None:
    """
    Goodreturns retail rates (India).

    Per-gram rates are the published base rate. Retail jewellery adds GST and
    making charges, so the answer must label these as retail reference rates.
    """
    if not LIVE_SETTINGS.specialist_gold:
        return None
    metal = (metal or "gold").lower()
    city_slug = (city or "").lower().replace(" ", "-")
    if metal == "silver":
        if not LIVE_SETTINGS.specialist_gold:
            return None
        url = (
            f"https://www.goodreturns.in/silver-rates/{city_slug}.html"
            if city_slug
            else "https://www.goodreturns.in/silver-rates/"
        )
        page = await fetch_page(url)
        if not page:
            return None
        gram_val, kg_val = parse_silver_rates(page.text)
        if gram_val is None and kg_val is None:
            return None
        where = city.title() if city else "India"
        lines = [
            f"Silver rate in {where} (retrieved {page.retrieved_at}):",
            f"  ₹{gram_val:,.2f} per gram" if gram_val else "",
            f"  ₹{kg_val:,.0f} per kg" if kg_val else "",
            "  Retail price; GST and making charges are extra.",
        ]
        return SpecialistResult(
            source="goodreturns",
            title=f"Silver rate in {where}",
            text="\n".join(filter(None, lines)),
            url=url,
            confidence=0.75,
            timestamp=page.retrieved_at,
            retrieved_at=page.retrieved_at,
        )

    url = (
        f"https://www.goodreturns.in/gold-rates/{city_slug}.html"
        if city_slug
        else "https://www.goodreturns.in/gold-rates/"
    )
    page = await fetch_page(url)
    if not page:
        return None
    rates = parse_gold_rates(page.text)
    if not rates:
        return None

    where = city.title() if city else "India"
    lines = [f"Gold rate in {where} (retrieved {page.retrieved_at}):"]
    for karat in (24, 22, 18):
        if karat in rates:
            lines.append(f"  {karat}K: ₹{rates[karat]:,.0f} per gram · ₹{rates[karat] * 10:,.0f} per 10 grams")
    lines.append("  Retail reference rate; 3% GST and making charges are extra.")

    if want_history:
        history = _GOLD_HISTORY_RE.findall(page.text)[:3]
        if history:
            lines.append("Recent daily rates (24K per gram):")
            for day, rate24, change, _rate22 in history:
                lines.append(f"  {day}: ₹{_parse_amount(rate24):,.0f} ({change})")

    return SpecialistResult(
        source="goodreturns",
        title=f"Gold rate in {where}",
        text="\n".join(lines),
        url=url,
        confidence=0.75,
        timestamp=page.retrieved_at,
        retrieved_at=page.retrieved_at,
    )


# ---------------------------------------------------------------- fuel
_FUEL_PATTERNS = {
    "petrol": re.compile(
        r"Petrol Price in ([^,]+),\s*Petrol Rate Today \(([^)]+)\),?\s*(?:-\s*)?Rs\.?\s*([\d.]+)/Ltr",
        re.IGNORECASE,
    ),
    "diesel": re.compile(
        r"Diesel Price in ([^,]+),\s*Diesel Rate Today \(([^)]+)\)\s*(?:-\s*)?Rs\.?\s*([\d.]+)/Ltr",
        re.IGNORECASE,
    ),
}


_FUEL_CITY_ALIASES = {
    "delhi": "new-delhi",
    "new-delhi": "new-delhi",
    "newdelhi": "new-delhi",
    "bengaluru": "bangalore",
}


def parse_fuel_page(
    title: str, text: str, fuel: str
) -> tuple[str, str, float] | None:
    """Parse city, date, and per-litre price from a Goodreturns fuel page."""
    if fuel not in _FUEL_PATTERNS:
        return None
    haystack = f"{title}\n{text[:1500]}"
    match = _FUEL_PATTERNS[fuel].search(haystack)
    if not match:
        return None
    price = _parse_amount(match.group(3))
    if price is None:
        return None
    return match.group(1).strip(), match.group(2).strip(), price


async def _fuel_one(city: str, fuel: str) -> tuple[str, str, float, str, str] | None:
    slug = _FUEL_CITY_ALIASES.get(city.lower().replace(" ", "-"), city.lower().replace(" ", "-"))
    url = f"https://www.goodreturns.in/{fuel}-price-in-{slug}.html"
    page = await fetch_page(url)
    if not page:
        return None
    parsed = parse_fuel_page(page.title, page.text, fuel)
    if not parsed:
        return None
    name, as_of, price = parsed
    return (name, as_of, price, url, page.retrieved_at)


async def get_fuel(city: str | None, fuels: list[str] | None = None) -> list[SpecialistResult]:
    """Goodreturns city fuel pages; falls back to major metros when no city."""
    if not LIVE_SETTINGS.specialist_fuel:
        return []
    wanted = [f for f in (fuels or ["petrol", "diesel"]) if f in ("petrol", "diesel")]
    if not wanted:
        wanted = ["petrol", "diesel"]
    cities = [city.lower().replace(" ", "-")] if city else ["delhi", "mumbai", "bangalore"]

    tasks = [(c, f) for c in cities for f in wanted]
    raw = await asyncio.gather(*(_fuel_one(c, f) for c, f in tasks), return_exceptions=True)

    by_city: dict[str, dict] = {}
    for item in raw:
        if isinstance(item, Exception) or not item:
            continue
        name, as_of, price, url, retrieved = item
        key = name.lower()
        entry = by_city.setdefault(key, {"name": name, "as_of": as_of, "retrieved": retrieved, "url": url, "prices": {}})
        entry["prices"][url.split("/")[3].split("-")[0]] = price

    results: list[SpecialistResult] = []
    for entry in by_city.values():
        if not entry["prices"]:
            continue
        lines = [f"Fuel prices in {entry['name']} (as of {entry['as_of']}):"]
        for fuel in wanted:
            if fuel in entry["prices"]:
                lines.append(f"  {fuel.title()}: ₹{entry['prices'][fuel]:.2f} per litre")
        lines.append("  Retail pump price; may vary slightly by outlet.")
        results.append(
            SpecialistResult(
                source="goodreturns",
                title=f"Fuel prices in {entry['name']}",
                text="\n".join(lines),
                url=entry["url"],
                confidence=0.75,
                timestamp=entry["retrieved"],
                retrieved_at=entry["retrieved"],
            )
        )
    return results


# ---------------------------------------------------------------- stocks
async def get_stock(query: str) -> SpecialistResult | None:
    """Yahoo Finance — free, no key. NSE/BSE symbols get .NS/.BO suffixes."""
    if not LIVE_SETTINGS.specialist_stock:
        return None
    cleaned = re.sub(
        r"\b(what is|what's|current|today|latest|the|stock|share|price|rate|of|for|in)\b",
        " ",
        query,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None

    symbol = ""
    name = cleaned
    if re.fullmatch(r"[A-Za-z0-9.&-]{1,12}", cleaned) and cleaned.isupper():
        symbol = cleaned
    else:
        search = await _safe_get(
            "https://query1.finance.yahoo.com/v1/finance/search",
            {"q": cleaned, "quotesCount": 5, "newsCount": 0},
        )
        quotes = (search or {}).get("quotes", [])
        equities = [q for q in quotes if q.get("quoteType") == "EQUITY"]
        if not equities:
            return None
        chosen = equities[0]
        symbol = chosen.get("symbol", "")
        name = chosen.get("longname") or chosen.get("shortname") or cleaned
    if not symbol:
        return None

    chart = await _safe_get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote_plus(symbol)}",
        {"interval": "1d", "range": "5d"},
    )
    try:
        result = chart["chart"]["result"][0]
        meta = result["meta"]
    except (KeyError, TypeError, IndexError):
        return None
    price = meta.get("regularMarketPrice")
    change = meta.get("regularMarketChangePercent")
    currency = meta.get("currency", "")
    exchange = meta.get("fullExchangeName") or meta.get("exchangeName", "")
    market_time = meta.get("regularMarketTime")
    stamp = ""
    if market_time:
        try:
            stamp = datetime.fromtimestamp(int(market_time), tz=timezone.utc).isoformat(timespec="seconds")
        except (ValueError, OSError):
            stamp = ""
    if price is None:
        return None
    lines = [
        f"{name} ({symbol}) — {exchange}",
        f"  Price: {price:,.2f} {currency}",
        f"  24h change: {change:+.2f}%" if change is not None else "",
        f"  Market time: {stamp}" if stamp else "",
        "  Market price, not a retail or advisory quote.",
    ]
    return SpecialistResult(
        source="yahoo_finance",
        title=f"Stock price: {name}",
        text="\n".join(filter(None, lines)),
        url=f"https://finance.yahoo.com/quote/{symbol}",
        confidence=0.9,
        timestamp=stamp,
        retrieved_at=_now_iso(),
    )


# ---------------------------------------------------------------- research papers
async def get_research_papers(query: str, max_results: int = 3) -> SpecialistResult | None:
    """arXiv API — free, no key. Good for scientific/technical deep research."""
    if not LIVE_SETTINGS.specialist_papers:
        return None
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
            resp = await client.get(
                "https://export.arxiv.org/api/query",
                params={
                    "search_query": f"all:{query}",
                    "start": 0,
                    "max_results": max_results,
                    "sortBy": "submittedDate",
                    "sortOrder": "descending",
                },
                headers={"User-Agent": LIVE_SETTINGS.user_agent},
            )
        if resp.status_code != 200:
            return None
        root = ET.fromstring(resp.content)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns)
        if not entries:
            return None
        lines = [f"Recent arXiv papers for '{query}':"]
        for entry in entries[:max_results]:
            title = (entry.findtext("a:title", "", ns) or "").strip().replace("\n", " ")
            published = (entry.findtext("a:published", "", ns) or "")[:10]
            link = ""
            for child in entry.findall("a:link", ns):
                if child.get("rel") == "alternate":
                    link = child.get("href", "")
                    break
            summary = (entry.findtext("a:summary", "", ns) or "").strip().replace("\n", " ")
            lines.append(f"  - {title} ({published})")
            lines.append(f"    {summary[:400]}")
            if link:
                lines.append(f"    {link}")
        return SpecialistResult(
            source="arxiv",
            title=f"arXiv research: {query}",
            text="\n".join(lines),
            url=f"https://arxiv.org/search/?query={quote_plus(query)}&searchtype=all",
            confidence=0.85,
            timestamp=_now_iso(),
            retrieved_at=_now_iso(),
        )
    except Exception as exc:
        log.debug("arXiv lookup failed: %s", exc)
        return None


# ---------------------------------------------------------------- dispatcher
async def run_specialists(intent: "LiveIntent") -> list[SpecialistResult]:
    """Run relevant specialists based on the detected intent."""
    from .query_classifier import LiveIntent  # noqa: F401  (type only)

    results: list[SpecialistResult] = []
    category = intent.category
    entities = getattr(intent, "entities", {}) or {}

    if category == "weather" and intent.city:
        r = await get_weather(intent.city)
        if r:
            results.append(r)
    elif category == "crypto":
        symbols = [
            "btc", "eth", "sol", "ada", "doge", "xrp", "dot", "avax", "matic", "link", "uni",
            "bitcoin", "ethereum", "solana", "cardano", "dogecoin", "ripple", "polkadot",
            "avalanche", "polygon", "chainlink", "uniswap",
        ]
        for sym in symbols:
            if sym in intent.query.lower():
                r = await get_crypto(sym)
                if r:
                    results.append(r)
                break
    elif category == "fx":
        query_upper = intent.query.upper()
        pairs = re.findall(r"\b([A-Z]{3})\s*(?:to|in|→|->)\s*([A-Z]{3})\b", query_upper)
        if pairs:
            for base, target in pairs[:2]:
                r = await get_fx(base, target)
                if r:
                    results.append(r)
        else:
            currency_map = {
                "usd": "USD", "dollar": "USD", "dollars": "USD",
                "eur": "EUR", "euro": "EUR", "euros": "EUR",
                "gbp": "GBP", "pound": "GBP", "pounds": "GBP",
                "inr": "INR", "rupee": "INR", "rupees": "INR",
                "jpy": "JPY", "yen": "JPY",
                "cad": "CAD", "aud": "AUD", "chf": "CHF", "cny": "CNY",
            }
            query_lower = intent.query.lower()
            found = [code for word, code in currency_map.items() if word in query_lower]
            if len(found) >= 2:
                r = await get_fx(found[0], found[1])
                if r:
                    results.append(r)
    elif category == "fact":
        query = re.sub(
            r"^(who is|who was|what is|where is|when did|how many|population of|"
            r"capital of|president of|prime minister of|ceo of|founder of|height of|distance to)\s+",
            "",
            intent.query,
            flags=re.IGNORECASE,
        )
        r = await get_wikipedia(query.strip())
        if r:
            results.append(r)
    elif category == "gold":
        r = await get_gold_silver(
            metal=entities.get("metal", "gold"),
            city=intent.city,
            want_history=bool(entities.get("history") or entities.get("compare")),
        )
        if r:
            results.append(r)
    elif category == "fuel":
        results.extend(await get_fuel(intent.city, entities.get("fuels")))
    elif category == "stock":
        r = await get_stock(intent.query)
        if r:
            results.append(r)
    elif category == "general" and getattr(intent, "deep", False):
        if re.search(r"\b(paper|papers|study|studies|research|scientific)\b", intent.query, re.IGNORECASE):
            r = await get_research_papers(intent.query)
            if r:
                results.append(r)

    return results
