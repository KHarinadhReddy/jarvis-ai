from __future__ import annotations

import html

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from ..config import Settings, get_settings
from ..deps import get_provider
from ..model_catalog import get_catalog
from ..providers import AIProvider

router = APIRouter(tags=["system"])


@router.get("/")
async def root() -> dict:
    return {
        "name": "J.A.R.V.I.S. Backend",
        "version": get_settings().version,
        "docs": "/docs",
        "health": "/v1/health",
        "models": "/models",
        "calls": "/calls",
    }


@router.get("/v1/health")
async def health(
    provider: AIProvider = Depends(get_provider),
    settings: Settings = Depends(get_settings),
) -> dict:
    catalog = await get_catalog(settings)
    return {
        "status": "online",
        "version": settings.version,
        "provider": provider.name,
        "model": provider.model,
        "models": catalog["models"],
        "model_details": catalog["details"],
        "vision": provider.name in {"deepseek", "openrouter", "mock"},
        "tts": "edge-neural",
        "telugu_tts": True,
        "configured": provider.name != "unconfigured",
        "calls": {
            "available": settings.livekit_configured,
            "scope": settings.call_scope,
            "limitations": settings.call_limitations,
            "supabase": settings.supabase_configured,
            "agent": settings.livekit_agent_name,
            "hud": "/calls",
        },
    }


@router.get("/v1/models")
async def models(
    provider: AIProvider = Depends(get_provider),
    settings: Settings = Depends(get_settings),
) -> dict:
    catalog = await get_catalog(settings)
    return {
        "provider": provider.name,
        "default": provider.model,
        "models": catalog["models"],
        "details": catalog["details"],
        "count": catalog["count"],
        "source": catalog["source"],
        "ranking": catalog["ranking"],
        "deepseek": settings.deepseek_model,
        "openrouter": settings.openrouter_model,
        "note": "All listed models are free. Ranked most intelligent to lower; the app never holds an AI key.",
    }


@router.get("/models", response_class=HTMLResponse)
async def models_page(settings: Settings = Depends(get_settings)) -> str:
    catalog = await get_catalog(settings)
    rows = []
    for model in catalog["details"]:
        badges = []
        if model["intelligence_index"] is not None:
            badges.append(f"II {model['intelligence_index']:g}")
        if model["tools"]:
            badges.append("tools")
        if model["reasoning"]:
            badges.append("reasoning")
        if model["vision"]:
            badges.append("vision")
        if model["audio"]:
            badges.append("audio")
        if model["video"]:
            badges.append("video")
        if model["audio_output"]:
            badges.append("audio-out")
        badges_html = " ".join(
            f'<span class="badge">{html.escape(badge)}</span>' for badge in badges
        )
        rows.append(
            "<tr>"
            f'<td class="rank">#{model["rank"]}</td>'
            f'<td class="id">{html.escape(model["id"])}</td>'
            f'<td>{badges_html}</td>'
            f'<td>{model["context_length"]:,}</td>'
            f'<td>{model["max_completion_tokens"]:,}</td>'
            f'<td class="reason">{html.escape(model["rank_reason"])}</td>'
            "</tr>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>J.A.R.V.I.S. free models</title>
<style>
body {{ background:#04121b; color:#d7faff; font:14px system-ui, sans-serif; margin:0; padding:24px; }}
h1 {{ color:#31e6ff; letter-spacing:.12em; font-size:20px; }}
.meta {{ color:#87a7b4; margin-bottom:18px; }}
table {{ border-collapse:collapse; width:100%; background:#071b26; }}
th,td {{ border:1px solid #164154; padding:8px; text-align:left; vertical-align:top; }}
th {{ color:#31e6ff; font-size:12px; letter-spacing:.08em; }}
.rank {{ color:#31e6ff; font-weight:700; }}
.id {{ font-family:ui-monospace, monospace; }}
.reason {{ color:#87a7b4; }}
.badge {{ display:inline-block; border:1px solid #1d5d75; border-radius:10px; padding:2px 7px; margin:1px; color:#9fefff; font-size:11px; }}
</style>
</head>
<body>
<h1>J.A.R.V.I.S. / FREE AI MODELS</h1>
<div class="meta">{catalog['count']} free models · source: {html.escape(catalog['source'])} · ranked most intelligent to lower</div>
<table>
<thead><tr><th>Rank</th><th>Model</th><th>Capabilities</th><th>Context</th><th>Max out</th><th>Rank basis</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<p class="meta">Free models still have OpenRouter daily rate limits. Intelligence rank is a published-benchmark/estimate, not a guarantee.</p>
</body>
</html>"""
