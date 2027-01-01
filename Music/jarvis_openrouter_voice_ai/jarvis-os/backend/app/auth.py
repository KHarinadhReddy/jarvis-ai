"""Device pairing, rotating tokens, browser sessions, and WebSocket tickets.

This module is deliberately dependency-free (stdlib only) so it is easy to
audit. Raw bearer tokens, refresh tokens, pairing codes, browser session
cookies and WebSocket tickets are never stored on disk: only their SHA-256
hashes are kept in the registry. The registry can be persisted to a JSON file
with mode 0600 for the single-user OCI deployment.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings

log = logging.getLogger("jarvis.auth")

ACCESS_PREFIX = "jv_at_"
REFRESH_PREFIX = "jv_rt_"
SESSION_PREFIX = "jv_sess_"
TICKET_PREFIX = "jv_ws_"
DEVICE_PREFIX = "dev_"
SESSION_ID_PREFIX = "sess_"

_STATE_KEYS = (
    "devices",
    "access_tokens",
    "refresh_tokens",
    "pairing_codes",
    "sessions",
    "ws_tickets",
)


class AuthError(Exception):
    """Structured authentication failure safe to return to a client."""

    def __init__(self, message: str, status_code: int = 401, code: str = "unauthorized") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class AuthContext:
    kind: str  # "static" | "device" | "session"
    device_id: str | None = None
    device_name: str = ""
    session_id: str | None = None
    session_hash: str | None = None
    csrf_token: str | None = None
    expires_at: float | None = None


@dataclass(frozen=True)
class SessionContext:
    session_id: str
    auth_kind: str
    device_id: str | None
    csrf_token: str
    created_at: float
    expires_at: float
    token_hash: str


@dataclass(frozen=True)
class SessionBundle:
    session_token: str
    session: SessionContext
    ttl_seconds: int


@dataclass(frozen=True)
class TicketContext:
    auth_kind: str
    device_id: str | None
    session_id: str | None


@dataclass(frozen=True)
class TokenBundle:
    device_id: str
    device_name: str
    access_token: str
    refresh_token: str
    access_expires_at: float
    refresh_expires_at: float
    access_ttl_seconds: int
    refresh_ttl_seconds: int


@dataclass(frozen=True)
class PairingCode:
    code: str
    expires_at: float
    ttl_seconds: int


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_pairing_code(raw: str) -> str:
    return re.sub(r"[\s-]", "", (raw or "").strip())


def _new_secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


class AuthStore:
    """In-process auth registry with optional atomic JSON persistence."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path: Path | None = Path(path).expanduser() if path else None
        self._lock = threading.RLock()
        self._state: dict[str, dict[str, Any]] = {key: {} for key in _STATE_KEYS}
        if self.path is not None:
            self._load()

    # ------------------------------------------------------------------ storage
    def reset(self) -> None:
        with self._lock:
            self._state = {key: {} for key in _STATE_KEYS}
            self._save_locked()

    def _load(self) -> None:
        assert self.path is not None
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning("Could not read auth state %s: %s", self.path, exc)
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("auth state is not an object")
            for key in _STATE_KEYS:
                value = data.get(key, {})
                if not isinstance(value, dict):
                    raise ValueError(f"auth state field {key} is not an object")
                self._state[key] = value
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Ignoring unreadable auth state %s: %s", self.path, exc)
            self._state = {key: {} for key in _STATE_KEYS}

    def _save_locked(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}")
            payload = json.dumps(self._state, separators=(",", ":"), sort_keys=True)
            tmp.write_text(payload, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            # Keep serving from memory rather than failing auth closed on a
            # transient disk error; the operator sees the warning in logs.
            log.warning("Could not persist auth state %s: %s", self.path, exc)

    def _prune_locked(self, now: float) -> bool:
        changed = False
        for bucket in ("access_tokens", "refresh_tokens", "sessions", "ws_tickets", "pairing_codes"):
            store = self._state[bucket]
            dead = [key for key, rec in store.items() if float(rec.get("expires_at", 0)) <= now]
            for key in dead:
                del store[key]
                changed = True
        return changed

    # ------------------------------------------------------------ static tokens
    @staticmethod
    def is_static_token(token: str, settings: Settings) -> bool:
        if not token:
            return False
        for candidate in (settings.device_token, settings.device_token_previous):
            if candidate and hmac.compare_digest(token, candidate):
                return True
        return False

    @staticmethod
    def is_admin_token(token: str, settings: Settings) -> bool:
        if not token:
            return False
        if settings.auth_admin_token and hmac.compare_digest(token, settings.auth_admin_token):
            return True
        return AuthStore.is_static_token(token, settings)

    # ----------------------------------------------------------- pairing codes
    def create_pairing_code(self, ttl_seconds: int) -> PairingCode:
        ttl = max(30, int(ttl_seconds))
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            active = self._state["pairing_codes"]
            code = ""
            for _ in range(20):
                candidate = f"{secrets.randbelow(10 ** 8):08d}"
                if _hash(candidate) not in active:
                    code = candidate
                    break
            if not code:
                raise AuthError("Could not generate a pairing code", status_code=503, code="pairing_busy")
            expires_at = now + ttl
            active[_hash(code)] = {
                "created_at": now,
                "expires_at": expires_at,
                "used_at": None,
                "device_id": None,
            }
            self._save_locked()
        return PairingCode(code=code, expires_at=expires_at, ttl_seconds=ttl)

    def pair_device(
        self,
        code: str,
        device_name: str,
        platform: str,
        settings: Settings,
    ) -> TokenBundle:
        normalized = normalize_pairing_code(code)
        if not re.fullmatch(r"\d{8}", normalized):
            raise AuthError("Invalid or expired pairing code", code="invalid_pairing_code")
        now = time.time()
        with self._lock:
            pruned = self._prune_locked(now)
            record = self._state["pairing_codes"].get(_hash(normalized))
            if record is None:
                if pruned:
                    self._save_locked()
                raise AuthError("Invalid or expired pairing code", code="invalid_pairing_code")
            if record.get("used_at") is not None:
                raise AuthError("Pairing code has already been used", code="pairing_code_used")
            if float(record.get("expires_at", 0)) <= now:
                del self._state["pairing_codes"][_hash(normalized)]
                self._save_locked()
                raise AuthError("Pairing code has expired", code="pairing_code_expired")

            device_id = DEVICE_PREFIX + secrets.token_hex(8)
            clean_name = (device_name or "Android device").strip()[:80] or "Android device"
            clean_platform = (platform or "android").strip()[:32] or "android"
            self._state["devices"][device_id] = {
                "device_id": device_id,
                "name": clean_name,
                "platform": clean_platform,
                "created_at": now,
                "last_seen_at": now,
                "revoked_at": None,
            }
            record["used_at"] = now
            record["device_id"] = device_id
            bundle = self._issue_tokens_locked(device_id, clean_name, settings)
            self._save_locked()
            return bundle

    # ------------------------------------------------------------------ tokens
    def _issue_access_locked(self, device_id: str, settings: Settings) -> tuple[str, float]:
        raw = _new_secret(ACCESS_PREFIX)
        now = time.time()
        expires_at = now + int(settings.access_token_ttl_seconds)
        self._state["access_tokens"][_hash(raw)] = {
            "device_id": device_id,
            "created_at": now,
            "expires_at": expires_at,
            "revoked_at": None,
        }
        return raw, expires_at

    def _issue_refresh_locked(self, device_id: str, settings: Settings) -> tuple[str, float]:
        raw = _new_secret(REFRESH_PREFIX)
        now = time.time()
        expires_at = now + int(settings.refresh_token_ttl_seconds)
        self._state["refresh_tokens"][_hash(raw)] = {
            "device_id": device_id,
            "created_at": now,
            "expires_at": expires_at,
            "revoked_at": None,
            "rotated_at": None,
        }
        return raw, expires_at

    def _issue_tokens_locked(self, device_id: str, device_name: str, settings: Settings) -> TokenBundle:
        access_token, access_expires_at = self._issue_access_locked(device_id, settings)
        refresh_token, refresh_expires_at = self._issue_refresh_locked(device_id, settings)
        return TokenBundle(
            device_id=device_id,
            device_name=device_name,
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_at=access_expires_at,
            refresh_expires_at=refresh_expires_at,
            access_ttl_seconds=int(settings.access_token_ttl_seconds),
            refresh_ttl_seconds=int(settings.refresh_token_ttl_seconds),
        )

    def validate_access_token(self, token: str, settings: Settings) -> AuthContext | None:
        if not token:
            return None
        if self.is_static_token(token, settings):
            return AuthContext(kind="static", device_id="static", device_name="operator")
        now = time.time()
        with self._lock:
            pruned = self._prune_locked(now)
            record = self._state["access_tokens"].get(_hash(token))
            if record is None:
                if pruned:
                    self._save_locked()
                return None
            if record.get("revoked_at") is not None or float(record.get("expires_at", 0)) <= now:
                return None
            device_id = str(record.get("device_id") or "")
            device = self._state["devices"].get(device_id)
            if device is None or device.get("revoked_at") is not None:
                return None
            name = str(device.get("name") or "")
            # Update last-seen at most once a minute to avoid a disk write per request.
            last_seen = float(device.get("last_seen_at", 0))
            if now - last_seen > 60:
                device["last_seen_at"] = now
                pruned = True
            if pruned:
                self._save_locked()
            return AuthContext(
                kind="device",
                device_id=device_id,
                device_name=name,
                expires_at=float(record.get("expires_at", 0)),
            )

    def token_is_valid(self, token: str, settings: Settings) -> bool:
        return self.validate_access_token(token, settings) is not None

    def rotate_refresh_token(self, refresh_token: str, settings: Settings) -> TokenBundle:
        raw = (refresh_token or "").strip()
        if not raw:
            raise AuthError("Missing refresh token", code="missing_refresh_token")
        now = time.time()
        with self._lock:
            pruned = self._prune_locked(now)
            key = _hash(raw)
            record = self._state["refresh_tokens"].get(key)
            if record is None:
                if pruned:
                    self._save_locked()
                raise AuthError("Invalid refresh token", code="invalid_refresh_token")
            device_id = str(record.get("device_id") or "")
            if record.get("revoked_at") is not None:
                # Reuse of a rotated or logged-out refresh token: revoke the
                # whole device as a theft-containment measure.
                if device_id:
                    self._revoke_device_locked(device_id, now)
                self._save_locked()
                raise AuthError("Refresh token reused or revoked; device revoked", code="refresh_token_reuse")
            if float(record.get("expires_at", 0)) <= now:
                del self._state["refresh_tokens"][key]
                self._save_locked()
                raise AuthError("Refresh token expired", code="refresh_token_expired")
            device = self._state["devices"].get(device_id)
            if device is None or device.get("revoked_at") is not None:
                self._save_locked()
                raise AuthError("Device has been revoked", code="device_revoked")
            record["revoked_at"] = now
            record["rotated_at"] = now
            device["last_seen_at"] = now
            name = str(device.get("name") or "")
            bundle = self._issue_tokens_locked(device_id, name, settings)
            self._save_locked()
            return bundle

    def device_id_for_credential(self, token: str) -> str | None:
        """Return the device bound to an access/refresh token, even if expired."""
        if not token:
            return None
        with self._lock:
            key = _hash(token)
            for bucket in ("access_tokens", "refresh_tokens"):
                record = self._state[bucket].get(key)
                if record:
                    return str(record.get("device_id") or "") or None
        return None

    def revoke_device(self, device_id: str) -> bool:
        now = time.time()
        with self._lock:
            exists = device_id in self._state["devices"]
            if not exists:
                return False
            self._revoke_device_locked(device_id, now)
            self._save_locked()
            return True

    def _revoke_device_locked(self, device_id: str, now: float) -> None:
        device = self._state["devices"].get(device_id)
        if device is not None and device.get("revoked_at") is None:
            device["revoked_at"] = now
        for bucket in ("access_tokens", "refresh_tokens"):
            for record in self._state[bucket].values():
                if record.get("device_id") == device_id and record.get("revoked_at") is None:
                    record["revoked_at"] = now
        for record in self._state["sessions"].values():
            if record.get("device_id") == device_id and record.get("revoked_at") is None:
                record["revoked_at"] = now
        for record in self._state["ws_tickets"].values():
            if record.get("device_id") == device_id and record.get("used_at") is None:
                record["used_at"] = now

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked(time.time())
            result = []
            for device_id, device in self._state["devices"].items():
                result.append(
                    {
                        "device_id": device_id,
                        "name": device.get("name", ""),
                        "platform": device.get("platform", ""),
                        "created_at": device.get("created_at"),
                        "last_seen_at": device.get("last_seen_at"),
                        "revoked_at": device.get("revoked_at"),
                        "active": device.get("revoked_at") is None,
                    }
                )
            result.sort(key=lambda row: float(row.get("created_at") or 0))
            return result

    # ---------------------------------------------------------------- sessions
    def create_session(
        self,
        credential_kind: str,
        device_id: str | None,
        ttl_seconds: int,
    ) -> SessionBundle:
        ttl = max(60, int(ttl_seconds))
        now = time.time()
        raw = _new_secret(SESSION_PREFIX)
        csrf = secrets.token_urlsafe(32)
        session_id = SESSION_ID_PREFIX + secrets.token_hex(8)
        expires_at = now + ttl
        session = SessionContext(
            session_id=session_id,
            auth_kind=credential_kind,
            device_id=device_id,
            csrf_token=csrf,
            created_at=now,
            expires_at=expires_at,
            token_hash=_hash(raw),
        )
        with self._lock:
            self._prune_locked(now)
            self._state["sessions"][session.token_hash] = {
                "session_id": session_id,
                "auth_kind": credential_kind,
                "device_id": device_id,
                "csrf_token": csrf,
                "created_at": now,
                "expires_at": expires_at,
                "revoked_at": None,
            }
            self._save_locked()
        return SessionBundle(session_token=raw, session=session, ttl_seconds=ttl)

    def validate_session(self, session_token: str) -> SessionContext | None:
        if not session_token:
            return None
        now = time.time()
        with self._lock:
            pruned = self._prune_locked(now)
            record = self._state["sessions"].get(_hash(session_token))
            if record is None:
                if pruned:
                    self._save_locked()
                return None
            if record.get("revoked_at") is not None or float(record.get("expires_at", 0)) <= now:
                return None
            device_id = record.get("device_id")
            if device_id:
                device = self._state["devices"].get(str(device_id))
                if device is None or device.get("revoked_at") is not None:
                    return None
            return SessionContext(
                session_id=str(record.get("session_id") or ""),
                auth_kind=str(record.get("auth_kind") or "static"),
                device_id=str(device_id) if device_id else None,
                csrf_token=str(record.get("csrf_token") or ""),
                created_at=float(record.get("created_at") or 0),
                expires_at=float(record.get("expires_at") or 0),
                token_hash=_hash(session_token),
            )

    def revoke_session(self, session_token: str) -> bool:
        if not session_token:
            return False
        now = time.time()
        with self._lock:
            key = _hash(session_token)
            record = self._state["sessions"].get(key)
            if record is None:
                return False
            if record.get("revoked_at") is None:
                record["revoked_at"] = now
            for ticket in self._state["ws_tickets"].values():
                if ticket.get("session_hash") == key and ticket.get("used_at") is None:
                    ticket["used_at"] = now
            self._save_locked()
            return True

    # ----------------------------------------------------------- WS tickets
    def issue_ws_ticket(self, context: AuthContext, ttl_seconds: int) -> tuple[str, int]:
        ttl = max(5, int(ttl_seconds))
        now = time.time()
        raw = _new_secret(TICKET_PREFIX)
        with self._lock:
            self._prune_locked(now)
            self._state["ws_tickets"][_hash(raw)] = {
                "auth_kind": context.kind,
                "device_id": context.device_id if context.kind == "device" else None,
                "session_hash": context.session_hash,
                "session_id": context.session_id,
                "created_at": now,
                "expires_at": now + ttl,
                "used_at": None,
            }
            self._save_locked()
        return raw, ttl

    def consume_ws_ticket(self, ticket: str) -> TicketContext | None:
        raw = (ticket or "").strip()
        if not raw:
            return None
        now = time.time()
        with self._lock:
            pruned = self._prune_locked(now)
            key = _hash(raw)
            record = self._state["ws_tickets"].get(key)
            if record is None:
                if pruned:
                    self._save_locked()
                return None
            if record.get("used_at") is not None or float(record.get("expires_at", 0)) <= now:
                return None
            auth_kind = str(record.get("auth_kind") or "")
            if auth_kind == "device":
                device = self._state["devices"].get(str(record.get("device_id") or ""))
                if device is None or device.get("revoked_at") is not None:
                    return None
            elif auth_kind == "session":
                session_hash = str(record.get("session_hash") or "")
                session = self._state["sessions"].get(session_hash)
                if (
                    session is None
                    or session.get("revoked_at") is not None
                    or float(session.get("expires_at", 0)) <= now
                ):
                    return None
            # Single-use: invalidate immediately, whether or not the caller
            # completes the WebSocket setup.
            record["used_at"] = now
            self._save_locked()
            return TicketContext(
                auth_kind=auth_kind,
                device_id=record.get("device_id"),
                session_id=record.get("session_id"),
            )


_STORES: dict[str, AuthStore] = {}
_STORES_LOCK = threading.Lock()


def get_auth_store(settings: Settings | None = None) -> AuthStore:
    key = str(Path(settings.auth_state_path).expanduser()) if settings and settings.auth_state_path else "<memory>"
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = AuthStore(settings.auth_state_path if settings and settings.auth_state_path else None)
            _STORES[key] = store
        return store


def reset_auth_state_for_tests(settings: Settings | None = None) -> None:
    get_auth_store(settings).reset()


def iso_time(value: Any) -> str | None:
    if value is None:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
