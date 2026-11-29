from __future__ import annotations

import hmac
import html
import json
import logging
import time
import uuid
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from google.protobuf.json_format import MessageToDict
from livekit import api as lk_api
from pydantic import BaseModel, Field

from ..call_events import call_events
from ..call_store import get_call_store
from ..config import Settings, get_settings
from ..security import require_device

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


async def _find_call_by_room(store: Any, room_name: str) -> dict[str, Any] | None:
    for row in await store.list_calls(limit=200):
        if row.get("room_name") == room_name:
            return row
    return None


async def _publish(event: dict[str, Any]) -> None:
    await call_events.publish(event)


@router.get("/v1/calls/capabilities")
async def capabilities(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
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
    grants = lk_api.VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=True,
    )
    token = (
        lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(request.label or "J.A.R.V.I.S. user")
        .with_grants(grants)
        .with_ttl(timedelta(seconds=3600))
        .to_jwt()
    )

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
        "note": "App-to-app WebRTC call. The agent joins through the room dispatch.",
    }
    await _publish({"type": "call_status", "call_id": call_id, "data": {"status": "ready"}})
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
async def call_socket(websocket: WebSocket, token: str = Query(default="")) -> None:
    settings = get_settings()
    if not hmac.compare_digest(token, settings.device_token):
        await websocket.close(code=1008)
        return
    await websocket.accept()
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


@router.get("/calls", response_class=HTMLResponse)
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
<label for="token">Device pairing token</label>
<input id="token" type="password" placeholder="Paste the token shown in the app Settings screen">
<div class="meta" id="status">Enter the device token to load call controls.</div>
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
let token = localStorage.getItem('jarvis-device-token') || '';
$('token').value = token;
function auth(){ return {'Authorization':'Bearer '+$('token').value.trim(),'Content-Type':'application/json'}; }
function saveToken(){ token=$('token').value.trim(); localStorage.setItem('jarvis-device-token',token); }
function show(id,value){ $(id).textContent=typeof value==='string'?value:JSON.stringify(value,null,2); }
async function api(path,options={}){
  const response=await fetch(path,{...options,headers:{...(options.headers||{}),...auth()}});
  const text=await response.text();
  let body; try{body=JSON.parse(text);}catch{body=text;}
  if(!response.ok) throw new Error(body.detail||body||('HTTP '+response.status));
  return body;
}
async function loadAll(){
  saveToken();
  if(!token){$('status').textContent='Enter the device token to load call controls.';return;}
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
    const caps=await fetch('/v1/calls/capabilities').then(r=>r.json());
    show('caps',caps);
  }catch(e){show('caps',e.message);}
}
function connectSocket(){
  if(window.jarvisSocket) return;
  const proto=location.protocol==='https:'?'wss:':'ws:';
  const sock=new WebSocket(proto+'//'+location.host+'/ws/calls?token='+encodeURIComponent(token));
  window.jarvisSocket=sock;
  sock.onmessage=ev=>{const el=$('calls');const old=el.textContent.startsWith('LIVE ')?el.textContent.slice(5):'';el.textContent='LIVE '+ev.data+'\\n'+old;};
  sock.onclose=()=>{window.jarvisSocket=null;};
}
$('token').addEventListener('change',()=>{if(window.jarvisSocket){window.jarvisSocket.close();}});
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
loadCaps();loadAll();
</script>
</body>
</html>"""
