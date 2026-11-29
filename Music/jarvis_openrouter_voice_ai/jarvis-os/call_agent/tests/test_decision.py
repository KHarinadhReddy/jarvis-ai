from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decision import (  # noqa: E402
    build_instructions,
    decide_turn,
    detect_language,
    ended_by_time,
    extract_name,
    greeting_for,
    is_approved_caller,
)

RULES = {
    "language": "auto",
    "greeting": "Hello, you've reached J.A.R.V.I.S.",
    "voice_greeting_te": "నమస్కారం, మీరు జే.ఆర్.వి.ఎస్. కి కాల్ చేస్తున్నారు.",
    "unknown_policy": "screen_and_take_message",
    "approved_action": "announce_and_connect_app",
    "max_duration_seconds": 600,
}

CONTACTS = [
    {"name": "Asha Rao", "phone": "+919000000000", "approved": True},
    {"name": "Unknown", "phone": "+911111111111", "approved": False},
]


def test_language_detection_is_script_based():
    assert detect_language("ధన్యవాదాలు") == "te-IN"
    assert detect_language("Thank you") == "en-IN"


def test_name_extraction_does_not_invent_a_name():
    assert extract_name("My name is Asha Rao. I'm calling about work.") == "Asha Rao"
    assert extract_name("Hello there") == ""


def test_approved_contact_is_matched_from_real_list_only():
    match = is_approved_caller("Asha Rao", CONTACTS)
    assert match is not None and match["approved"] is True
    assert is_approved_caller("Random Person", CONTACTS) is None
    assert is_approved_caller("Unknown", CONTACTS) is None


def test_greeting_comes_from_rules():
    assert greeting_for(RULES, "en-IN").reply == RULES["greeting"]
    assert greeting_for(RULES, "te-IN").reply == RULES["voice_greeting_te"]


def test_unknown_caller_is_screened_not_claimed_as_approved():
    decision = decide_turn("My name is Ravi. I need to discuss the schedule.", RULES, CONTACTS)
    assert decision.approved is False
    assert decision.action in {"ask_purpose", "answer", "ask_callback"}
    assert "connect" not in decision.reply.lower()


def test_approved_caller_gets_app_connect_action():
    decision = decide_turn("This is Asha Rao about the schedule.", RULES, CONTACTS)
    assert decision.approved is True
    assert decision.action == "connect_app"
    assert "app" in decision.reply.lower()


def test_goodbye_ends_naturally():
    decision = decide_turn("Thank you, goodbye.", RULES, CONTACTS)
    assert decision.end_call is True
    assert decision.action == "end"


def test_reject_policy_ends_politely_for_unknown_caller():
    rules = dict(RULES, unknown_policy="reject_politely")
    decision = decide_turn("My name is Ravi.", rules, CONTACTS)
    assert decision.end_call is True
    assert decision.action == "reject"


def test_telugu_turn_stays_in_telugu():
    decision = decide_turn("నేను రవి. షెడ్యూల్ గురించి చెప్పాలి.", RULES, CONTACTS)
    assert decision.language == "te-IN"
    assert any("\u0c00" <= ch <= "\u0c7f" for ch in decision.reply)


def test_time_limit_uses_real_elapsed_time():
    assert ended_by_time(100, 10, now=110) is True
    assert ended_by_time(100, 10, now=109) is False


def test_instructions_do_not_claim_phone_dialing():
    instructions = build_instructions(RULES, CONTACTS)
    assert "cannot dial normal phone numbers" in instructions
    assert "Never invent" in instructions


def test_instructions_use_real_call_context():
    context = {
        "purpose": "Discuss the Friday schedule",
        "contact": {"name": "Asha Rao"},
        "record": True,
    }
    instructions = build_instructions(RULES, CONTACTS, context)
    assert "Discuss the Friday schedule" in instructions
    assert "expected app participant is Asha Rao" in instructions
    assert "explicitly consented" in instructions
