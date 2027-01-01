from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LiveSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        env_prefix="LIVE_",
        extra="ignore",
    )

    # Live web search toggle. The alias keeps the documented LIVE_WEB_ENABLED
    # name working even though the field itself already starts with "live_".
    live_web_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("LIVE_WEB_ENABLED", "LIVE_LIVE_WEB_ENABLED"),
    )

    # Search API keys (free tiers). These keep their common unprefixed names.
    serper_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SERPER_API_KEY", "LIVE_SERPER_API_KEY"),
    )
    brave_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("BRAVE_API_KEY", "LIVE_BRAVE_API_KEY"),
    )

    # Timeouts (seconds)
    search_timeout: float = 1.0
    fetch_timeout: float = 0.6
    fetch_max_bytes: int = 2_000_000
    max_parallel_pages: int = 3

    # Search result limits
    max_search_results: int = 5
    max_pages_to_fetch: int = 2

    # Cache TTLs (seconds)
    cache_ttl_news: int = 600
    cache_ttl_prices: int = 60
    cache_ttl_facts: int = 1800
    cache_ttl_pages: int = 3600

    # Specialist toggles
    specialist_weather: bool = True
    specialist_crypto: bool = True
    specialist_fx: bool = True
    specialist_wikipedia: bool = True
    specialist_gold: bool = True
    specialist_fuel: bool = True
    specialist_stock: bool = True
    specialist_papers: bool = True

    # Deep research mode
    deep_research_enabled: bool = True
    deep_max_subqueries: int = 4
    deep_max_sources: int = 8
    deep_timeout: float = 15.0

    # Scraper hardening
    robots_enabled: bool = True
    robots_cache_ttl: int = 3600
    fetch_retries: int = 1
    playwright_enabled: bool = False
    jsonld_enabled: bool = True

    # Verification tolerances
    verify_price_tolerance: float = 0.02
    verify_fx_tolerance: float = 0.005

    # Extra cache TTLs
    cache_ttl_gold: int = 900
    cache_ttl_fuel: int = 21600

    # Recent-query history for the Web Intelligence HUD
    history_size: int = 20

    # User-agent for scraping. A normal browser UA keeps reputable public
    # sites from returning bot-block pages; robots.txt is still respected.
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    @field_validator("fetch_max_bytes", mode="before")
    @classmethod
    def _parse_bytes(cls, v):
        if isinstance(v, str):
            v = v.strip().lower()
            if v.endswith("mb"):
                return int(float(v[:-2]) * 1_000_000)
            if v.endswith("kb"):
                return int(float(v[:-2]) * 1_000)
        return int(v)

    @field_validator("max_search_results", "max_pages_to_fetch", mode="before")
    @classmethod
    def _parse_int(cls, v):
        if isinstance(v, str):
            return int(v)
        return v


@lru_cache(maxsize=1)
def get_live_settings() -> LiveSettings:
    return LiveSettings()


LIVE_SETTINGS = get_live_settings()