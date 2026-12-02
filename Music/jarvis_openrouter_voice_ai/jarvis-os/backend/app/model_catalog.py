from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

from .config import Settings

CACHE_TTL_SECONDS = 6 * 60 * 60

_cache: dict[str, Any] = {"expires": 0.0, "value": None}
_lock = asyncio.Lock()

# Fallback used if OpenRouter's public /models endpoint is unreachable.
# Fields are the same ones used by the live catalogue.
_FALLBACK_RAW: list[dict[str, Any]] = [
    {
        "id": "nvidia/nemotron-3.5-super-vl:free",
        "context_length": 1_000_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image+video->text", "input_modalities": ["text", "image", "video"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 131_072},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 13.6}},
    },
    {
        "id": "nvidia/nemotron-3-ultra-550b-a55b:free",
        "context_length": 1_000_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text->text", "input_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 65_536},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 11.8}},
    },
    {
        "id": "liquid/lfm-3-1.7b:free",
        "context_length": 262_144,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text->text", "input_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 8_192},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 6}},
    },
    {
        "id": "nvidia/nemotron-3.5-lightning:free",
        "context_length": 1_000_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text->text", "input_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 65_536},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 5.5}},
    },
    {
        "id": "google/gemma-4-31b-it:free",
        "context_length": 262_144,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image+video->text", "input_modalities": ["text", "image", "video"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 32_768},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 4.4}},
    },
    {
        "id": "google/gemma-4-26b-a4b-it:free",
        "context_length": 262_144,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image+video->text", "input_modalities": ["text", "image", "video"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 32_768},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 4}},
    },
    {
        "id": "baidu/ernie-5.5-flash-preview:free",
        "context_length": 1_024_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text->text", "input_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 921_600},
        "description": "280 billion total parameters",
    },
    {
        "id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "context_length": 256_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image+audio+video->text", "input_modalities": ["text", "image", "audio", "video"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 65_536},
    },
    {
        "id": "particle-ai/particle-1:free",
        "context_length": 1_048_576,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image->text", "input_modalities": ["text", "image"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 943_718},
    },
    {
        "id": "recursive/flint-v1.0:free",
        "context_length": 262_144,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text->text", "input_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 235_929},
    },
    {
        "id": "openrouter/free",
        "context_length": 200_000,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image->text", "input_modalities": ["text", "image"]},
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {},
    },
    {
        "id": "google/lyria-3-pro-preview",
        "context_length": 1_048_576,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image->text+audio", "input_modalities": ["text", "image"]},
        "supported_parameters": [],
        "top_provider": {"max_completion_tokens": 65_536},
    },
    {
        "id": "google/lyria-3-clip-preview",
        "context_length": 1_048_576,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"modality": "text+image->text+audio", "input_modalities": ["text", "image"]},
        "supported_parameters": [],
        "top_provider": {"max_completion_tokens": 65_536},
    },
]


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_free(item: dict[str, Any]) -> bool:
    pricing = item.get("pricing") or {}
    prompt = _as_float(pricing.get("prompt"))
    completion = _as_float(pricing.get("completion"))
    if prompt is None or completion is None:
        return False
    for key in ("request", "image", "audio", "video"):
        if key in pricing and (_as_float(pricing.get(key)) or 0) > 0:
            return False
    if prompt <= 0 and completion <= 0:
        return True
    return str(item.get("id", "")).endswith(":free") and prompt == 0 and completion == 0


def _params_billions(item: dict[str, Any]) -> float:
    text = f"{item.get('id', '')} {item.get('description', '')}".lower()
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:b|billion)\b", text)
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:
        return 0.0


def _intelligence_index(item: dict[str, Any]) -> float | None:
    benchmarks = item.get("benchmarks") or {}
    sources = [benchmarks.get("artificial_analysis") or {}, benchmarks]
    for source in sources:
        for key in ("intelligence_index", "intelligence"):
            value = _as_float(source.get(key))
            if value is not None:
                return value
    return None


def _normalize(item: dict[str, Any]) -> dict[str, Any]:
    params = item.get("supported_parameters") or []
    architecture = item.get("architecture") or {}
    inputs = {str(x).lower() for x in (architecture.get("input_modalities") or [])}
    outputs = {str(x).lower() for x in (architecture.get("output_modalities") or [])}
    modality = str(architecture.get("modality") or "")
    if not inputs and modality:
        inputs = {part.lower() for part in re.split(r"[+\-]", modality.split("->")[0])}
    if not outputs and "->" in modality:
        outputs = {part.lower() for part in modality.split("->")[1].split("+")}
    provider = item.get("top_provider") or {}
    context_length = int(item.get("context_length") or provider.get("context_length") or 0)
    max_tokens = int(provider.get("max_completion_tokens") or item.get("max_completion_tokens") or 0)
    intelligence = _intelligence_index(item)
    param_b = _params_billions(item)
    tools = "tools" in params
    reasoning = "reasoning" in params or "include_reasoning" in params
    pricing = item.get("pricing") or {}
    prompt_price = _as_float(pricing.get("prompt")) or 0.0
    completion_price = _as_float(pricing.get("completion")) or 0.0
    model_id = str(item.get("id", ""))
    return {
        "id": model_id,
        "name": str(item.get("name") or model_id),
        "provider": model_id.split("/", 1)[0] if "/" in model_id else "openrouter",
        "free": _is_free(item),
        "intelligence_index": intelligence,
        "estimated_billions": param_b,
        "tools": tools,
        "reasoning": reasoning,
        "vision": "image" in inputs,
        "audio": "audio" in inputs,
        "video": "video" in inputs,
        "audio_output": "audio" in outputs,
        "text_output": "text" in outputs or not outputs,
        "context_length": context_length,
        "max_completion_tokens": max_tokens,
        "prompt_usd_per_million": round(prompt_price * 1_000_000, 4),
        "completion_usd_per_million": round(completion_price * 1_000_000, 4),
        "description": str(item.get("description") or "")[:300],
    }


def _rank_key(model: dict[str, Any]) -> tuple[float, ...]:
    intelligence = model["intelligence_index"]
    if intelligence is not None:
        primary = -intelligence
    else:
        estimate = (
            model["estimated_billions"]
            + (100 if model["tools"] else 0)
            + (100 if model["reasoning"] else 0)
            + model["context_length"] / 100_000
            + model["max_completion_tokens"] / 100_000
        )
        primary = 1_000 - estimate
    return (
        primary,
        -int(model["tools"]),
        -int(model["reasoning"]),
        -model["context_length"],
        -model["max_completion_tokens"],
        -int(model["vision"]),
        -int(model["audio"]),
        -int(model["video"]),
    )


def rank_models(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = sorted(items, key=_rank_key)
    for index, model in enumerate(ranked, start=1):
        model["rank"] = index
        model["rank_reason"] = (
            f"intelligence_index={model['intelligence_index']:g}"
            if model["intelligence_index"] is not None
            else "estimated from parameters, tools, reasoning, context"
        )
    return ranked


def build_catalog(raw: list[dict[str, Any]], default: str) -> dict[str, Any]:
    # The app can browse the whole OpenRouter catalogue, not a fixed free-only
    # list. Non-text-output models (for example music generators) are excluded
    # because they cannot answer a chat request.
    normalized = []
    for item in raw:
        if not item.get("id"):
            continue
        model = _normalize(item)
        if model["text_output"]:
            normalized.append(model)
    # Preserve the configured default even if the upstream list changes.
    if default and not any(model["id"] == default for model in normalized):
        fallback = next((item for item in raw if item.get("id") == default), None)
        if fallback:
            normalized.append(_normalize(fallback))
    ranked = rank_models(normalized)
    free_count = sum(1 for model in ranked if model["free"])
    return {
        "models": [model["id"] for model in ranked],
        "details": ranked,
        "count": len(ranked),
        "free_count": free_count,
        "paid_count": len(ranked) - free_count,
        "source": "openrouter-live",
        "ranking": "Artificial Analysis intelligence_index when published; otherwise estimated by size/capabilities/context",
    }


def _fallback_catalog(settings: Settings) -> dict[str, Any]:
    catalog = build_catalog(_FALLBACK_RAW, settings.openrouter_model)
    catalog["source"] = "built-in-fallback"
    return catalog


async def get_catalog(settings: Settings) -> dict[str, Any]:
    now = time.monotonic()
    cached = _cache.get("value")
    if cached is not None and now < float(_cache.get("expires", 0)):
        return cached
    async with _lock:
        now = time.monotonic()
        cached = _cache.get("value")
        if cached is not None and now < float(_cache.get("expires", 0)):
            return cached
        try:
            url = f"{settings.openrouter_base_url.rstrip('/')}/models"
            timeout = httpx.Timeout(10.0, connect=5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(url, headers={"User-Agent": "jarvis-backend/0.1"})
                response.raise_for_status()
                data = response.json()
            raw = data.get("data") if isinstance(data, dict) else None
            if not isinstance(raw, list):
                raise ValueError("unexpected /models response")
            value = build_catalog(raw, settings.openrouter_model)
        except Exception:
            value = _fallback_catalog(settings)
        _cache["value"] = value
        _cache["expires"] = time.monotonic() + CACHE_TTL_SECONDS
        return value
