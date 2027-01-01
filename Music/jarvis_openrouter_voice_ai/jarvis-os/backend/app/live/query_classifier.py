from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

# Legacy specialist categories stay stable so existing callers and tests keep
# working. ``intent_class`` is the richer taxonomy from the Web Intelligence
# spec (general knowledge, real-time, news, market, product, docs, deep research).
Category = Literal[
    "news",
    "weather",
    "crypto",
    "fx",
    "stock",
    "sports",
    "fact",
    "gold",
    "fuel",
    "product",
    "general",
    "none",
]

IntentClass = Literal[
    "general_knowledge",
    "real_time",
    "news",
    "market_financial",
    "product_research",
    "technical_docs",
    "deep_research",
]

# Strips a spoken research command ("research ...", "do a deep dive into ...")
# so the retrieval layer searches the topic itself. Shared with the deep
# research engine's query expansion.
RESEARCH_COMMAND_RE = re.compile(
    r"^(?:please\s+)?(?:(?:do|perform|run)\s+(?:a\s+|an\s+)?)?"
    r"(?:(?:deep|detailed|comprehensive)\s+)?"
    r"(?:research|investigate|look\s+into|dive|deep[\s-]?dive|analysis|report)"
    r"(?:\s+(?:on|into|about|of))?\s+",
    re.IGNORECASE,
)


@dataclass(slots=True)
class LiveIntent:
    """Detected live intent from a user question."""

    needs_live: bool
    category: Category
    query: str
    followup: bool = False
    date_hint: str | None = None
    city: str | None = None
    intent_class: IntentClass = "general_knowledge"
    deep: bool = False
    mode: str = "auto"
    entities: dict = field(default_factory=dict)


# Well-known Indian cities for city-specific prices. Matching is case-insensitive
# and word-boundary based, so "gold rate in bangalore" works in typed or spoken
# text.
INDIA_CITIES: dict[str, str] = {
    "bengaluru": "bangalore",
    "bangalore": "bangalore",
    "mumbai": "mumbai",
    "delhi": "delhi",
    "new delhi": "delhi",
    "chennai": "chennai",
    "hyderabad": "hyderabad",
    "kolkata": "kolkata",
    "pune": "pune",
    "ahmedabad": "ahmedabad",
    "jaipur": "jaipur",
    "lucknow": "lucknow",
    "chandigarh": "chandigarh",
    "kochi": "kochi",
    "coimbatore": "coimbatore",
    "visakhapatnam": "visakhapatnam",
    "vijayawada": "vijayawada",
    "nagpur": "nagpur",
    "indore": "indore",
    "bhopal": "bhopal",
    "patna": "patna",
    "surat": "surat",
    "gurgaon": "gurgaon",
    "noida": "noida",
}

PRODUCT_WORDS = (
    "laptop|laptops|phone|phones|smartphone|smartphones|mobile|mobiles|tablet|tablets|"
    "tv|television|televisions|headphone|headphones|earbuds|earphone|earphones|camera|cameras|"
    "smartwatch|smartwatches|watch|watches|ac|air conditioner|refrigerator|fridge|"
    "washing machine|microwave|car|cars|bike|bikes|scooter|scooters|printer|monitor|"
    "gpu|graphics card|processor|cpu|keyboard|mouse|speaker|speakers|power bank"
)


class LiveRouter:
    """
    Fast heuristic classifier that decides whether a question needs live data.

    No LLM call — pure keyword/regex matching in under 10 ms. The classifier
    errs toward searching when a question looks time-sensitive, and answers
    directly for clearly timeless knowledge.
    """

    LIVE_CATEGORIES = {
        "news": (
            r"\b(news|headline|headlines|breaking|top stories|current events|"
            r"what happened|what's happening|what is happening|world today|"
            r"today's news|this week's news)\b",
        ),
        "weather": (
            r"\b(weather|temperature|forecast|rain|snow|humidity|wind|storm|sunny|cloudy|"
            r"how hot|how cold|degrees|celsius|fahrenheit)\b",
        ),
        "crypto": (
            r"\b(bitcoin|btc|ethereum|eth|solana|sol|cardano|ada|dogecoin|doge|ripple|xrp|"
            r"crypto|cryptocurrency|coin price|token price|market cap)\b",
        ),
        "fx": (
            r"\b(exchange rate|fx rate|forex|currency rate|usd to|eur to|gbp to|inr to|"
            r"convert.*currency|how much is.*in)\b",
        ),
        "stock": (
            r"\b(stock|stock price|share price|market|nasdaq|nyse|nse|bse|sensex|nifty|"
            r"ticker|earnings|dividend|ipo)\b",
        ),
        "sports": (
            r"\b(score|result|match|game|fixture|league|championship|tournament|"
            r"won|lost|draw|vs\.?|versus|cricket|football|soccer|tennis|ipl|fifa|nba|nfl)\b",
        ),
        "fact": (
            r"\b(who is|who was|where is|when did|how many|population of|"
            r"president of|prime minister of|ceo of|founder of|height of|distance to)\b",
        ),
    }

    GOLD_RE = re.compile(r"\b(gold|silver)\b", re.IGNORECASE)
    PRICE_HINT_RE = re.compile(
        r"\b(price|rate|cost|value|how much|per gram|per kg|10 gram|10g|1 gram|today|current)\b",
        re.IGNORECASE,
    )
    FUEL_RE = re.compile(r"\b(petrol|diesel|cng|lpg|fuel)\b", re.IGNORECASE)
    PRODUCT_RE = re.compile(
        rf"\b(best|top|cheapest|budget|recommend|recommendation|compare|buy)\b.*\b({PRODUCT_WORDS})\b",
        re.IGNORECASE,
    )
    PRODUCT_PRICE_RE = re.compile(
        rf"\b(price of|price for|how much is|cost of)\b.*\b({PRODUCT_WORDS})\b",
        re.IGNORECASE,
    )
    BUDGET_RE = re.compile(
        r"\b(?:under|below|less than|within|around)\s*[₹$]?\s*([\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    PURITY_RE = re.compile(r"\b(24|22|18)\s*(?:k|karat|carat)\b", re.IGNORECASE)
    UNIT_RE = re.compile(r"\b(per\s*(?:10\s*)?(?:gram|g|kg)|1\s*gram|10\s*gram|10g)\b", re.IGNORECASE)

    DEEP_PATTERNS = (
        r"\b(research|deep dive|deep-dive|in depth|in-depth|comprehensive|investigate|"
        r"full report|detailed report|compare multiple sources|latest developments in|"
        r"state of the art|literature review)\b",
    )

    TECHNICAL_PATTERNS = (
        r"\b(documentation|api reference|api docs|official docs|how to install|how to use|"
        r"syntax for|stack trace|error code|release notes|changelog)\b",
    )

    # Follow-up patterns that reference previous context
    FOLLOWUP_PATTERNS = (
        r"\b(what about|how about|and|also|then|tomorrow|next|this weekend|"
        r"yesterday|last week|next week|earlier|later|again)\b",
    )

    # Freshness triggers
    FRESHNESS_PATTERNS = (
        r"\b(latest|current|currently|now|today|tonight|real.?time|live|up.?to.?date|"
        r"recent|recently|newest|this year|right now|at the moment|as of)\b",
    )

    # Explicit search commands
    SEARCH_COMMANDS = (
        r"^(search|look up|find|google|browse|check)\b",
    )

    def __init__(self):
        self._compiled = {
            cat: [re.compile(p, re.IGNORECASE) for p in patterns]
            for cat, patterns in self.LIVE_CATEGORIES.items()
        }
        self._followup = [re.compile(p, re.IGNORECASE) for p in self.FOLLOWUP_PATTERNS]
        self._freshness = [re.compile(p, re.IGNORECASE) for p in self.FRESHNESS_PATTERNS]
        self._search_cmd = [re.compile(p, re.IGNORECASE) for p in self.SEARCH_COMMANDS]
        self._deep = [re.compile(p, re.IGNORECASE) for p in self.DEEP_PATTERNS]
        self._technical = [re.compile(p, re.IGNORECASE) for p in self.TECHNICAL_PATTERNS]
        self._cities = {
            name: slug for name, slug in INDIA_CITIES.items()
        }

    # ------------------------------------------------------------------ public
    def route(
        self,
        text: str,
        previous_query: str | None = None,
        mode: str | None = None,
    ) -> LiveIntent:
        """Analyze a user question and return a LiveIntent."""
        cleaned = text.strip()
        if not cleaned:
            return LiveIntent(needs_live=False, category="none", query="")

        # Explicit deep-research mode from the client overrides heuristics.
        if mode == "deep":
            return LiveIntent(
                needs_live=True,
                category="general",
                query=cleaned,
                intent_class="deep_research",
                deep=True,
                mode="deep",
                date_hint=self._extract_date_hint(cleaned),
                city=self._extract_city(cleaned),
            )

        # Explicit deep-research phrasing ("research ...", "in depth ...").
        # A client that sends mode="standard" has deep research switched off,
        # so answer it as a normal live question within the standard budget.
        if any(p.search(cleaned) for p in self._deep):
            if mode == "standard":
                topic = RESEARCH_COMMAND_RE.sub("", cleaned).strip() or cleaned
                return LiveIntent(
                    needs_live=True,
                    category="general",
                    query=topic,
                    intent_class="real_time",
                    date_hint=self._extract_date_hint(topic),
                    city=self._extract_city(topic),
                )
            return LiveIntent(
                needs_live=True,
                category="general",
                query=cleaned,
                intent_class="deep_research",
                deep=True,
                mode="deep",
                date_hint=self._extract_date_hint(cleaned),
                city=self._extract_city(cleaned),
                entities={"research": True},
            )

        # Explicit search command.
        if any(p.search(cleaned) for p in self._search_cmd):
            query = re.sub(
                r"^(search|look up|find|google|browse|check)\s+",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            return LiveIntent(
                needs_live=True,
                category="general",
                query=query.strip() or cleaned,
                intent_class="real_time",
                date_hint=self._extract_date_hint(cleaned),
            )

        # Follow-up: rewrite as a standalone query using the previous question.
        followup = previous_query is not None and any(p.search(cleaned) for p in self._followup)
        query = self._rewrite_followup(cleaned, previous_query) if (followup and previous_query) else cleaned

        date_hint = self._extract_date_hint(query)
        city = self._extract_city(query)
        entities = self._extract_entities(query)
        fresh = any(p.search(query) for p in self._freshness)

        lower = query.lower()

        # Gold / silver prices (market + retail).
        if self.GOLD_RE.search(query) and (self.PRICE_HINT_RE.search(query) or "rate" in lower):
            metal = "silver" if "silver" in lower else "gold"
            return LiveIntent(
                needs_live=True,
                category="gold",
                query=query,
                followup=followup,
                date_hint=date_hint,
                city=city,
                intent_class="market_financial",
                entities={**entities, "metal": metal},
            )

        # Fuel prices.
        if self.FUEL_RE.search(query) and (
            self.PRICE_HINT_RE.search(query) or "price" in lower or "rate" in lower
        ):
            fuels = [f for f in ("petrol", "diesel", "cng", "lpg") if f in lower]
            return LiveIntent(
                needs_live=True,
                category="fuel",
                query=query,
                followup=followup,
                date_hint=date_hint,
                city=city,
                intent_class="market_financial",
                entities={**entities, "fuels": fuels or ["petrol", "diesel"]},
            )

        # Product research / comparisons.
        if self.PRODUCT_RE.search(query) or self.PRODUCT_PRICE_RE.search(query) or (
            self.BUDGET_RE.search(query) and re.search(PRODUCT_WORDS, lower)
        ):
            return LiveIntent(
                needs_live=True,
                category="product",
                query=query,
                followup=followup,
                date_hint=date_hint,
                city=city,
                intent_class="product_research",
                entities={**entities, "product": self._extract_product(lower)},
            )

        # Specialist categories in priority order.
        for category, patterns in self._compiled.items():
            if any(p.search(query) for p in patterns):
                if category == "weather":
                    city = city or self._extract_city(query)
                if category == "fact":
                    return LiveIntent(
                        needs_live=True,
                        category=category,
                        query=query,
                        followup=followup,
                        date_hint=date_hint,
                        city=city,
                        intent_class="real_time",
                        entities=entities,
                    )
                return LiveIntent(
                    needs_live=True,
                    category=category,
                    query=query,
                    followup=followup,
                    date_hint=date_hint,
                    city=city,
                    intent_class=self._intent_class(category, fresh),
                    entities=entities,
                )

        # Technical documentation.
        if any(p.search(query) for p in self._technical):
            return LiveIntent(
                needs_live=True,
                category="general",
                query=query,
                followup=followup,
                date_hint=date_hint,
                city=city,
                intent_class="technical_docs",
                entities=entities,
            )

        # Freshness trigger without a specific category.
        if fresh:
            return LiveIntent(
                needs_live=True,
                category="general",
                query=query,
                followup=followup,
                date_hint=date_hint,
                city=city,
                intent_class="real_time",
                entities=entities,
            )

        # Static knowledge — no live data needed.
        return LiveIntent(
            needs_live=False,
            category="none",
            query=query,
            followup=followup,
            city=city,
            intent_class="general_knowledge",
            entities=entities,
        )

    # ----------------------------------------------------------------- helpers
    def _intent_class(self, category: str, fresh: bool) -> IntentClass:
        if category in ("crypto", "fx", "stock"):
            return "market_financial"
        if category == "weather":
            return "real_time"
        if category in ("news", "sports"):
            return "news"
        if category == "fact":
            return "real_time" if fresh else "general_knowledge"
        if category == "general":
            return "real_time" if fresh else "general_knowledge"
        return "general_knowledge"

    def _rewrite_followup(self, followup_text: str, previous: str) -> str:
        """Expand a follow-up question into a standalone query."""
        return f"{previous} {followup_text}"

    def _extract_city(self, text: str) -> str | None:
        """Extract a known Indian city, falling back to a capitalized 'in X'."""
        lower = text.lower()
        for name, slug in self._cities.items():
            if re.search(rf"\b{re.escape(name)}\b", lower):
                return slug
        patterns = [
            r"\b(?:in|for|at|of)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)",
            r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+(?:weather|temperature|forecast)",
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                city = match.group(1).strip()
                if city.lower() not in {"the", "a", "an", "today", "now", "current", "latest", "india"}:
                    return city
        return None

    def _extract_date_hint(self, text: str) -> str | None:
        """Extract a date/time hint like 'tomorrow', 'this weekend', 'next week'."""
        patterns = [
            r"\b(today|tonight|tomorrow|day after tomorrow)\b",
            r"\b(this|next|last)\s+(week|weekend|month|year)\b",
            r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group(0).lower()
        return None

    def _extract_entities(self, text: str) -> dict:
        lower = text.lower()
        entities: dict = {}
        purity = self.PURITY_RE.search(lower)
        if purity:
            entities["purity"] = f"{purity.group(1)}k"
        unit = self.UNIT_RE.search(lower)
        if unit:
            entities["unit"] = unit.group(0).replace(" ", "")
        budget = self.BUDGET_RE.search(lower)
        if budget:
            try:
                entities["budget"] = int(float(budget.group(1).replace(",", "")))
            except ValueError:
                pass
        if re.search(r"\b(yesterday|last week|last month|previous)\b", lower):
            entities["history"] = True
        if re.search(r"\b(compare|difference|vs|versus)\b", lower):
            entities["compare"] = True
        return entities

    def _extract_product(self, lower: str) -> str | None:
        match = re.search(PRODUCT_WORDS, lower)
        return match.group(0) if match else None


# Singleton instance
LIVE_ROUTER = LiveRouter()
