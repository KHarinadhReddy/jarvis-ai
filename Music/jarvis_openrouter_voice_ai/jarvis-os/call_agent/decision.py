from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal

TELUGU_RE = re.compile(r"[\u0c00-\u0c7f]")
NameAction = Literal[
    "greet",
    "ask_name",
    "ask_purpose",
    "confirm_name",
    "connect_app",
    "announce_only",
    "take_message",
    "ask_callback",
    "answer",
    "reject",
    "end",
]

TELUGU_GOODBYE = ("ధన్యవాదాలు", "చూస్తాం", "బై", "వెళ్తాను", "ముగిద్దాం")
GOODBYE = ("goodbye", "bye", "hang up", "i have to go", "i've got to go", "that's all", "thank you bye")
URGENT = ("urgent", "emergency", "asap", "immediately", "తొందరగా", "అత్యవసరం", "వెంటనే")
CALLBACK = ("call back", "callback", "tell them", "leave a message", "take a message", "చెప్పండి", "సందేశం")
AFFIRM = ("yes", "yeah", "yep", "sure", "please", "అవును", "సరే", "చేయండి")
NEGATE = ("no", "nope", "not really", "లేదు", "వద్దు")

NAME_PATTERNS = (
    r"(?:my name is|this is|i am|i'm|it's)\s+([a-z][a-z .'-]{1,60})",
    r"నేను\s+([^\s,.!?]{2,40})",
    r"నా పేరు\s+([^\s,.!?]{2,40})",
)
# Words that signal the caller has moved on from saying their name.
NAME_STOP_WORDS = re.compile(
    r"\b(?:about|regarding|because|and|but|from|for|calling|call|the|this|that|need|want)\b",
    re.IGNORECASE,
)


@dataclass
class CallDecision:
    action: NameAction
    reply: str
    language: str
    reason: str
    caller_name: str = ""
    approved: bool = False
    end_call: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_language(text: str) -> str:
    """Return a real voice locale based on the script actually used by the caller."""
    return "te-IN" if TELUGU_RE.search(text or "") else "en-IN"


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def extract_name(text: str) -> str:
    for pattern in NAME_PATTERNS:
        match = re.search(pattern, text or "", re.IGNORECASE)
        if match:
            # A spoken name ends at punctuation or at a continuation word;
            # never absorb the rest of the sentence into a "name".
            raw = re.split(r"[.!?,;:]", str(match.group(1)))[0]
            stop = NAME_STOP_WORDS.search(raw)
            if stop is not None:
                raw = raw[: stop.start()]
            name = re.sub(r"\s+", " ", raw).strip(" .'\"-")
            if name and not NAME_STOP_WORDS.fullmatch(name):
                return name[:80]
    return ""


def _contains_any(text: str, words: tuple[str, ...]) -> bool:
    lowered = normalize(text)
    return any(word in lowered for word in words)


def classify_intent(text: str) -> str:
    if _contains_any(text, GOODBYE + TELUGU_GOODBYE):
        return "goodbye"
    if _contains_any(text, URGENT):
        return "urgent"
    if _contains_any(text, CALLBACK):
        return "callback"
    if _contains_any(text, AFFIRM):
        return "affirmative"
    if _contains_any(text, NEGATE):
        return "negative"
    if extract_name(text):
        return "identity"
    if len(normalize(text).split()) >= 3:
        return "purpose"
    return "unclear"


def is_approved_caller(caller: str, contacts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match by name or phone only. No fuzzy confidence is invented."""
    needle = normalize(caller)
    if not needle:
        return None
    for contact in contacts:
        if not contact.get("approved"):
            continue
        for field in ("name", "phone"):
            value = normalize(str(contact.get(field) or ""))
            if value and (value == needle or value in needle or needle in value):
                return contact
    return None


def greeting_for(rules: dict[str, Any], language: str | None = None) -> CallDecision:
    lang = language or str(rules.get("language") or "en-IN")
    if lang == "auto":
        lang = "en-IN"
    if lang.startswith("te"):
        text = str(rules.get("voice_greeting_te") or "").strip()
        reason = "configured Telugu greeting"
    else:
        text = str(rules.get("greeting") or "").strip()
        reason = "configured English greeting"
    if not text:
        text = "Hello, you've reached J.A.R.V.I.S. May I know who's calling?"
        reason = "built-in greeting because no rule was configured"
    return CallDecision("greet", text, lang, reason)


def _purpose_reply(language: str) -> str:
    if language.startswith("te"):
        return "ధన్యవాదాలు. ఈ కాల్ ఉద్దేశ్యం ఏమిటో చెప్పగలరా?"
    return "Thanks. What is this call about?"


def _message_reply(language: str) -> str:
    if language.startswith("te"):
        return "అర్థమైంది. మీ సందేశాన్ని నమోదు చేస్తాను. ఇంకేం చెప్పాలనుకుంటున్నారా?"
    return "Got it. I'll record that message. Is there anything else?"


def _callback_reply(language: str) -> str:
    if language.startswith("te"):
        return "ఖచ్చితంగా. వారికి మీ వివరాలు తెలియజేస్తాను. మీకు కాల్ చేయమని చెప్పాలా?"
    return "Understood. I'll leave the details. Should I ask them to call you back?"


def _end_reply(language: str) -> str:
    if language.startswith("te"):
        return "ధన్యవాదాలు. మంచి రోజు."
    return "Thanks for calling. Have a good day."


def _reject_reply(language: str) -> str:
    if language.startswith("te"):
        return "క్షమించండి, ఈ సమయంలో కాల్ అంగీకరించలేరు. ధన్యవాదాలు."
    return "Sorry, this call cannot be accepted right now. Thank you."


def decide_turn(
    text: str,
    rules: dict[str, Any],
    contacts: list[dict[str, Any]],
    *,
    stage: str = "purpose",
    caller_name: str = "",
) -> CallDecision:
    """Decide one conversational turn from observed speech and real rule data.

    This is a deterministic safety layer and fallback. The LLM may generate a
    more natural phrasing, but the action taken still comes from this function.
    """
    language = detect_language(text) if text else str(rules.get("language") or "en-IN")
    if language == "auto":
        language = "en-IN"
    intent = classify_intent(text)
    extracted = extract_name(text)
    caller = extracted or caller_name
    approved_contact = is_approved_caller(caller, contacts) if caller else None
    base = dict(caller_name=caller, approved=bool(approved_contact))

    if intent == "goodbye":
        return CallDecision(
            "end",
            _end_reply(language),
            language,
            "caller explicitly ended the conversation",
            end_call=True,
            **base,
        )

    policy = str(rules.get("unknown_policy") or "screen_and_take_message")
    if policy == "reject_politely" and not approved_contact:
        return CallDecision(
            "reject",
            _reject_reply(language),
            language,
            "unknown policy rejects unapproved callers",
            end_call=True,
            **base,
        )

    if stage == "greet" or intent == "unclear" and not caller:
        return CallDecision(
            "ask_name",
            "May I know who's calling?" if not language.startswith("te") else "మీ పేరు చెప్పగలరా?",
            language,
            "caller identity is not known yet",
            **base,
        )

    if approved_contact and extracted:
        action_raw = str(rules.get("approved_action") or "announce_and_connect_app")
        if action_raw == "announce_only":
            return CallDecision(
                "announce_only",
                f"Thanks {caller}. I'll let them know you called."
                if not language.startswith("te")
                else f"ధన్యవాదాలు {caller}. మీ కాల్ గురించి వారికి తెలియజేస్తాను.",
                language,
                f"approved contact matched rule {action_raw}",
                **base,
            )
        return CallDecision(
            "connect_app",
            f"Thanks {caller}. You're approved; I'll connect you to the app call."
            if not language.startswith("te")
            else f"ధన్యవాదాలు {caller}. మీరు అనుమతించబడ్డారు, యాప్ కాల్ కి కలుపుతాను.",
            language,
            f"approved contact matched rule {action_raw}",
            **base,
        )

    if intent == "urgent":
        return CallDecision(
            "take_message",
            _message_reply(language),
            language,
            "urgent unknown caller; message captured instead of claiming a transfer",
            **base,
        )

    if intent == "callback":
        return CallDecision(
            "ask_callback",
            _callback_reply(language),
            language,
            "caller requested callback or message",
            **base,
        )

    if intent == "identity" and not approved_contact:
        return CallDecision(
            "ask_purpose",
            _purpose_reply(language),
            language,
            "identity captured but caller is not approved; asking purpose",
            **base,
        )

    return CallDecision(
        "answer",
        _purpose_reply(language),
        language,
        "no deterministic rule matched; asking for purpose",
        **base,
    )


def ended_by_time(started_at: int, max_seconds: int, now: int | None = None) -> bool:
    if max_seconds <= 0:
        return False
    return int(now if now is not None else time.time()) - int(started_at) >= int(max_seconds)


def build_instructions(
    rules: dict[str, Any],
    contacts: list[dict[str, Any]],
    context: dict[str, Any] | None = None,
) -> str:
    context = context or {}
    approved = ", ".join(str(item.get("name") or item.get("phone")) for item in contacts if item.get("approved")) or "none"
    greeting = greeting_for(rules).reply
    purpose = str(context.get("purpose") or "").strip()
    contact = context.get("contact") if isinstance(context.get("contact"), dict) else {}
    expected = str(contact.get("name") or "").strip()
    record = bool(context.get("record", False))
    parts = [
        "You are J.A.R.V.I.S., a calm human-sounding phone assistant. ",
        "Speak in short natural sentences, allow interruptions, and never claim actions you did not perform. ",
        "Keep every reply to one or two short sentences. Do not monologue. ",
        "Answer within a few seconds of the caller speaking. Do not ask permission to speak, narrate, or add filler before the reply. ",
        "Match the caller's pace and stay quiet until they finish; then answer directly. ",
    ]
    if purpose:
        parts.append(
            f"This app-to-app call was requested for this purpose: {purpose[:300]}. "
            "Do not ask the caller for the purpose again unless it is unclear. "
        )
        if expected:
            parts.append(f"The expected app participant is {expected[:120]}. Do not claim a phone call was dialed. ")
    else:
        parts.append("First greet, then learn who is calling, then ask the purpose. ")
    parts.extend(
        [
            f"Use this greeting exactly once: {greeting}. ",
            "The greeting has already been spoken by your opening line, so never repeat it. ",
            f"Approved contacts for this local user: {approved}. ",
            f"Unknown caller policy: {rules.get('unknown_policy', 'screen_and_take_message')}. ",
            f"Approved contact action: {rules.get('approved_action', 'announce_and_connect_app')}. ",
            "You cannot dial normal phone numbers. If a caller needs a transfer, say that only app-to-app calls can be connected. ",
            f"Recording is {'enabled because the user explicitly consented' if record else 'off for this call'}. ",
            "Reply in the same language as the caller, English or Telugu. ",
            "Never invent names, facts, confidence scores, messages, or successful deliveries. ",
            "Use the provided tools for rules, contacts, messages, and decisions. ",
            "End naturally when the caller says goodbye.",
        ]
    )
    return "".join(parts)
