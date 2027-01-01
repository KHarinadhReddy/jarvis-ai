"""Compatibility shim: search now lives in ``web_search.py``."""

from __future__ import annotations

from .web_search import (
    BraveProvider,
    DuckDuckGoProvider,
    GoogleNewsProvider,
    SearchProvider,
    SearchResult,
    SerperProvider,
    build_search_providers,
    search_products,
    search_site,
    search_web,
)

__all__ = [
    "BraveProvider",
    "DuckDuckGoProvider",
    "GoogleNewsProvider",
    "SearchProvider",
    "SearchResult",
    "SerperProvider",
    "build_search_providers",
    "search_products",
    "search_site",
    "search_web",
]
