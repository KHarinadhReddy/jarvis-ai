from app.routes.calls import build_call_summary, build_invite_url


def test_invite_url_keeps_token_in_fragment():
    url = build_invite_url(
        call_id="call-1",
        room_name="jarvis-1",
        livekit_url="wss://example.livekit.cloud",
        token="header.payload.signature",
        identity="jarvis-guest-1",
        contact_name="Asha Rao",
        subject="Discuss schedule",
        record=True,
    )

    assert url.startswith("jarvis://call/call-1?")
    assert "#token=header.payload.signature" in url
    assert "token=" not in url.split("#", 1)[0]
    assert "subject=Discuss%20schedule" in url


def test_summary_uses_stored_facts_only():
    call = {
        "id": "call-1",
        "contact_name": "Asha Rao",
        "subject": "Discuss schedule",
        "status": "ended",
        "duration_seconds": 42,
        "metadata": {"record": False, "recording_consent": "not_requested"},
    }
    events = [
        {
            "type": "user_speech",
            "role": "caller",
            "text": "The schedule moved to Friday.",
            "created_at": 100,
        },
        {
            "type": "agent_speech",
            "role": "jarvis",
            "text": "Understood.",
            "created_at": 101,
        },
    ]

    summary = build_call_summary(call, events)

    assert summary["contact_name"] == "Asha Rao"
    assert summary["purpose"] == "Discuss schedule"
    assert summary["recording"]["enabled"] is False
    assert "schedule moved to Friday" in summary["explanation"]
    assert "Recording stayed off" in summary["explanation"]
    assert "No AI claims" in summary["note"]
