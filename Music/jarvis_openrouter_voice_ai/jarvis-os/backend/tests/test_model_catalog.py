from __future__ import annotations

from app.config import Settings
from app.model_catalog import build_catalog
from app.providers import build_provider, resolve_provider


def _model(model_id: str, *, prompt: str = "0", completion: str = "0") -> dict:
    return {
        "id": model_id,
        "context_length": 128_000,
        "pricing": {"prompt": prompt, "completion": completion},
        "architecture": {
            "input_modalities": ["text"],
            "output_modalities": ["text"],
        },
        "supported_parameters": ["tools", "reasoning"],
        "top_provider": {"max_completion_tokens": 8_192},
    }


def test_catalogue_marks_free_and_paid_models():
    raw = [
        _model("vendor/free-model:free"),
        _model("vendor/paid-model", prompt="0.000001", completion="0.000002"),
    ]

    catalog = build_catalog(raw, "vendor/free-model:free")

    assert catalog["count"] == 2
    assert catalog["free_count"] == 1
    assert catalog["paid_count"] == 1
    by_id = {item["id"]: item for item in catalog["details"]}
    assert by_id["vendor/free-model:free"]["free"] is True
    assert by_id["vendor/paid-model"]["free"] is False
    assert by_id["vendor/paid-model"]["provider"] == "vendor"
    assert by_id["vendor/paid-model"]["prompt_usd_per_million"] == 1.0


def test_catalogue_excludes_non_text_output_models():
    raw = [
        _model("vendor/chat"),
        {
            "id": "vendor/music",
            "pricing": {"prompt": "0", "completion": "0"},
            "architecture": {
                "input_modalities": ["text"],
                "output_modalities": ["audio"],
            },
        },
    ]

    catalog = build_catalog(raw, "vendor/chat")

    assert [item["id"] for item in catalog["details"]] == ["vendor/chat"]


def test_openrouter_id_routes_to_openrouter_even_with_deepseek_key():
    settings = Settings(
        _env_file=None,
        deepseek_api_key="deepseek-key",
        openrouter_api_key="openrouter-key",
    )

    provider = build_provider(settings, "nvidia/nemotron-3.5-super-vl:free")

    assert provider.name == "openrouter"
    assert provider.model == "nvidia/nemotron-3.5-super-vl:free"


def test_deepseek_id_routes_to_deepseek():
    settings = Settings(
        _env_file=None,
        deepseek_api_key="deepseek-key",
        openrouter_api_key="openrouter-key",
    )

    provider = build_provider(settings, "deepseek-chat")

    assert provider.name == "deepseek"
    assert provider.model == "deepseek-chat"


def test_missing_openrouter_key_is_reported_not_silently_rerouted():
    settings = Settings(
        _env_file=None,
        deepseek_api_key="deepseek-key",
        openrouter_api_key="",
    )

    provider = build_provider(settings, "vendor/paid-model")

    assert provider.name == "unavailable"
    assert "OPENROUTER_API_KEY" in provider.reason


def test_mock_provider_override_is_preserved():
    settings = Settings(_env_file=None, deepseek_api_key="deepseek-key")

    class Mock:
        name = "mock"
        model = "mock-jarvis"

    base = Mock()
    assert resolve_provider(base, settings, "vendor/paid-model") is base
