"""Compatibility shim: the classifier now lives in ``query_classifier.py``."""

from __future__ import annotations

from .query_classifier import (
    INDIA_CITIES,
    LiveIntent,
    LiveRouter,
    LIVE_ROUTER,
)

__all__ = ["INDIA_CITIES", "LiveIntent", "LiveRouter", "LIVE_ROUTER"]
