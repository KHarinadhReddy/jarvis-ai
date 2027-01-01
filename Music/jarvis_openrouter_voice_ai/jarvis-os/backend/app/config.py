from __future__ import annotations

import os
from functools import lru_cache
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "J.A.R.V.I.S. Backend"
    version: str = "0.1.0"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "nvidia/nemotron-3.5-super-vl:free"

    # Groq's OpenAI-compatible endpoint. Free and very fast, used as the first
    # fallback when the selected OpenRouter model is rate-limited. Model IDs are
    # prefixed with ``groq/`` inside JARVIS so routing is unambiguous.
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Qwen is the fastest content model on Groq's free tier. The gpt-oss models
    # are kept as the tool-capable route because Qwen's tool-call format is
    # rejected by Groq's function-calling endpoint.
    groq_model: str = "qwen/qwen3.8-27b"
    groq_tool_model: str = "openai/gpt-oss-120b"
    groq_fallback_models: Annotated[list[str], NoDecode] = [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    ]
    # Free Whisper endpoint used by the call agent through the backend proxy.
    groq_stt_model: str = "whisper-large-v3-turbo"

    # Voice turns get a short first-token budget. If the selected model is slow,
    # the backend moves to Groq instead of making the user wait for a full reply.
    voice_first_token_timeout_seconds: float = 0.5
    voice_history_messages: int = 8

    # Curated fallback list. The live catalogue is discovered from OpenRouter's
    # public /models endpoint by app.model_catalog and ranked most-intelligent first.
    # This list is only used if that endpoint is unavailable. Free tier still has 429s.
    openrouter_models: list[str] = [
        "nvidia/nemotron-3.5-super-vl:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "liquid/lfm-3-1.7b:free",
        "nvidia/nemotron-3.5-lightning:free",
        "google/gemma-4-31b-it:free",
        "google/gemma-4-26b-a4b-it:free",
        "baidu/ernie-5.5-flash-preview:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "particle-ai/particle-1:free",
        "recursive/flint-v1.0:free",
        "openrouter/free",
        "google/lyria-3-pro-preview",
        "google/lyria-3-clip-preview",
    ]

    # Over-the-air Android updates. The PC watcher publishes the debug APK and
    # latest.json here; the backend serves them to the paired phone. An empty
    # value resolves to jarvis-os/backend/releases.
    updates_dir: str = ""
    updates_lan_port: int = 8000
    # Cloud deployments should disable LAN URLs: they advertise private container
    # addresses that phones cannot reach. Kept enabled by default for local dev.
    updates_lan_urls_enabled: bool = True

    # Explicit operator/bootstrap token. There is NO built-in default: a blank
    # value disables static-token auth entirely and forces device pairing.
    # Kept for local development and as the optional operator key that can mint
    # pairing codes and log into the browser HUDs.
    device_token: str = ""
    # Optional temporary grace token accepted during rotation, then removed.
    device_token_previous: str = ""
    # Optional separate operator key for pairing-code/device administration.
    # Falls back to the explicit static device_token when unset.
    auth_admin_token: str = ""

    # Pairing/session lifecycle (seconds).
    pairing_code_ttl_seconds: int = 600
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 2_592_000
    browser_session_ttl_seconds: int = 28_800
    ws_ticket_ttl_seconds: int = 30
    # Persisted device/token/session registry for the production container.
    # Empty keeps the registry in memory (local tests/dev).
    auth_state_path: str = ""
    # Browsers must receive session cookies over HTTPS in production. Only set
    # to false for local HTTP development.
    session_cookie_secure: bool = True
    session_cookie_name: str = "jarvis_session"

    allowed_origins: str = ""

    # In-process per-IP rate limits for expensive API routes (requests/minute).
    chat_rate_limit_per_minute: int = 60
    upload_rate_limit_per_minute: int = 20
    auth_failure_rate_limit_per_minute: int = 30

    tts_voice_en: str = "en-IN-NeerjaNeural"
    tts_voice_te: str = "te-IN-ShrutiNeural"
    # "auto" uses the fast local Piper voice for English/Telugu and falls back
    # to Edge for other languages. "edge" forces the cloud neural voices.
    tts_engine: str = "auto"
    tts_voices_dir: str = ""
    tts_rate_limit_per_minute: int = 30
    # A voice that cannot produce its first audio chunk within this window is
    # treated as unhealthy and skipped for a while, instead of stalling a reply.
    tts_first_chunk_timeout_seconds: float = 1.5
    tts_voice_cooldown_seconds: int = 600

    allow_mock: bool = False

    # Free call assistant. These are cloud project credentials, never AI keys.
    # The APK receives only a short-lived participant token from /v1/calls/start.
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_webhook_secret: str = ""
    livekit_agent_name: str = "jarvis-call-agent"

    # Supabase Free is optional. Without it, call state lives in backend memory.
    supabase_url: str = ""
    supabase_service_key: str = ""

    call_screening_enabled: bool = False
    call_language: str = "auto"
    call_greeting: str = (
        "Hello, you've reached J.A.R.V.I.S. May I know who's calling and what this is about?"
    )
    call_voice_greeting_te: str = (
        "నమస్కారం, మీరు జే.ఆర్.వి.ఎస్. కి కాల్ చేస్తున్నారు. మీ పేరు మరియు ఉద్దేశ్యం చెప్పగలరా?"
    )
    call_primary_model: str = "nvidia/nemotron-3.5-super-vl:free"
    call_fallback_models: Annotated[list[str], NoDecode] = [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemma-4-31b-it:free",
        "liquid/lfm-3-1.7b:free",
    ]
    call_max_duration_seconds: int = 600

    @field_validator("call_fallback_models", "groq_fallback_models", mode="before")
    @classmethod
    def _split_models(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def provider_name(self) -> str:
        if self.deepseek_api_key:
            return "deepseek"
        if self.openrouter_api_key:
            return "openrouter"
        if self.groq_api_key:
            return "groq"
        return "unconfigured"

    @property
    def provider_model(self) -> str:
        if self.deepseek_api_key:
            return self.deepseek_model
        if self.openrouter_api_key:
            return self.openrouter_model
        if self.groq_api_key:
            return f"groq/{self.groq_model}"
        return ""

    @property
    def models(self) -> list[str]:
        """Curated fallback models; live /v1/models uses the ranked OpenRouter catalogue."""
        return list(self.openrouter_models)

    @property
    def livekit_configured(self) -> bool:
        return bool(self.livekit_url and self.livekit_api_key and self.livekit_api_secret)

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_key)

    @property
    def call_scope(self) -> list[str]:
        return ["app-to-app WebRTC", "inbound call screening"]

    @property
    def call_limitations(self) -> list[str]:
        return [
            "No outbound calls to arbitrary phone numbers.",
            "No guaranteed uptime or SLA on free tiers.",
            "LiveKit and OpenRouter free limits can temporarily block calls or replies.",
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
