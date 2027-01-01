"""Compatibility shim: scraping now lives in ``web_scraper.py``."""

from __future__ import annotations

from .web_scraper import FetchedPage, fetch_page, fetch_pages

__all__ = ["FetchedPage", "fetch_page", "fetch_pages"]
