from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from typing import Deque
from urllib.parse import urlparse

from fastapi import Depends, Header, HTTPException, Request

from .auth import AuthContext, AuthStore, SessionContext, get_auth_store
from .config import Settings, get_settings

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _extract_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization[7:].strip()


def token_is_valid(token: str, settings: Settings) -> bool:
    """Accept an explicit static token or an active paired-device access token."""
    return get_auth_store(settings).token_is_valid(token, settings)


def _same_origin(request: Request, settings: Settings) -> bool:
    """Validate browser Origin/Referer for cookie-authenticated mutations."""
    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    host = (request.headers.get("host") or "").strip().lower()
    if not origin and not referer:
        # The per-session CSRF header is still required; non-browser clients
        # that omit Origin/Referer are accepted when they present it.
        return True
    source = origin or referer
    parsed = urlparse(source)
    source_host = (parsed.netloc or "").lower()
    if host and source_host and source_host == host:
        return True
    if origin and origin.rstrip("/") in {o.rstrip("/") for o in settings.origins}:
        return True
    if referer:
        # Referer includes a path; compare its origin against configured origins.
        ref_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        if ref_origin in {o.rstrip("/") for o in settings.origins}:
            return True
    return False


def enforce_session_csrf(request: Request, session: SessionContext, settings: Settings) -> None:
    """Require the per-session CSRF header and a same-origin browser source."""
    if request.method.upper() not in UNSAFE_METHODS:
        return
    supplied = (request.headers.get("x-csrf-token") or "").strip()
    if not supplied or not hmac.compare_digest(supplied, session.csrf_token):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    if not _same_origin(request, settings):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")


async def require_device(
    request: Request,
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    """Authenticate a paired device bearer token or a browser session cookie.

    Bearer tokens are used by the Android app; browser HUDs use the HttpOnly
    SameSite=Strict session cookie plus the per-session CSRF header for unsafe
    methods. A query-string token is never accepted here.
    """
    if authorization:
        token = _extract_bearer(authorization)
        context = get_auth_store(settings).validate_access_token(token, settings)
        if context is None:
            raise HTTPException(status_code=401, detail="Invalid or expired device token")
        return context

    cookie = request.cookies.get(settings.session_cookie_name, "")
    if cookie:
        session = get_auth_store(settings).validate_session(cookie)
        if session is not None:
            enforce_session_csrf(request, session, settings)
            return AuthContext(
                kind="session",
                device_id=session.device_id,
                device_name="browser-session",
                session_id=session.session_id,
                session_hash=session.token_hash,
                csrf_token=session.csrf_token,
                expires_at=session.expires_at,
            )
        raise HTTPException(status_code=401, detail="Invalid or expired browser session")

    raise HTTPException(status_code=401, detail="Authentication required")


async def require_browser_session(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SessionContext:
    """Require a valid browser cookie session (used by operator HTML pages)."""
    cookie = request.cookies.get(settings.session_cookie_name, "")
    session = get_auth_store(settings).validate_session(cookie) if cookie else None
    if session is None:
        raise HTTPException(status_code=401, detail="Browser session required")
    return session


async def require_admin(
    authorization: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    """Require the explicit operator/admin key (never a paired device token)."""
    configured = bool(settings.auth_admin_token or settings.device_token or settings.device_token_previous)
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="No admin credential configured. Set AUTH_ADMIN_TOKEN/DEVICE_TOKEN or use app.auth_cli.",
        )
    supplied = (x_admin_token or "").strip()
    if not supplied and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if not supplied or not AuthStore.is_admin_token(supplied, settings):
        raise HTTPException(status_code=401, detail="Invalid admin credential")
    return AuthContext(kind="static", device_id="admin", device_name="admin")


class SlidingWindowLimiter:
    """Small in-process limiter for a single-user local backend.

    For multi-user deployments, replace this with a Redis-backed limiter.
    """

    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = max(1, limit)
        self.window = window_seconds
        self._hits: dict[str, Deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self._hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


_startup_settings = get_settings()
tts_limiter = SlidingWindowLimiter(limit=_startup_settings.tts_rate_limit_per_minute)
chat_limiter = SlidingWindowLimiter(limit=_startup_settings.chat_rate_limit_per_minute)
upload_limiter = SlidingWindowLimiter(limit=_startup_settings.upload_rate_limit_per_minute)
auth_failure_limiter = SlidingWindowLimiter(limit=_startup_settings.auth_failure_rate_limit_per_minute)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "local"


def check_tts_limit(request: Request) -> None:
    if not tts_limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many speech requests; try again shortly")


def check_chat_limit(request: Request) -> None:
    if not chat_limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many chat requests; try again shortly")


def check_upload_limit(request: Request) -> None:
    if not upload_limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many upload requests; try again shortly")


def check_auth_limit(request: Request) -> None:
    if not auth_failure_limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many authentication attempts; try again shortly")
