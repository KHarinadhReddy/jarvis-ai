from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
import time
from typing import Any

import httpx
from dotenv import load_dotenv
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    RunContext,
    TurnHandlingOptions,
    cli,
    inference,
    room_io,
    text_transforms,
)
from livekit.agents.beta import EndCallTool
from livekit.agents.llm import function_tool

from decision import (
    build_instructions,
    classify_intent,
    decide_turn,
    detect_language,
    ended_by_time,
    greeting_for,
)

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("jarvis.call_agent")

AGENT_NAME = os.getenv("LIVEKIT_AGENT_NAME", "jarvis-call-agent")
BACKEND_URL = os.getenv("JARVIS_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
DEVICE_TOKEN = os.getenv("DEVICE_TOKEN", "jarvis-dev-token")


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {DEVICE_TOKEN}",
        "Content-Type": "application/json",
    }


# Building an SSL context costs ~1s and blocks the agent event loop if it
# happens during a call. Create it once at import time and reuse it for every
# backend request so the first reply is not delayed.
_SSL_CONTEXT = ssl.create_default_context()


async def backend_get(path: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0, verify=_SSL_CONTEXT) as client:
        response = await client.get(f"{BACKEND_URL}{path}", headers=_auth_headers())
        response.raise_for_status()
        return response.json()


async def backend_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0, verify=_SSL_CONTEXT) as client:
        response = await client.post(f"{BACKEND_URL}{path}", headers=_auth_headers(), json=payload)
        response.raise_for_status()
        return response.json()


async def report_event(call_id: str, event_type: str, text: str = "", role: str = "", data: dict[str, Any] | None = None) -> None:
    if not call_id:
        return
    try:
        await backend_post(
            "/v1/calls/events",
            {
                "call_id": call_id,
                "type": event_type,
                "role": role,
                "text": text[:4000],
                "data": data or {},
            },
        )
    except Exception as exc:
        log.warning(
            "Could not report %s to backend: %s",
            event_type,
            f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
        )


def _log_report_done(done: asyncio.Task[None], event_type: str) -> None:
    if done.cancelled():
        return
    error = done.exception()
    if error is None:
        log.debug("event task %s finished", event_type)
    else:
        log.warning("event task %s failed: %s: %s", event_type, type(error).__name__, error)


def safe_report(call_id: str, event_type: str, text: str = "", role: str = "", data: dict[str, Any] | None = None) -> None:
    task = asyncio.create_task(report_event(call_id, event_type, text, role, data))
    task.add_done_callback(lambda done: _log_report_done(done, event_type))


def room_metadata(ctx: JobContext) -> dict[str, Any]:
    """Read call metadata from room or dispatch metadata, without inventing values."""
    for source in (getattr(ctx.room, "metadata", None), getattr(getattr(ctx, "job", None), "metadata", None)):
        if not source:
            continue
        try:
            value = json.loads(str(source))
            if isinstance(value, dict):
                return value
        except (TypeError, ValueError):
            continue
    return {}


def room_call_id(ctx: JobContext) -> str:
    return str(room_metadata(ctx).get("call_id") or "")


def call_context(ctx: JobContext) -> dict[str, Any]:
    metadata = room_metadata(ctx)
    contact = metadata.get("contact")
    return {
        "mode": str(metadata.get("mode") or "app"),
        "language": str(metadata.get("language") or "auto"),
        "purpose": str(metadata.get("purpose") or metadata.get("subject") or "").strip(),
        "contact": contact if isinstance(contact, dict) else {},
        "record": bool(metadata.get("record", False)),
        "recording_consent": str(metadata.get("recording_consent") or "not_requested"),
    }


def _create_openrouter_llm():
    """Build the OpenRouter client once on the main thread.

    LiveKit Agents runs call entrypoints in job threads. Plugin instances must be
    created before those threads start, otherwise the configured OpenRouter key
    would be ignored and the worker would fall back to LiveKit inference.
    """
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from livekit.plugins import openai

        return openai.LLM.with_openrouter(
            model=os.getenv("CALL_MODEL", "nvidia/nemotron-3.5-super-vl:free"),
            api_key=api_key,
            fallback_models=[
                item.strip()
                for item in os.getenv(
                    "CALL_FALLBACK_MODELS",
                    "nvidia/nemotron-3-ultra-550b-a55b:free,google/gemma-4-31b-it:free",
                ).split(",")
                if item.strip()
            ],
            site_url=os.getenv("CALL_SITE_URL") or None,
            app_name="J.A.R.V.I.S. Free Call Assistant",
            temperature=0.5,
        )
    except Exception as exc:
        log.warning("OpenRouter LLM setup failed; using LiveKit inference: %s", exc)
        return None


_OPENROUTER_LLM = _create_openrouter_llm()


def build_llm():
    if _OPENROUTER_LLM is not None:
        return _OPENROUTER_LLM
    return inference.LLM(model=os.getenv("CALL_LIVEKIT_MODEL", "google/gemma-4-31b-it"))


class JarvisCallAgent(Agent):
    def __init__(
        self,
        call_id: str,
        rules: dict[str, Any],
        contacts: list[dict[str, Any]],
        ctx: JobContext,
        context: dict[str, Any] | None = None,
    ) -> None:
        self.call_id = call_id
        self.rules = rules
        self.contacts = contacts
        self.ctx = ctx
        self.context = context or {}
        self.purpose = str(self.context.get("purpose") or "").strip()
        self.turn_count = 0
        super().__init__(
            instructions=build_instructions(rules, contacts, self.context),
            tools=[EndCallTool()],
        )

    async def on_enter(self) -> None:
        language = str(self.context.get("language") or self.rules.get("language") or "en-IN")
        greeting = greeting_for(self.rules, language)
        safe_report(self.call_id, "call_status", role="system", data={"status": "active"})
        # One short opening only. generate_reply() here caused a duplicate
        # greeting and added a full LLM round-trip before the first audio.
        if self.purpose:
            opening = f"Hello, this is J.A.R.V.I.S. calling about {self.purpose[:220]}. Is now a good time?"
        else:
            opening = f"{greeting.reply} Who am I speaking with, and what is this about?"
        safe_report(self.call_id, "decision", role="jarvis", text=opening, data=greeting.to_dict())
        self.session.say(opening)
        safe_report(self.call_id, "agent_speech", opening, role="jarvis")

    @function_tool
    async def get_call_rules(self, context: RunContext) -> str:
        """Read the current real call rules for this device."""
        try:
            self.rules = await backend_get("/v1/calls/rules")
            return json.dumps(self.rules, ensure_ascii=False)
        except Exception as exc:
            return f"Rules are unavailable: {exc}. Do not guess."

    @function_tool
    async def lookup_contact(self, context: RunContext, name_or_phone: str) -> str:
        """Check whether a caller is in the approved contacts list."""
        try:
            response = await backend_get("/v1/calls/contacts")
            self.contacts = response.get("contacts") or []
            from decision import is_approved_caller

            match = is_approved_caller(name_or_phone, self.contacts)
            return json.dumps(match or {"approved": False, "name": name_or_phone[:80]}, ensure_ascii=False)
        except Exception as exc:
            return f"Contacts are unavailable: {exc}. Do not guess."

    @function_tool
    async def take_message(self, context: RunContext, caller_name: str, message: str) -> str:
        """Record a caller's message in the backend. Returns only the real result."""
        payload = {"caller_name": caller_name[:120], "message": message[:1000]}
        try:
            await backend_post(
                "/v1/calls/events",
                {
                    "call_id": self.call_id,
                    "type": "message",
                    "role": "caller",
                    "text": message[:1000],
                    "data": payload,
                },
            )
            return "Message recorded."
        except Exception as exc:
            return f"Message could not be recorded: {exc}. Say so honestly."

    @function_tool
    async def report_decision(self, context: RunContext, action: str, reason: str, caller_name: str = "") -> str:
        """Record the call decision. Use only actions enabled by the rules."""
        data = {"action": action[:60], "reason": reason[:300], "caller_name": caller_name[:120]}
        await report_event(self.call_id, "decision", role="jarvis", text=reason[:300], data=data)
        return "Decision recorded."

    @function_tool
    async def end_call_naturally(self, context: RunContext, reason: str) -> str:
        """Politely end the call after saying goodbye. Does not dial anyone."""
        await report_event(self.call_id, "call_status", role="system", data={"status": "ending", "reason": reason[:300]})
        return "Say one short goodbye sentence, then use the end call tool."


server = AgentServer()


@server.rtc_session(agent_name=AGENT_NAME)
async def entrypoint(ctx: JobContext) -> None:
    ctx.log_context_fields = {"room": ctx.room.name}
    call_id = room_call_id(ctx)
    context = call_context(ctx)
    # Room metadata can lag or be missing at job start, which made the agent
    # forget the purpose and ask for it again. The backend call record is
    # written at call start, so merge it in as the authoritative source.
    if call_id:
        try:
            stored = await backend_get(f"/v1/calls/{call_id}")
            meta = stored.get("metadata") if isinstance(stored, dict) else None
            if isinstance(meta, dict):
                merged = dict(meta)
                for key, value in context.items():
                    if value not in ("", None, {}):
                        merged[key] = value
                context = merged
        except Exception as exc:
            log.warning("Stored call context unavailable; using room metadata: %s", exc)
    record = bool(context.get("record", False))

    rules: dict[str, Any] = {}
    contacts: list[dict[str, Any]] = []
    try:
        rules = await backend_get("/v1/calls/rules")
        contacts = (await backend_get("/v1/calls/contacts")).get("contacts") or []
    except Exception as exc:
        log.warning("Backend rules unavailable; using safe local defaults: %s", exc)

    session = AgentSession(
        stt=inference.STT(
            model=os.getenv("CALL_STT_MODEL", "deepgram/flux-general-multi"),
            language=os.getenv("CALL_STT_LANGUAGE", "multi"),
        ),
        llm=build_llm(),
        tts=inference.TTS(
            model=os.getenv("CALL_TTS_MODEL", "cartesia/sonic-3"),
            voice=os.getenv("CALL_TTS_VOICE", "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"),
            fallback=[{"model": "rime/coda", "voice": "astra"}],
        ),
        turn_handling=TurnHandlingOptions(
            endpointing={"mode": "dynamic", "min_delay": 0.25, "max_delay": 0.9},
            interruption={"resume_false_interruption": True, "false_interruption_timeout": 1.0},
            preemptive_generation={"enabled": True, "preemptive_tts": True, "max_retries": 2},
        ),
        aec_warmup_duration=3.0,
        tts_text_transforms=["filter_emoji", "filter_markdown", text_transforms.replace({"J.A.R.V.I.S.": "<<ˈ|dʒ|ɑː|r|v|ɪ|s>>"})],
        stt_context_options={
            "keyterms": ["J.A.R.V.I.S.", "Telugu", "call assistant"],
            "keyterm_detection": {"enabled": True, "turn_interval": 1},
        },
    )

    @session.on("user_input_transcribed")
    def on_transcript(event) -> None:
        if not getattr(event, "is_final", False):
            return
        text = str(getattr(event, "transcript") or "")
        if not text:
            return
        safe_report(call_id, "user_speech", text, role="caller")
        decision = decide_turn(
            text,
            rules,
            contacts,
            stage="purpose",
            caller_name="",
        )
        safe_report(call_id, "decision", text=decision.reply, data=decision.to_dict())
        if decision.end_call:
            # generate_reply is synchronous in LiveKit Agents 1.9.0 and returns
            # a SpeechHandle; wrapping it in create_task would raise TypeError.
            session.generate_reply(
                instructions="End the call naturally in the caller's language with one short goodbye."
            )

    @session.on("conversation_item_added")
    def on_item(event) -> None:
        item = getattr(event, "item", None)
        if getattr(item, "role", "") != "assistant":
            return
        content = getattr(item, "content", "")
        if isinstance(content, list):
            text = "".join(str(getattr(part, "text", "")) for part in content)
        else:
            text = str(content or "")
        if text.strip():
            safe_report(call_id, "agent_speech", text[:4000], role="jarvis")

    async def shutdown() -> None:
        safe_report(call_id, "call_status", role="system", data={"status": "ended"})
        try:
            await backend_post(
                "/v1/calls/events",
                {
                    "call_id": call_id,
                    "type": "call_end",
                    "role": "system",
                    "text": "Agent session ended",
                },
            )
        except Exception as exc:
            log.info("Could not report call end: %s", exc)

    ctx.add_shutdown_callback(shutdown)

    safe_report(
        call_id,
        "recording_status",
        role="system",
        data={
            "enabled": record,
            "consent": "explicit" if record else "not_requested",
        },
    )
    # LiveKit Agents 1.9 defaults record=True; keep it explicit so an app call
    # is never recorded unless the user consented in the request metadata.
    await session.start(
        agent=JarvisCallAgent(call_id, rules, contacts, ctx, context),
        room=ctx.room,
        record=record,
    )

    max_seconds = int(rules.get("max_duration_seconds") or 600)
    if max_seconds > 0 and call_id:
        started_at = int(time.time())

        async def time_limit() -> None:
            await asyncio.sleep(min(max_seconds, 3600))
            if ended_by_time(started_at, max_seconds):
                handle = session.say("I'm going to let you go now. Thanks for calling.")
                try:
                    await handle.wait_for_playout()
                except Exception as exc:
                    log.info("Goodbye playout skipped: %s", exc)
                ctx.shutdown("call time limit reached")

        asyncio.create_task(time_limit())


if __name__ == "__main__":
    cli.run_app(server)
