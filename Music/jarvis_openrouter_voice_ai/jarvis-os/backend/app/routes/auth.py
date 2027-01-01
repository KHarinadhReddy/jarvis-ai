from __future__ import annotations

import html
import json
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ..auth import AuthContext, AuthError, get_auth_store, iso_time
from ..config import Settings, get_settings
from ..security import (
    check_auth_limit,
    enforce_session_csrf,
    require_admin,
    require_browser_session,
    require_device,
)

router = APIRouter(tags=["auth"])


class PairRequest(BaseModel):
    code: str = Field(min_length=4, max_length=40)
    device_name: str = Field(default="Android device", max_length=80)
    platform: str = Field(default="android", max_length=32)


class PairCodeRequest(BaseModel):
    ttl_seconds: int | None = Field(default=None, ge=30, le=3600)


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=256)


class SessionRequest(BaseModel):
    token: str | None = Field(default=None, max_length=512)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _raise_auth(exc: AuthError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail=exc.message,
        headers={"WWW-Authenticate": "Bearer"},
    ) from exc


def _bundle_payload(bundle) -> dict:
    return {
        "device_id": bundle.device_id,
        "device_name": bundle.device_name,
        "token_type": "bearer",
        "access_token": bundle.access_token,
        "refresh_token": bundle.refresh_token,
        "expires_in": bundle.access_ttl_seconds,
        "refresh_expires_in": bundle.refresh_ttl_seconds,
        "access_expires_at": iso_time(bundle.access_expires_at),
        "refresh_expires_at": iso_time(bundle.refresh_expires_at),
    }


@router.post("/v1/auth/pair")
async def pair_device(
    request: Request,
    response: Response,
    body: PairRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Exchange a short-lived, single-use pairing code for device tokens."""
    check_auth_limit(request)
    if not body.code.strip():
        raise HTTPException(status_code=400, detail="Pairing code is required")
    try:
        bundle = get_auth_store(settings).pair_device(
            body.code,
            body.device_name,
            body.platform,
            settings,
        )
    except AuthError as exc:
        _raise_auth(exc)
    _no_store(response)
    return _bundle_payload(bundle)


@router.post("/v1/auth/refresh")
async def refresh_tokens(
    request: Request,
    response: Response,
    body: RefreshRequest | None = Body(default=None),
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Rotate a device refresh token and issue a fresh access token."""
    check_auth_limit(request)
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token and body is not None and body.refresh_token:
        token = body.refresh_token.strip()
    if not token:
        raise HTTPException(status_code=400, detail="Refresh token is required")
    try:
        bundle = get_auth_store(settings).rotate_refresh_token(token, settings)
    except AuthError as exc:
        _raise_auth(exc)
    _no_store(response)
    return _bundle_payload(bundle)


@router.post("/v1/auth/pair-code")
@router.post("/v1/auth/pairing-codes")
async def create_pairing_code(
    request: Request,
    response: Response,
    body: PairCodeRequest | None = Body(default=None),
    _: AuthContext = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Mint a short-lived single-use pairing code (operator/admin only)."""
    ttl = body.ttl_seconds if body and body.ttl_seconds is not None else settings.pairing_code_ttl_seconds
    pairing = get_auth_store(settings).create_pairing_code(ttl)
    _no_store(response)
    return {
        "code": pairing.code,
        "expires_in": pairing.ttl_seconds,
        "expires_at": iso_time(pairing.expires_at),
    }


@router.post("/v1/auth/session")
async def create_browser_session(
    request: Request,
    response: Response,
    body: SessionRequest | None = Body(default=None),
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Exchange an operator/device access credential for an HttpOnly session cookie."""
    check_auth_limit(request)
    credential = ""
    if authorization and authorization.lower().startswith("bearer "):
        credential = authorization[7:].strip()
    if not credential and body is not None and body.token:
        credential = body.token.strip()
    if not credential:
        raise HTTPException(status_code=401, detail="Credential required")
    store = get_auth_store(settings)
    context = store.validate_access_token(credential, settings)
    if context is None:
        raise HTTPException(status_code=401, detail="Invalid or expired credential")
    device_id = context.device_id if context.kind == "device" else None
    bundle = store.create_session(
        credential_kind=context.kind,
        device_id=device_id,
        ttl_seconds=settings.browser_session_ttl_seconds,
    )
    response.set_cookie(
        key=settings.session_cookie_name,
        value=bundle.session_token,
        max_age=bundle.ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="strict",
        path="/",
    )
    _no_store(response)
    return {
        "ok": True,
        "csrf_token": bundle.session.csrf_token,
        "expires_in": bundle.ttl_seconds,
        "expires_at": iso_time(bundle.session.expires_at),
        "session_id": bundle.session.session_id,
        "device_id": bundle.session.device_id,
    }


@router.get("/v1/auth/session")
async def read_browser_session(
    response: Response,
    session=Depends(require_browser_session),
) -> dict:
    _no_store(response)
    return {
        "authenticated": True,
        "csrf_token": session.csrf_token,
        "expires_in": max(0, int(session.expires_at - time.time())),
        "expires_at": iso_time(session.expires_at),
        "session_id": session.session_id,
        "device_id": session.device_id,
    }


@router.post("/v1/auth/logout")
async def logout(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Revoke the current browser session, or the paired device for bearer auth."""
    store = get_auth_store(settings)
    revoked_device: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if not token:
            raise HTTPException(status_code=401, detail="Invalid credential")
        if store.is_static_token(token, settings):
            # Static operator credentials are not revocable per session; clear
            # any browser cookie on this response and report success.
            pass
        else:
            device_id = store.device_id_for_credential(token)
            if not device_id:
                raise HTTPException(status_code=401, detail="Invalid credential")
            store.revoke_device(device_id)
            revoked_device = device_id
    else:
        cookie = request.cookies.get(settings.session_cookie_name, "")
        session = store.validate_session(cookie) if cookie else None
        if session is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        enforce_session_csrf(request, session, settings)
        store.revoke_session(cookie)
        revoked_device = session.device_id
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="strict",
    )
    _no_store(response)
    return {"ok": True, "revoked_device": revoked_device}


@router.post("/v1/auth/ws-ticket")
async def create_ws_ticket(
    response: Response,
    context: AuthContext = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Issue a random single-use, short-lived WebSocket ticket."""
    ticket, ttl = get_auth_store(settings).issue_ws_ticket(context, settings.ws_ticket_ttl_seconds)
    _no_store(response)
    return {"ticket": ticket, "expires_in": ttl}


@router.get("/v1/auth/device")
async def current_device(
    response: Response,
    context: AuthContext = Depends(require_device),
) -> dict:
    _no_store(response)
    return {
        "authenticated": True,
        "kind": context.kind,
        "device_id": context.device_id,
        "device_name": context.device_name,
        "session_id": context.session_id,
    }


@router.get("/v1/auth/devices")
async def list_devices(
    response: Response,
    _: AuthContext = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> dict:
    devices = get_auth_store(settings).list_devices()
    for device in devices:
        device["created_at"] = iso_time(device.get("created_at"))
        device["last_seen_at"] = iso_time(device.get("last_seen_at"))
        device["revoked_at"] = iso_time(device.get("revoked_at"))
    _no_store(response)
    return {"devices": devices}


@router.delete("/v1/auth/devices/{device_id}")
async def revoke_device(
    device_id: str,
    response: Response,
    _: AuthContext = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> dict:
    if not get_auth_store(settings).revoke_device(device_id):
        raise HTTPException(status_code=404, detail="Unknown device")
    _no_store(response)
    return {"ok": True, "device_id": device_id, "revoked": True}


def _safe_next(raw: str | None) -> str:
    value = (raw or "/calls").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value or "\r" in value or "\n" in value:
        return "/calls"
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return "/calls"
    return value


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_page(next: str | None = None) -> str:
    """Minimal browser login form. It contains no operator data.

    Credentials are exchanged once for an HttpOnly SameSite=Strict cookie and
    are never written to localStorage.
    """
    next_path = _safe_next(next)
    next_js = json.dumps(next_path).replace("</", "<\\/")
    escaped_next = html.escape(next_path, quote=True)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>J.A.R.V.I.S. Operator Sign In</title>
<style>
body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:radial-gradient(circle at 50% 0%, #0b2a3a, #04121b 50%, #02090f); color:#d7faff; font:14px/1.5 system-ui, sans-serif; }}
.card {{ width:min(420px, calc(100vw - 32px)); background:#071b26; border:1px solid #164154; border-radius:14px; padding:22px; box-shadow:0 0 32px rgba(49,230,255,.08); }}
h1 {{ margin:0 0 6px; color:#31e6ff; font-size:18px; letter-spacing:.12em; }}
.meta {{ color:#87a7b4; margin-bottom:16px; font-size:12px; }}
label {{ display:block; color:#9fefff; font-size:11px; letter-spacing:.1em; text-transform:uppercase; margin-bottom:6px; }}
input {{ width:100%; box-sizing:border-box; background:#04121b; color:#e6f8ff; border:1px solid #1d5d75; border-radius:8px; padding:10px 12px; font:inherit; }}
button {{ margin-top:12px; width:100%; background:#0d3a4d; color:#9fefff; border:1px solid #31e6ff; border-radius:8px; padding:10px 16px; font:inherit; cursor:pointer; }}
button:disabled {{ opacity:.5; cursor:wait; }}
#msg {{ margin-top:10px; min-height:20px; color:#ff8080; font-size:12px; }}
</style>
</head>
<body>
<div class="card">
<h1>J.A.R.V.I.S. OPERATOR ACCESS</h1>
<div class="meta">Enter a paired device access token or the server operator key. It is exchanged for a short-lived HttpOnly session cookie. Target: {escaped_next}</div>
<form id="form">
<label for="credential">Access credential</label>
<input id="credential" type="password" autocomplete="off" required>
<button id="submit" type="submit">Open operator console</button>
<div id="msg" role="status"></div>
</form>
</div>
<script>
const nextPath = {next_js};
const form = document.getElementById('form');
const input = document.getElementById('credential');
const button = document.getElementById('submit');
const msg = document.getElementById('msg');
form.addEventListener('submit', async (event) => {{
  event.preventDefault();
  const token = input.value.trim();
  if (!token) return;
  button.disabled = true;
  msg.textContent = '';
  try {{
    const response = await fetch('/v1/auth/session', {{
      method: 'POST',
      credentials: 'include',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ token }})
    }});
    if (!response.ok) {{
      let detail = 'Sign in failed';
      try {{ const body = await response.json(); detail = body.detail || detail; }} catch (_) {{}}
      throw new Error(detail);
    }}
    input.value = '';
    window.location.href = nextPath;
  }} catch (error) {{
    msg.textContent = error.message || 'Sign in failed';
    button.disabled = false;
  }}
}});
</script>
</body>
</html>"""
