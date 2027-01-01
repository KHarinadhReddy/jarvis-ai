from __future__ import annotations

import base64
import json
import logging
import math
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from ..config import Settings, get_settings
from ..deps import get_provider
from ..model_catalog import get_catalog
from ..prompts import vision_prompt
from ..providers import AIProvider, ChatMessage, ProviderError, resolve_provider
from ..security import check_upload_limit, require_device

log = logging.getLogger("jarvis.vision")
router = APIRouter(tags=["vision"], dependencies=[Depends(require_device)])

ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_BYTES = 12 * 1024 * 1024
MAX_GROUND_ELEMENTS = 30


@router.post("/v1/vision/analyze", dependencies=[Depends(check_upload_limit)])
async def analyze(
    image: UploadFile = File(...),
    mode: Literal["identify", "text", "translate", "solve", "describe", "ground"] = Form("identify"),
    question: str = Form(""),
    model: str = Form(""),
    provider: AIProvider = Depends(get_provider),
    settings: Settings = Depends(get_settings),
) -> dict:
    if provider.name == "unconfigured":
        raise HTTPException(status_code=503, detail="AI provider is not configured on the server")
    if model.strip() and await _supports_vision(settings, model.strip()):
        candidate = resolve_provider(provider, settings, model.strip())
        if candidate.name not in {"unavailable", "unconfigured"}:
            provider = candidate
    mime = (image.content_type or "").lower()
    if mime not in ALLOWED_MIME:
        raise HTTPException(status_code=415, detail="Use JPEG, PNG, WebP, or GIF")
    raw = await image.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty image")
    if len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Image is larger than 12 MB")

    b64 = base64.b64encode(raw).decode("ascii")
    message = ChatMessage(
        role="user",
        content=[
            {"type": "text", "text": vision_prompt(mode, question)},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ],
    )
    try:
        text = await provider.complete([message], thinking=False, json_mode=True, max_tokens=1400)
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    parsed = _parse(text)
    if _is_empty(parsed):
        # Some models occasionally answer with an empty JSON object. Ask once
        # more in plain text instead of returning a blank result to the phone.
        log.info("vision: empty JSON result, retrying in plain text")
        try:
            fallback = await provider.complete([message], thinking=False, json_mode=False, max_tokens=700)
        except ProviderError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        if fallback.strip():
            parsed = {
                "description": fallback.strip(),
                "objects": [],
                "text": "",
                "translation": "",
                "answer": "",
                "safety": "ok",
                "elements": [],
            }
    if mode == "ground":
        parsed["elements"] = _sanitize_elements(parsed.get("elements"))
    if _is_empty(parsed):
        log.warning("vision: provider returned no usable content")
        raise HTTPException(status_code=502, detail="The vision model returned no usable description. Try again.")
    return {
        "mode": mode,
        "result": parsed,
        "provider": provider.name,
        "model": provider.model,
        "selected_model": model.strip(),
        "note": "Confidence values are shown only when the model returns them; this app never invents them.",
    }


async def _supports_vision(settings: Settings, model_id: str) -> bool:
    """Only send an image to a model the catalogue marks as vision-capable.

    Picking a text-only model for chat must not break the camera with a 400.
    """
    try:
        catalog = await get_catalog(settings)
    except Exception:
        return False
    for item in catalog.get("details") or []:
        if str(item.get("id") or "") == model_id:
            return bool(item.get("vision"))
    return False


def _parse(text: str) -> dict:
    empty = {"description": text.strip(), "objects": [], "text": "", "translation": "", "answer": "", "safety": "ok"}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return empty
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        return {**empty, "description": value.strip()}
    return empty


def _sanitize_elements(raw: Any) -> list[dict[str, Any]]:
    """Clamp model-returned normalized boxes into safe, bounded elements.

    A vision model can return anything (strings, out-of-range numbers, NaN,
    inverted boxes, hundreds of entries). Only well-formed boxes inside the
    image survive, with coordinates in 0..1 and a bounded count.
    """
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw[: MAX_GROUND_ELEMENTS * 2]:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            continue
        coords: list[float] = []
        valid = True
        for key in ("left", "top", "right", "bottom"):
            value = item.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                valid = False
                break
            try:
                number = float(value)
            except (TypeError, ValueError):
                valid = False
                break
            if not math.isfinite(number):
                valid = False
                break
            coords.append(min(1.0, max(0.0, number)))
        if not valid:
            continue
        left, top, right, bottom = coords
        if right - left < 0.01 or bottom - top < 0.01:
            continue
        conf_raw = item.get("confidence", 0.0)
        try:
            confidence = 0.0 if isinstance(conf_raw, bool) else float(conf_raw)
        except (TypeError, ValueError):
            confidence = 0.0
        if not math.isfinite(confidence):
            confidence = 0.0
        confidence = min(1.0, max(0.0, confidence))
        cleaned.append(
            {
                "label": label.strip()[:120],
                "left": round(left, 4),
                "top": round(top, 4),
                "right": round(right, 4),
                "bottom": round(bottom, 4),
                "confidence": round(confidence, 4),
            }
        )
        if len(cleaned) >= MAX_GROUND_ELEMENTS:
            break
    return cleaned


def _is_empty(parsed: dict) -> bool:
    for key in ("description", "text", "translation", "answer"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return False
    objects = parsed.get("objects")
    if isinstance(objects, list) and len(objects) > 0:
        return False
    elements = parsed.get("elements")
    return not (isinstance(elements, list) and len(elements) > 0)
