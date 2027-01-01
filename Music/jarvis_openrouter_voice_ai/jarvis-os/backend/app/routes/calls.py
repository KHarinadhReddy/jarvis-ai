from __future__ import annotations

import asyncio
import html
import json
import logging
import time
import uuid
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from google.protobuf.json_format import MessageToDict
from livekit import api as lk_api
from pydantic import BaseModel, Field

from ..auth import get_auth_store
from ..call_events import call_events
from ..call_store import get_call_store
from ..config import Settings, get_settings
from ..security import require_browser_session, require_device

log = logging.getLogger("jarvis.calls")
router = APIRouter(tags=["calls"])


class RulesUpdate(BaseModel):
    screening_enabled: bool | None = None
    language: str | None = Field(default=None, max_length=40)
    greeting: str | None = Field(default=None, max_length=600)
    voice_greeting_te: str | None = Field(default=None, max_length=600)
    unknown_policy: Literal["screen_and_take_message", "reject_politely", "allow"] | None = None
    approved_action: Literal["announce_and_connect_app", "announce_only"] | None = None
    max_duration_seconds: int | None = Field(default=None, ge=60, le=3600)


class ContactIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(default="", max_length=80)
    relation: str = Field(default="", max_length=120)
    approved: bool = True
    notes: str = Field(default="", max_length=500)


class StartCallIn(BaseModel):
    mode: Literal["app", "inbound"] = "app"
    contact_id: str | None = None
    label: str = Field(default="", max_length=120)
    subject: str = Field(default="", max_length=300)
    language: str = Field(default="auto", max_length=40)
    # The model and voice chosen in the app apply to the call too.
    model: str = Field(default="", max_length=160)
    voice_gender: Literal["male", "female"] = "male"
    record: bool = False
    invite: bool = False


class EventIn(BaseModel):
    call_id: str = Field(min_length=1, max_length=120)
    type: str = Field(min_length=1, max_length=60)
    role: str = Field(default="", max_length=40)
    text: str = Field(default="", max_length=4000)
    data: dict[str, Any] = Field(default_factory=dict)


class EndCallIn(BaseModel):
    reason: str = Field(default="ended by user", max_length=300)


def _livekit_http_url(url: str) -> str:
    if url.startswith("wss://"):
        return "https://" + url[6:]
    if url.startswith("ws://"):
        return "http://" + url[5:]
    return url


def _participant_token(
    settings: Settings,
    *,
    identity: str,
    name: str,
    room_name: str,
    ttl_seconds: int = 3600,
) -> str:
    """Mint a short-lived participant token. Cloud credentials stay server-side."""
    grants = lk_api.VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=True,
    )
    return (
        lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(name[:120] or "J.A.R.V.I.S. user")
        .with_grants(grants)
        .with_ttl(timedelta(seconds=max(60, min(ttl_seconds, 3600))))
        .to_jwt()
    )


def _capabilities(settings: Settings) -> dict[str, Any]:
    return {
        "livekit": settings.livekit_configured,
        "supabase": settings.supabase_configured,
        "agent_name": settings.livekit_agent_name,
        "app_calls": settings.livekit_configured,
        "inbound_screening": settings.livekit_configured,
        "screening_enabled": settings.call_screening_enabled,
        "scope": settings.call_scope,
        "limitations": settings.call_limitations,
        "models": [settings.call_primary_model, *settings.call_fallback_models],
        "note": "Free scope only. No arbitrary phone numbers are dialed by this backend.",
    }


def _decoded_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def build_invite_url(
    *,
    call_id: str,
    room_name: str,
    livekit_url: str,
    token: str,
    identity: str,
    contact_name: str,
    subject: str,
    record: bool,
) -> str:
    """Deep link for another installed app to join the same WebRTC room.

    The participant token is placed in the fragment, not the query string, so
    ordinary proxy access logs do not capture it. It is still a bearer secret:
    share the link only with the intended person.
    """
    query = urlencode(
        {
            "room": room_name,
            "url": livekit_url,
            "identity": identity,
            "name": contact_name[:120],
            "subject": subject[:300],
            "record": "1" if record else "0",
        },
        quote_via=quote,
    )
    return f"jarvis://call/{call_id}?{query}#token={quote(token, safe='')}"


def build_call_summary(call: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """Explain a call using only stored metadata and recorded events."""
    metadata = _decoded_metadata(call.get("metadata"))
    raw_contact = metadata.get("contact")
    contact = raw_contact if isinstance(raw_contact, dict) else {}
    contact_name = str(
        call.get("contact_name")
        or contact.get("name")
        or metadata.get("contact_name")
        or ""
    ).strip()
    purpose = str(
        call.get("subject")
        or metadata.get("purpose")
        or metadata.get("subject")
        or ""
    ).strip()
    status = str(call.get("status") or "unknown").strip()
    duration = int(call.get("duration_seconds") or 0)
    record = bool(metadata.get("record", False))
    consent = str(metadata.get("recording_consent") or ("explicit" if record else "not_requested"))

    transcript = [
        {
            "type": str(event.get("type") or ""),
            "role": str(event.get("role") or ""),
            "text": str(event.get("text") or "").strip()[:500],
            "at": event.get("created_at"),
        }
        for event in events
        if str(event.get("type") or "") in {"user_speech", "agent_speech", "message"}
        and str(event.get("text") or "").strip()
    ]
    decisions = [
        {
            "action": str((event.get("data") or {}).get("action") or event.get("type") or ""),
            "reason": str(event.get("text") or (event.get("data") or {}).get("reason") or ""),
            "at": event.get("created_at"),
        }
        for event in events
        if str(event.get("type") or "") == "decision"
    ]

    lines = [
        f"Call with {contact_name or 'an unnamed app participant'} ended with status: {status}.",
        f"Purpose given before the call: {purpose or 'none was provided'}.",
        f"Recorded duration: {duration} seconds.",
    ]
    if transcript:
        lines.append("Last recorded words:")
        lines.extend(
            f"- {item['role'] or item['type']}: {item['text']}" for item in transcript[-5:]
        )
    else:
        lines.append("No speech was recorded for this call.")
    if decisions:
        lines.append(f"Backend recorded {len(decisions)} decision event(s).")
    lines.append(
        "Recording was enabled by explicit consent."
        if record
        else "Recording stayed off because consent was not given."
    )

    return {
        "call_id": str(call.get("id") or ""),
        "contact_name": contact_name,
        "purpose": purpose,
        "status": status,
        "duration_seconds": duration,
        "recording": {"enabled": record, "consent": consent},
        "transcript": transcript[-20:],
        "decisions": decisions[-20:],
        "explanation": "\n".join(lines),
        "note": "Generated from call metadata and stored events only. No AI claims are added.",
    }


async def _find_call_by_room(store: Any, room_name: str) -> dict[str, Any] | None:
    for row in await store.list_calls(limit=200):
        if row.get("room_name") == room_name:
            return row
    return None


async def _publish(event: dict[str, Any]) -> None:
    await call_events.publish(event)


@router.get("/v1/calls/capabilities")
async def capabilities(
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return _capabilities(settings)


@router.get("/v1/calls/rules")
async def get_rules(
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    rules = await store.get_rules()
    rules["storage"] = store.mode
    return rules


@router.put("/v1/calls/rules")
async def put_rules(
    request: RulesUpdate,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    updates = request.model_dump(exclude_none=True)
    store = get_call_store()
    rules = await store.update_rules(updates)
    rules["storage"] = store.mode
    await _publish({"type": "rules", "data": rules})
    return rules


@router.get("/v1/calls/contacts")
async def contacts(
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    return {"contacts": await store.list_contacts(), "storage": store.mode}


@router.post("/v1/calls/contacts")
async def save_contact(
    request: ContactIn,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    try:
        contact = await store.upsert_contact(request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _publish({"type": "contact", "data": contact})
    return {"contact": contact, "storage": store.mode}


@router.delete("/v1/calls/contacts/{contact_id}")
async def remove_contact(
    contact_id: str,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    deleted = await store.delete_contact(contact_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Contact not found")
    return {"deleted": True, "id": contact_id, "storage": store.mode}


@router.post("/v1/calls/start")
async def start_call(
    request: StartCallIn,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> Any:
    store = get_call_store()
    rules = await store.get_rules()
    if request.mode == "inbound" and not rules.get("screening_enabled"):
        raise HTTPException(
            status_code=409,
            detail="Inbound screening is off. Enable it in call rules first.",
        )

    contact: dict[str, Any] | None = None
    if request.contact_id:
        for row in await store.list_contacts():
            if row.get("id") == request.contact_id:
                contact = row
                break

    call_id = uuid.uuid4().hex
    room_name = f"jarvis-{call_id[:14]}"
    metadata = {
        "call_id": call_id,
        "mode": request.mode,
        "owner_id": "local-device",
        "language": request.language,
        "subject": request.subject,
        "purpose": request.subject,
        "record": bool(request.record),
        "recording_consent": "explicit" if request.record else "not_requested",
        "invite": bool(request.invite),
        "model": request.model.strip() or settings.call_primary_model,
        "voice_gender": request.voice_gender,
        "rules": rules,
        "contact": contact or {},
    }
    await store.create_call(
        {
            "id": call_id,
            "room_name": room_name,
            "mode": request.mode,
            "direction": "inbound" if request.mode == "inbound" else "outbound",
            "contact_id": request.contact_id,
            "contact_name": (contact or {}).get("name") or request.label,
            "subject": request.subject,
            "language": request.language,
            "metadata": metadata,
        }
    )

    if not settings.livekit_configured:
        await store.update_call(call_id, {"status": "unconfigured"})
        await _publish(
            {
                "type": "call_status",
                "call_id": call_id,
                "data": {"status": "unconfigured", "reason": "LiveKit credentials are not set"},
            }
        )
        return JSONResponse(
            status_code=503,
            content={
                "detail": "LiveKit is not configured. Add LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET to the backend environment.",
                "capabilities": _capabilities(settings),
                "call_id": call_id,
            },
        )

    identity = f"jarvis-user-{call_id[:8]}"
    token = _participant_token(
        settings,
        identity=identity,
        name=request.label or "J.A.R.V.I.S. user",
        room_name=room_name,
    )
    invite_data: dict[str, Any] | None = None
    if request.invite:
        invite_identity = f"jarvis-guest-{call_id[:8]}"
        invite_token = _participant_token(
            settings,
            identity=invite_identity,
            name=(contact or {}).get("name") or request.label or "J.A.R.V.I.S. guest",
            room_name=room_name,
        )
        invite_name = str((contact or {}).get("name") or request.label or "J.A.R.V.I.S. guest")
        invite_data = {
            "url": build_invite_url(
                call_id=call_id,
                room_name=room_name,
                livekit_url=settings.livekit_url,
                token=invite_token,
                identity=invite_identity,
                contact_name=invite_name,
                subject=request.subject,
                record=bool(request.record),
            ),
            "token": invite_token,
            "identity": invite_identity,
            "call_id": call_id,
            "room_name": room_name,
            "livekit_url": settings.livekit_url,
            "contact_name": invite_name,
            "subject": request.subject,
            "record": bool(request.record),
            "expires_in": 3600,
            "note": "Share only with the intended person. The participant token is a bearer secret.",
        }

    try:
        async with lk_api.LiveKitAPI(
            url=_livekit_http_url(settings.livekit_url),
            api_key=settings.livekit_api_key,
            api_secret=settings.livekit_api_secret,
        ) as lk:
            await lk.room.create_room(
                lk_api.CreateRoomRequest(
                    name=room_name,
                    empty_timeout=300,
                    max_participants=6,
                    metadata=json.dumps(metadata, ensure_ascii=False),
                    agents=[
                        lk_api.RoomAgentDispatch(
                            agent_name=settings.livekit_agent_name,
                            metadata=json.dumps({"call_id": call_id}, ensure_ascii=False),
                        )
                    ],
                )
            )
    except Exception as exc:
        log.warning("LiveKit room creation failed: %s", exc)
        await store.update_call(call_id, {"status": "failed"})
        await _publish(
            {"type": "call_status", "call_id": call_id, "data": {"status": "failed", "reason": str(exc)}}
        )
        raise HTTPException(status_code=502, detail=f"LiveKit room creation failed: {exc}") from exc

    await store.update_call(call_id, {"status": "ready"})
    payload = {
        "call_id": call_id,
        "room_name": room_name,
        "livekit_url": settings.livekit_url,
        "token": token,
        "identity": identity,
        "agent_name": settings.livekit_agent_name,
        "status": "ready",
        "record": bool(request.record),
        "invite": invite_data,
        "note": "App-to-app WebRTC call. The agent joins through the room dispatch.",
    }
    await _publish(
        {
            "type": "call_status",
            "call_id": call_id,
            "data": {"status": "ready", "invite_ready": invite_data is not None},
        }
    )
    return payload


@router.get("/v1/calls")
async def list_calls(
    limit: int = Query(default=50, ge=1, le=200),
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    return {"calls": await store.list_calls(limit), "storage": store.mode}


@router.get("/v1/calls/{call_id}")
async def call_detail(
    call_id: str,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    detail = await store.detail(call_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return detail


@router.get("/v1/calls/{call_id}/events")
async def call_event_list(
    call_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    return {"call_id": call_id, "events": await store.list_events(call_id, limit)}


@router.get("/v1/calls/{call_id}/summary")
async def call_summary(
    call_id: str,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    call = await store.get_call(call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    events = await store.list_events(call_id, 200)
    return build_call_summary(call, events)


@router.post("/v1/calls/events")
async def ingest_event(
    request: EventIn,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    if await store.get_call(request.call_id) is None:
        raise HTTPException(status_code=404, detail="Call not found")
    event = await store.append_event(request.model_dump())
    if request.type == "call_status" and request.data.get("status"):
        await store.update_call(request.call_id, {"status": str(request.data["status"])})
    if request.type == "decision":
        call = await store.get_call(request.call_id)
        decisions = list((call or {}).get("decisions") or [])
        decisions.append({"at": event["created_at"], "data": request.data})
        await store.update_call(request.call_id, {"decisions": decisions[-100:]})
    await _publish(event)
    return {"event": event}


@router.post("/v1/calls/{call_id}/end")
async def end_call(
    call_id: str,
    request: EndCallIn,
    _: str = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    store = get_call_store()
    call = await store.get_call(call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    if settings.livekit_configured and call.get("room_name"):
        try:
            async with lk_api.LiveKitAPI(
                url=_livekit_http_url(settings.livekit_url),
                api_key=settings.livekit_api_key,
                api_secret=settings.livekit_api_secret,
            ) as lk:
                await lk.room.delete_room(lk_api.DeleteRoomRequest(room=str(call["room_name"])))
        except Exception as exc:
            log.info("LiveKit room already closed or unavailable: %s", exc)

    ended = await store.update_call(
        call_id,
        {"status": "ended", "ended_at": int(time.time())},
    )
    event = await store.append_event(
        {"call_id": call_id, "type": "call_end", "role": "system", "text": request.reason}
    )
    await _publish(event)
    return {"call": ended, "reason": request.reason}


@router.post("/v1/calls/webhook")
async def livekit_webhook(request: Request) -> dict[str, Any]:
    settings = get_settings()
    if not settings.livekit_configured:
        raise HTTPException(status_code=503, detail="LiveKit is not configured")

    body = (await request.body()).decode("utf-8", errors="replace")
    auth_token = request.headers.get("authorization", "")
    try:
        receiver = lk_api.WebhookReceiver(
            lk_api.TokenVerifier(settings.livekit_api_key, settings.livekit_api_secret)
        )
        received = receiver.receive(body, auth_token)
        payload = MessageToDict(received, preserving_proto_field_name=True)
    except Exception as exc:
        log.warning("Rejected LiveKit webhook: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid LiveKit webhook signature") from exc

    event_type = str(payload.get("event") or "webhook")
    room = payload.get("room") or {}
    room_name = str(room.get("name") or "")
    metadata = _decoded_metadata(room.get("metadata"))
    participant = payload.get("participant") or {}
    attributes = participant.get("attributes") or {}
    call_id = str(metadata.get("call_id") or attributes.get("call_id") or "")

    store = get_call_store()
    call = await store.get_call(call_id) if call_id else None
    if call is None and room_name:
        call = await _find_call_by_room(store, room_name)

    if call is None and event_type in {"room_started", "participant_joined"} and room_name:
        call = await store.create_call(
            {
                "room_name": room_name,
                "mode": "inbound",
                "direction": "inbound",
                "contact_name": str(
                    attributes.get("name")
                    or participant.get("name")
                    or metadata.get("phone_number")
                    or "Inbound caller"
                ),
                "metadata": {**metadata, "webhook": True},
            }
        )
        call_id = str(call["id"])
    elif call is not None:
        call_id = str(call["id"])

    if event_type == "room_finished" and call is not None:
        await store.update_call(call_id, {"status": "ended", "ended_at": int(time.time())})

    event = await store.append_event(
        {
            "call_id": call_id,
            "type": f"webhook:{event_type}",
            "role": "system",
            "text": str(attributes.get("name") or participant.get("name") or ""),
            "data": {"room": room_name, "event": event_type},
        }
    )
    await _publish(event)
    return {"received": True, "call_id": call_id, "event": event_type}


@router.websocket("/ws/calls")
async def call_socket(websocket: WebSocket) -> None:
    """Call event stream.

    Android keeps using the bearer Authorization header. Browsers never put a
    token in the URL: they obtain a single-use short-lived ticket from
    POST /v1/auth/ws-ticket and send ``{"ticket": "..."}`` as the first message.
    No protected event is emitted until that ticket is validated and consumed.
    """
    settings = get_settings()
    store = get_auth_store(settings)
    authorization = websocket.headers.get("authorization", "")
    header_token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""

    if header_token:
        if store.validate_access_token(header_token, settings) is None:
            await websocket.close(code=1008)
            return
        await websocket.accept()
    else:
        # Query-string tokens are intentionally ignored. Accept only so the
        # browser can send the ticket as its first message, then validate it
        # before subscribing to protected call events.
        await websocket.accept()
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
            payload = json.loads(raw)
        except (asyncio.TimeoutError, WebSocketDisconnect, ValueError, TypeError):
            await _safe_ws_close(websocket, 1008)
            return
        ticket = payload.get("ticket") if isinstance(payload, dict) else None
        if not isinstance(ticket, str) or store.consume_ws_ticket(ticket) is None:
            await _safe_ws_close(websocket, 1008)
            return

    queue = call_events.subscribe()
    try:
        while True:
            event = await queue.get()
            await websocket.send_json(event)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.info("Call event socket closed: %s", exc)
    finally:
        call_events.unsubscribe(queue)


async def _safe_ws_close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except Exception:
        pass


@router.get("/calls", response_class=HTMLResponse, dependencies=[Depends(require_browser_session)])
async def calls_page() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>J.A.R.V.I.S. Call Control</title>
<style>
body{background:#02060b;color:#d7faff;font:14px system-ui,sans-serif;margin:0;padding:22px}
h1{color:#31e6ff;letter-spacing:.14em;font-size:20px;margin:0 0 4px}
.meta{color:#7fa8b8;font-size:12px;line-height:1.6}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px;margin-top:18px}
.panel{background:#071a26;border:1px solid #164154;border-radius:14px;padding:15px}
label{color:#9fefff;font-size:11px;letter-spacing:.1em;text-transform:uppercase;display:block;margin-bottom:5px}
input,button,textarea{font:inherit;background:#04121b;color:#e6f8ff;border:1px solid #1d5d75;border-radius:8px;padding:8px;width:100%;box-sizing:border-box}
button{cursor:pointer;color:#9fefff;margin-top:8px}
button:hover{border-color:#31e6ff}
.row{display:flex;gap:8px;align-items:center;margin:6px 0}
.row input,.row button{width:auto;flex:1}
pre{background:#04121b;border:1px solid #123849;border-radius:8px;padding:10px;min-height:180px;max-height:360px;overflow:auto;white-space:pre-wrap;color:#9fefff;font-size:12px}
.bad{color:#ff5a6e}.ok{color:#4dffb8}.warn{color:#ffb454}
</style>
</head>
<body>
<h1>J.A.R.V.I.S. / CALL CONTROL</h1>
<div class="meta">Free scope: app-to-app WebRTC and inbound screening. No arbitrary phone numbers, no uptime guarantee.</div>
<div class="panel" style="margin-top:14px">
<div class="row"><span class="meta" style="flex:1">Authenticated browser session. No credential is stored in browser storage.</span><button id="logout" type="button" style="width:auto">Sign out</button></div>
<div class="meta" id="status">Loading call controls...</div>
</div>
<div class="grid">
<div class="panel">
<label>Capabilities</label>
<pre id="caps">checking...</pre>
<button id="refreshCaps">Refresh capabilities</button>
</div>
<div class="panel">
<label>Call rules</label>
<div class="row"><span>Inbound screening</span><input id="screening" type="checkbox" style="flex:0"></div>
<div class="row"><input id="greeting" placeholder="Greeting"></div>
<button id="saveRules">Save rules</button>
<pre id="rules">not loaded</pre>
</div>
<div class="panel">
<label>Start app-to-app call</label>
<div class="row"><input id="label" placeholder="Participant label"></div>
<div class="row"><input id="subject" placeholder="Purpose (optional)"></div>
<button id="start">Start secure room</button>
<pre id="startResult">not started</pre>
</div>
<div class="panel">
<label>Contacts</label>
<div class="row"><input id="cname" placeholder="Name"><input id="cphone" placeholder="Phone"></div>
<label style="margin-top:8px"><input id="capproved" type="checkbox" checked style="width:auto"> Approved caller</label>
<button id="addContact">Save contact</button>
<pre id="contacts">not loaded</pre>
</div>
<div class="panel" style="grid-column:1/-1">
<label>Live call events and history</label>
<button id="refreshCalls">Refresh history</button>
<pre id="calls">not loaded</pre>
</div>
</div>
<script>
const $ = id => document.getElementById(id);
let csrfToken = '';
let signedOut = false;
function show(id,value){ $(id).textContent=typeof value==='string'?value:JSON.stringify(value,null,2); }
async function loadSession(){
  const response = await fetch('/v1/auth/session',{credentials:'include'});
  if(!response.ok){ window.location.href='/login?next=/calls'; throw new Error('Session expired'); }
  const data = await response.json();
  csrfToken = data.csrf_token || '';
}
async function signOut(){
  signedOut = true;
  if(window.jarvisSocket){ try{ window.jarvisSocket.close(); }catch(_){} window.jarvisSocket=null; }
  try{
    await fetch('/v1/auth/logout',{method:'POST',credentials:'include',headers:{'X-CSRF-Token':csrfToken}});
  }finally{
    window.location.href='/login?next=/calls';
  }
}
async function api(path,options={}){
  const headers = Object.assign({'Content-Type':'application/json'}, options.headers||{});
  const method = (options.method||'GET').toUpperCase();
  if(method!=='GET' && method!=='HEAD') headers['X-CSRF-Token'] = csrfToken;
  const response = await fetch(path, Object.assign({}, options, {headers, credentials:'include'}));
  if(response.status===401){ window.location.href='/login?next=/calls'; }
  const text=await response.text();
  let body; try{body=JSON.parse(text);}catch{body=text;}
  if(!response.ok) throw new Error(body.detail||body||('HTTP '+response.status));
  return body;
}
async function loadAll(){
  $('status').textContent='Loading call controls...';
  try{
    const rules=await api('/v1/calls/rules');
    $('screening').checked=!!rules.screening_enabled; $('greeting').value=rules.greeting||'';
    show('rules',rules);
    show('contacts',await api('/v1/calls/contacts'));
    const calls=await api('/v1/calls?limit=25');
    show('calls',calls.calls);
    $('status').className='meta ok'; $('status').textContent='Call controls loaded. Storage: '+rules.storage;
    connectSocket();
  }catch(e){$('status').className='meta bad';$('status').textContent=e.message;}
}
async function loadCaps(){
  try{
    const caps=await api('/v1/calls/capabilities');
    show('caps',caps);
  }catch(e){show('caps',e.message);}
}
async function connectSocket(){
  if(signedOut || window.jarvisSocket) return;
  try{
    const ticketResponse = await fetch('/v1/auth/ws-ticket',{method:'POST',credentials:'include',headers:{'X-CSRF-Token':csrfToken}});
    if(ticketResponse.status===401){ window.location.href='/login?next=/calls'; return; }
    if(!ticketResponse.ok) throw new Error('WebSocket ticket denied');
    const ticketBody = await ticketResponse.json();
    const proto=location.protocol==='https:'?'wss:':'ws:';
    const sock=new WebSocket(proto+'//'+location.host+'/ws/calls');
    window.jarvisSocket=sock;
    sock.onopen=()=>{ sock.send(JSON.stringify({ticket:ticketBody.ticket})); };
    sock.onmessage=ev=>{const el=$('calls');const old=el.textContent.startsWith('LIVE ')?el.textContent.slice(5):'';el.textContent='LIVE '+ev.data+'\\n'+old;};
    sock.onclose=()=>{window.jarvisSocket=null; if(!signedOut) setTimeout(connectSocket, 3000);};
  }catch(e){
    if(!signedOut) setTimeout(connectSocket, 3000);
  }
}
$('logout').onclick=signOut;
$('refreshCaps').onclick=loadCaps;
$('refreshCalls').onclick=loadAll;
$('saveRules').onclick=async()=>{
  try{
    const rules=await api('/v1/calls/rules',{method:'PUT',body:JSON.stringify({screening_enabled:$('screening').checked,greeting:$('greeting').value.trim()})});
    show('rules',rules);$('status').className='meta ok';$('status').textContent='Rules saved.';
  }catch(e){$('status').className='meta bad';$('status').textContent=e.message;}
};
$('start').onclick=async()=>{
  try{
    const result=await api('/v1/calls/start',{method:'POST',body:JSON.stringify({mode:'app',label:$('label').value.trim(),subject:$('subject').value.trim()})});
    show('startResult',result);loadAll();
  }catch(e){show('startResult',e.message);}
};
$('addContact').onclick=async()=>{
  try{
    await api('/v1/calls/contacts',{method:'POST',body:JSON.stringify({name:$('cname').value.trim(),phone:$('cphone').value.trim(),approved:$('capproved').checked})});
    $('cname').value='';$('cphone').value='';loadAll();
  }catch(e){$('status').className='meta bad';$('status').textContent=e.message;}
};
(async()=>{
  try{
    await loadSession();
    await loadCaps();
    await loadAll();
  }catch(e){
    show('caps', e.message);
  }
})();
</script>
</body>
</html>"""
