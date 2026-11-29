from __future__ import annotations

import asyncio
import copy
import logging
import time
import uuid
from functools import lru_cache
from typing import Any

import httpx

from .config import Settings, get_settings

log = logging.getLogger("jarvis.calls.store")

OWNER_ID = "local-device"
ALLOWED_RULE_FIELDS = {
    "screening_enabled",
    "language",
    "greeting",
    "voice_greeting_te",
    "unknown_policy",
    "approved_action",
    "max_duration_seconds",
}


def _now() -> int:
    return int(time.time())


def _default_rules(settings: Settings) -> dict[str, Any]:
    return {
        "owner_id": OWNER_ID,
        "screening_enabled": settings.call_screening_enabled,
        "language": settings.call_language,
        "greeting": settings.call_greeting,
        "voice_greeting_te": settings.call_voice_greeting_te,
        "unknown_policy": "screen_and_take_message",
        "approved_action": "announce_and_connect_app",
        "max_duration_seconds": settings.call_max_duration_seconds,
        "updated_at": _now(),
    }


class CallStore:
    """Call rules, contacts, logs, and transcript events.

    Supabase Free is used through its REST API when configured. If it is not
    configured, or a request fails, the backend keeps honest local memory state
    and reports that in API responses. It never invents calls or messages.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        self._contacts: dict[str, dict[str, Any]] = {}
        self._rules = _default_rules(settings)
        self._calls: dict[str, dict[str, Any]] = {}
        self._events: dict[str, list[dict[str, Any]]] = {}

    @property
    def mode(self) -> str:
        return "supabase" if self.settings.supabase_configured else "memory"

    def _headers(self) -> dict[str, str]:
        key = self.settings.supabase_service_key
        return {
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _rest(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        if not self.settings.supabase_configured:
            raise RuntimeError("Supabase is not configured")
        url = f"{self.settings.supabase_url.rstrip('/')}/rest/v1/{table}"
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=payload,
            )
        if response.status_code >= 300:
            raise RuntimeError(f"Supabase {method} {table} failed: {response.status_code} {response.text[:200]}")
        if response.status_code == 204 or not response.content:
            return []
        return response.json()

    async def _write(
        self,
        table: str,
        payload: dict[str, Any],
        *,
        match: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Write to Supabase, then always mirror into memory for fast local reads."""
        if not self.settings.supabase_configured:
            return None
        try:
            if match is not None:
                # PostgREST needs an equality filter on PATCH. Without it a
                # Supabase REST update is rejected or can affect every row.
                params = {key: f"eq.{value}" for key, value in match.items()}
            elif table == "call_contacts":
                params = {"on_conflict": "id"}
            else:
                params = None
            result = await self._rest(
                "POST" if match is None else "PATCH",
                table,
                params=params,
                payload=payload,
            )
            return result[0] if isinstance(result, list) and result else None
        except Exception as exc:
            log.warning("Supabase write failed for %s; using memory fallback: %s", table, exc)
            return None

    # ---------- rules ----------

    async def get_rules(self) -> dict[str, Any]:
        if self.settings.supabase_configured:
            try:
                result = await self._rest(
                    "GET",
                    "call_rules",
                    params={"owner_id": f"eq.{OWNER_ID}", "select": "*", "limit": "1"},
                )
                if isinstance(result, list) and result:
                    merged = dict(self._rules)
                    merged.update(result[0])
                    self._rules = merged
            except Exception as exc:
                log.warning("Supabase rules read failed; using memory fallback: %s", exc)
        async with self._lock:
            return copy.deepcopy(self._rules)

    async def update_rules(self, updates: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            clean = {key: value for key, value in updates.items() if key in ALLOWED_RULE_FIELDS}
            self._rules.update(clean)
            self._rules["updated_at"] = _now()
            rules = copy.deepcopy(self._rules)
        await self._write("call_rules", rules, match={"owner_id": OWNER_ID})
        return rules

    # ---------- contacts ----------

    async def list_contacts(self) -> list[dict[str, Any]]:
        if self.settings.supabase_configured:
            try:
                result = await self._rest(
                    "GET",
                    "call_contacts",
                    params={"owner_id": f"eq.{OWNER_ID}", "select": "*", "order": "name.asc"},
                )
                if isinstance(result, list):
                    async with self._lock:
                        for row in result:
                            self._contacts[str(row.get("id"))] = row
            except Exception as exc:
                log.warning("Supabase contacts read failed; using memory fallback: %s", exc)
        async with self._lock:
            rows = copy.deepcopy(list(self._contacts.values()))
        return sorted(rows, key=lambda row: str(row.get("name", "")).lower())

    async def upsert_contact(self, contact: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        contact_id = str(contact.get("id") or uuid.uuid4().hex)
        row = {
            "id": contact_id,
            "owner_id": OWNER_ID,
            "name": str(contact.get("name", "")).strip()[:120],
            "phone": str(contact.get("phone", "")).strip()[:80],
            "relation": str(contact.get("relation", "")).strip()[:120],
            "approved": bool(contact.get("approved", True)),
            "notes": str(contact.get("notes", "")).strip()[:500],
            "updated_at": now,
        }
        if not row["name"]:
            raise ValueError("Contact name is required")
        async with self._lock:
            row["created_at"] = self._contacts.get(contact_id, {}).get("created_at", now)
            self._contacts[contact_id] = row
            saved = copy.deepcopy(row)
        await self._write("call_contacts", saved)
        return saved

    async def delete_contact(self, contact_id: str) -> bool:
        async with self._lock:
            existed = self._contacts.pop(contact_id, None) is not None
        if self.settings.supabase_configured:
            try:
                await self._rest("DELETE", "call_contacts", params={"id": f"eq.{contact_id}"})
            except Exception as exc:
                log.warning("Supabase contact delete failed: %s", exc)
        return existed

    # ---------- calls and events ----------

    async def create_call(self, call: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        call_id = str(call.get("id") or uuid.uuid4().hex)
        row = {
            "id": call_id,
            "owner_id": OWNER_ID,
            "room_name": str(call.get("room_name", "")),
            "mode": str(call.get("mode", "app")),
            "status": "starting",
            "direction": str(call.get("direction", "outbound")),
            "contact_id": call.get("contact_id"),
            "contact_name": str(call.get("contact_name", "")),
            "subject": str(call.get("subject", ""))[:300],
            "language": str(call.get("language", "auto")),
            "started_at": now,
            "ended_at": None,
            "duration_seconds": 0,
            "decisions": [],
            "metadata": call.get("metadata", {}),
        }
        async with self._lock:
            self._calls[call_id] = row
            self._events[call_id] = []
            saved = copy.deepcopy(row)
        await self._write("calls", saved)
        return saved

    async def get_call(self, call_id: str) -> dict[str, Any] | None:
        if self.settings.supabase_configured:
            try:
                result = await self._rest(
                    "GET",
                    "calls",
                    params={"id": f"eq.{call_id}", "owner_id": f"eq.{OWNER_ID}", "select": "*", "limit": "1"},
                )
                if isinstance(result, list) and result:
                    async with self._lock:
                        self._calls[call_id] = result[0]
            except Exception as exc:
                log.warning("Supabase call read failed; using memory fallback: %s", exc)
        async with self._lock:
            row = copy.deepcopy(self._calls.get(call_id))
        return row

    async def update_call(self, call_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        async with self._lock:
            row = self._calls.get(call_id)
            if row is None:
                return None
            allowed = {
                "status",
                "room_name",
                "contact_name",
                "subject",
                "ended_at",
                "duration_seconds",
                "decisions",
                "metadata",
            }
            row.update({key: value for key, value in updates.items() if key in allowed})
            if row.get("ended_at") and row.get("started_at"):
                row["duration_seconds"] = max(0, int(row["ended_at"]) - int(row["started_at"]))
            saved = copy.deepcopy(row)
        await self._write("calls", saved, match={"id": call_id})
        return saved

    async def list_calls(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.settings.supabase_configured:
            try:
                result = await self._rest(
                    "GET",
                    "calls",
                    params={
                        "owner_id": f"eq.{OWNER_ID}",
                        "select": "*",
                        "order": "started_at.desc",
                        "limit": str(limit),
                    },
                )
                if isinstance(result, list):
                    async with self._lock:
                        for row in result:
                            self._calls[str(row.get("id"))] = row
            except Exception as exc:
                log.warning("Supabase call list failed; using memory fallback: %s", exc)
        async with self._lock:
            rows = copy.deepcopy(list(self._calls.values()))
        rows.sort(key=lambda row: int(row.get("started_at") or 0), reverse=True)
        return rows[:limit]

    async def append_event(self, event: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        call_id = str(event.get("call_id") or "")
        if not call_id:
            raise ValueError("call_id is required")
        row = {
            "id": str(event.get("id") or uuid.uuid4().hex),
            "call_id": call_id,
            "owner_id": OWNER_ID,
            "type": str(event.get("type", "event"))[:60],
            "role": str(event.get("role", ""))[:40],
            "text": str(event.get("text", ""))[:4000],
            "data": event.get("data", {}),
            "created_at": event.get("created_at", now),
        }
        async with self._lock:
            self._events.setdefault(call_id, []).append(row)
            self._events[call_id] = self._events[call_id][-1000:]
            call = self._calls.get(call_id)
            if call is not None and row["type"] in {"transcript", "user_speech", "agent_speech"}:
                call.setdefault("transcript", []).append(
                    {"role": row["role"] or row["type"], "text": row["text"], "at": row["created_at"]}
                )
                call["transcript"] = call["transcript"][-500:]
            saved = copy.deepcopy(row)
        await self._write("call_events", saved)
        return saved

    async def list_events(self, call_id: str, limit: int = 200) -> list[dict[str, Any]]:
        if self.settings.supabase_configured:
            try:
                result = await self._rest(
                    "GET",
                    "call_events",
                    params={
                        "call_id": f"eq.{call_id}",
                        "select": "*",
                        "order": "created_at.asc",
                        "limit": str(limit),
                    },
                )
                if isinstance(result, list):
                    async with self._lock:
                        self._events[call_id] = result[-1000:]
            except Exception as exc:
                log.warning("Supabase event read failed; using memory fallback: %s", exc)
        async with self._lock:
            rows = copy.deepcopy(self._events.get(call_id, []))
        rows.sort(key=lambda row: int(row.get("created_at") or 0))
        return rows[-limit:]

    async def detail(self, call_id: str) -> dict[str, Any] | None:
        call = await self.get_call(call_id)
        if call is None:
            return None
        call["events"] = await self.list_events(call_id)
        return call


@lru_cache
def get_call_store() -> CallStore:
    """One store per process, backed by the same cached Settings object."""
    return CallStore(get_settings())
