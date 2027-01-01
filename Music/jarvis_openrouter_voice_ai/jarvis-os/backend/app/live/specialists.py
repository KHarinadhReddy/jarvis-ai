"""Compatibility shim: specialists now live in ``data_sources.py``.

The public names are re-exported so existing imports keep working.
"""

from __future__ import annotations

from .data_sources import (
    SpecialistResult,
    get_crypto,
    get_fuel,
    get_fx,
    get_gold_silver,
    get_research_papers,
    get_stock,
    get_weather,
    get_wikipedia,
    run_specialists,
)

__all__ = [
    "SpecialistResult",
    "get_crypto",
    "get_fuel",
    "get_fx",
    "get_gold_silver",
    "get_research_papers",
    "get_stock",
    "get_weather",
    "get_wikipedia",
    "run_specialists",
]
