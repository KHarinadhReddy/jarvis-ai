from __future__ import annotations

import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    device_token: str = "jarvis-dev-token"
    allowed_origins: str = ""

    tts_voice_en: str = "en-IN-NeerjaNeural"
    tts_voice_te: str = "te-IN-ShrutiNeural"
    tts_rate_limit_per_minute: int = 30

    allow_mock: bool = False

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def provider_name(self) -> str:
        if self.deepseek_api_key:
            return "deepseek"
        if self.openrouter_api_key:
            return "openrouter"
        return "unconfigured"

    @property
    def provider_model(self) -> str:
        if self.deepseek_api_key:
            return self.deepseek_model
        if self.openrouter_api_key:
            return self.openrouter_model
        return ""

    @property
    def models(self) -> list[str]:
        """Curated fallback models; live /v1/models uses the ranked OpenRouter catalogue."""
        return list(self.openrouter_models)


@lru_cache
def get_settings() -> Settings:
    return Settings()
