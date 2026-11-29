import pytest

from app.call_store import CallStore
from app.config import Settings


def _supabase_settings() -> Settings:
    return Settings(
        supabase_url="https://example.supabase.co",
        supabase_service_key="test-service-key",
    )


@pytest.mark.asyncio
async def test_patch_write_targets_one_row(monkeypatch) -> None:
    store = CallStore(_supabase_settings())
    requests: list[tuple[str, str, dict | None, dict | None]] = []

    async def fake_rest(method, table, *, params=None, payload=None):
        requests.append((method, table, params, payload))
        return []

    monkeypatch.setattr(store, "_rest", fake_rest)

    await store._write("calls", {"id": "call-1", "status": "ended"}, match={"id": "call-1"})

    assert requests == [
        ("PATCH", "calls", {"id": "eq.call-1"}, {"id": "call-1", "status": "ended"})
    ]


@pytest.mark.asyncio
async def test_contact_upsert_keeps_conflict_target(monkeypatch) -> None:
    store = CallStore(_supabase_settings())
    requests: list[tuple[str, str, dict | None, dict | None]] = []

    async def fake_rest(method, table, *, params=None, payload=None):
        requests.append((method, table, params, payload))
        return []

    monkeypatch.setattr(store, "_rest", fake_rest)

    await store._write("call_contacts", {"id": "contact-1", "name": "Asha"})

    assert requests[0][:3] == ("POST", "call_contacts", {"on_conflict": "id"})


@pytest.mark.asyncio
async def test_delete_also_removes_remote_row_not_in_memory(monkeypatch) -> None:
    store = CallStore(_supabase_settings())
    requests: list[tuple[str, str, dict | None, dict | None]] = []

    async def fake_rest(method, table, *, params=None, payload=None):
        requests.append((method, table, params, payload))
        return []

    monkeypatch.setattr(store, "_rest", fake_rest)

    assert await store.delete_contact("contact-remote") is False
    assert requests == [("DELETE", "call_contacts", {"id": "eq.contact-remote"}, None)]
