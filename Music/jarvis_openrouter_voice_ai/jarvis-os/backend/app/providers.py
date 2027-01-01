from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol

import httpx

from .config import Settings, get_settings

log = logging.getLogger("jarvis.provider")

# One keep-alive client for every model call. Creating a fresh AsyncClient
# costs a DNS lookup and TLS handshake on each request, which measured
# 400-600ms against Groq on this machine. Reusing the pool keeps the
# connection warm between turns. httpx clients are bound to an event loop, so
# the client is recreated if the loop changes (tests use a fresh loop).
_shared_client: httpx.AsyncClient | None = None
_shared_loop: asyncio.AbstractEventLoop | None = None


def _shared_http_client() -> httpx.AsyncClient:
    global _shared_client, _shared_loop
    loop = asyncio.get_running_loop()
    if _shared_client is None or _shared_loop is not loop or _shared_client.is_closed:
        _shared_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=15.0),
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=20,
                keepalive_expiry=300.0,
            ),
        )
        _shared_loop = loop
    return _shared_client


async def close_shared_http_client() -> None:
    global _shared_client, _shared_loop
    client = _shared_client
    _shared_client = None
    _shared_loop = None
    if client is not None and not client.is_closed:
        try:
            await client.aclose()
        except Exception:
            pass


async def warm_provider_connections(settings: Settings) -> None:
    """Open TLS connections in the background before the first user turn."""
    targets: list[tuple[str, str]] = []
    if settings.groq_api_key:
        targets.append((f"{settings.groq_base_url.rstrip('/')}/models", settings.groq_api_key))
    if settings.openrouter_api_key:
        targets.append((f"{settings.openrouter_base_url.rstrip('/')}/models", settings.openrouter_api_key))
    client = _shared_http_client()
    for url, key in targets:
        try:
            await client.get(url, headers={"Authorization": f"Bearer {key}"}, timeout=10.0)
        except Exception as exc:
            log.debug("Provider warmup failed for %s: %s", url, exc)


class ProviderError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ChatMessage:
    role: str
    content: Any = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    reasoning_content: str | None = None
    name: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role}
        if self.content is not None:
            payload["content"] = self.content
        if self.tool_calls:
            payload["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        if self.reasoning_content:
            payload["reasoning_content"] = self.reasoning_content
        if self.name:
            payload["name"] = self.name
        return payload


class AIProvider(Protocol):
    name: str
    model: str

    async def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
    ) -> AsyncIterator[dict[str, Any]]: ...

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        json_mode: bool = False,
        max_tokens: int = 1600,
    ) -> str: ...


class OpenAICompatibleProvider:
    """DeepSeek and OpenRouter both expose the OpenAI chat-completions shape."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        supports_thinking: bool = False,
        supports_reasoning: bool = False,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.supports_thinking = supports_thinking
        self.supports_reasoning = supports_reasoning

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.name == "openrouter":
            headers["HTTP-Referer"] = "https://jarvis.local"
            headers["X-Title"] = "J.A.R.V.I.S. Mobile"
        return headers

    def _payload(
        self,
        messages: list[ChatMessage],
        *,
        stream: bool,
        thinking: bool,
        model: str | None,
        tools: list[dict[str, Any]] | None,
        json_mode: bool,
        max_tokens: int,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": [m.to_payload() for m in messages],
            "stream": stream,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.supports_thinking:
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
            if thinking:
                payload["reasoning_effort"] = "high"
        elif self.supports_reasoning and thinking:
            # OpenRouter's normalized reasoning control. Only sent when the user
            # asks for deep reasoning so normal replies stay fast.
            payload["reasoning"] = {"effort": "high"}
        return payload

    async def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
    ) -> AsyncIterator[dict[str, Any]]:
        if not self.api_key:
            raise ProviderError("AI provider is not configured", 503)
        payload = self._payload(
            messages,
            stream=True,
            thinking=thinking,
            model=model,
            tools=tools,
            json_mode=False,
            max_tokens=max_tokens,
        )
        url = f"{self.base_url}/chat/completions"
        tool_calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] | None = None
        try:
            client = _shared_http_client()
            async with client.stream("POST", url, headers=self._headers(), json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:800]
                    raise ProviderError(
                        f"Provider returned HTTP {response.status_code}: {body}",
                        response.status_code,
                    )
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    err = obj.get("error")
                    if isinstance(err, dict):
                        message = str(err.get("message") or err.get("code") or "AI provider returned an error")
                        status = err.get("status_code") or err.get("code")
                        try:
                            status_code = int(status)
                        except Exception:
                            status_code = 502
                        if status_code < 400 or status_code > 599:
                            status_code = 502
                        raise ProviderError(message, status_code)
                    if obj.get("usage"):
                        usage = obj["usage"]
                    for choice in obj.get("choices", []):
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content")
                        if reasoning:
                            yield {"type": "reasoning", "text": reasoning}
                        content = delta.get("content")
                        if content:
                            yield {"type": "token", "text": content}
                        for tc in delta.get("tool_calls") or []:
                            index = int(tc.get("index", 0))
                            slot = tool_calls.setdefault(
                                index,
                                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                            )
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]
            for slot in tool_calls.values():
                yield {"type": "tool_call", "tool_call": slot}
            if usage:
                yield {"type": "usage", "usage": usage}
            yield {"type": "done"}
        except httpx.TimeoutException as exc:
            raise ProviderError("AI provider timed out", 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"AI provider network error: {type(exc).__name__}", 502) from exc

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        json_mode: bool = False,
        max_tokens: int = 1600,
    ) -> str:
        if not self.api_key:
            raise ProviderError("AI provider is not configured", 503)
        payload = self._payload(
            messages,
            stream=False,
            thinking=thinking,
            model=model,
            tools=None,
            json_mode=json_mode,
            max_tokens=max_tokens,
        )
        url = f"{self.base_url}/chat/completions"
        try:
            client = _shared_http_client()
            response = await client.post(url, headers=self._headers(), json=payload)
            if response.status_code >= 400:
                body = response.text[:800]
                raise ProviderError(f"Provider returned HTTP {response.status_code}: {body}", response.status_code)
            data = response.json()
            return data["choices"][0]["message"].get("content") or ""
        except httpx.TimeoutException as exc:
            raise ProviderError("AI provider timed out", 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"AI provider network error: {type(exc).__name__}", 502) from exc


class UnconfiguredProvider:
    name = "unconfigured"
    model = ""

    async def stream_chat(self, *args: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        raise ProviderError("No AI key configured. Add DEEPSEEK_API_KEY or OPENROUTER_API_KEY.", 503)
        yield  # pragma: no cover

    async def complete(self, *args: Any, **kwargs: Any) -> str:
        raise ProviderError("No AI key configured. Add DEEPSEEK_API_KEY or OPENROUTER_API_KEY.", 503)


class UnavailableModelProvider:
    """Honest failure for a selected model whose provider key is missing."""

    name = "unavailable"
    model = ""

    def __init__(self, model: str, reason: str) -> None:
        self.model = model
        self.reason = reason

    async def stream_chat(self, *args: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        raise ProviderError(self.reason, 503)
        yield  # pragma: no cover

    async def complete(self, *args: Any, **kwargs: Any) -> str:
        raise ProviderError(self.reason, 503)


class MockProvider:
    name = "mock"
    model = "mock-jarvis"

    async def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
    ) -> AsyncIterator[dict[str, Any]]:
        text = "Systems online. This is a test response from the mock provider."
        for token in text.split(" "):
            yield {"type": "token", "text": token + " "}
        yield {"type": "done"}

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        thinking: bool = False,
        model: str | None = None,
        json_mode: bool = False,
        max_tokens: int = 1600,
    ) -> str:
        if json_mode:
            text_parts: list[str] = []
            for message in messages:
                content = message.content
                if isinstance(content, str):
                    text_parts.append(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            text_parts.append(part["text"])
            prompt_text = "\n".join(text_parts).lower()
            if "grounding rules" in prompt_text or '"elements"' in prompt_text:
                return (
                    '{"description":"Mock screen grounding.","objects":[],"text":"",'
                    '"translation":"","answer":"","safety":"ok","elements":['
                    '{"label":"Settings","left":0.1,"top":0.2,"right":0.5,"bottom":0.28,"confidence":0.9},'
                    '{"label":"Search","left":0.2,"top":0.7,"right":0.8,"bottom":0.76,"confidence":0.8}]}'
                )
            return '{"description":"A test image.","objects":[],"text":"","translation":"","answer":"Test result","safety":"ok"}'
        return "Systems online. This is a test response from the mock provider."


def _openrouter(settings: Settings, model: str) -> AIProvider:
    return OpenAICompatibleProvider(
        name="openrouter",
        base_url=settings.openrouter_base_url,
        api_key=settings.openrouter_api_key,
        model=model,
        supports_thinking=False,
        supports_reasoning=True,
    )


def _deepseek(settings: Settings, model: str) -> AIProvider:
    return OpenAICompatibleProvider(
        name="deepseek",
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=model,
        supports_thinking=True,
    )


def _groq(settings: Settings, model: str) -> AIProvider:
    return OpenAICompatibleProvider(
        name="groq",
        base_url=settings.groq_base_url,
        api_key=settings.groq_api_key,
        model=model,
        supports_thinking=False,
        supports_reasoning=False,
    )


def build_provider(settings: Settings | None = None, model: str | None = None) -> AIProvider:
    """Build a provider for the requested model, not just the global default.

    OpenRouter model IDs contain a slash (for example ``nvidia/...:free``), so
    they must be routed to OpenRouter even when a DeepSeek key also exists.
    DeepSeek official IDs (``deepseek-chat``) stay on DeepSeek. If the selected
    model needs a key that is not configured, return an honest 503 provider
    instead of silently sending the wrong model ID to another provider.
    """
    settings = settings or get_settings()
    requested = (model or "").strip()

    if requested:
        # JARVIS-specific prefix so a Groq model ID can never be mistaken for an
        # OpenRouter ID (many Groq IDs also contain a slash).
        if requested.lower().startswith("groq/"):
            groq_model = requested.split("/", 1)[1].strip()
            if settings.groq_api_key:
                return _groq(settings, groq_model)
            return UnavailableModelProvider(
                requested,
                "The selected Groq model needs GROQ_API_KEY on the server.",
            )
        if "/" in requested:
            if settings.openrouter_api_key:
                return _openrouter(settings, requested)
            return UnavailableModelProvider(
                requested,
                "The selected OpenRouter model needs OPENROUTER_API_KEY on the server.",
            )
        if requested.lower().startswith("deepseek"):
            if settings.deepseek_api_key:
                return _deepseek(settings, requested)
            return UnavailableModelProvider(
                requested,
                "The selected DeepSeek model needs DEEPSEEK_API_KEY on the server.",
            )
        if settings.openrouter_api_key:
            return _openrouter(settings, requested)
        if settings.deepseek_api_key:
            return _deepseek(settings, requested)

    if settings.deepseek_api_key:
        return _deepseek(settings, settings.deepseek_model)
    if settings.openrouter_api_key:
        return _openrouter(settings, settings.openrouter_model)
    if settings.groq_api_key:
        return _groq(settings, settings.groq_model)
    if settings.allow_mock:
        return MockProvider()
    return UnconfiguredProvider()


def resolve_provider(base: AIProvider, settings: Settings, model: str | None) -> AIProvider:
    """Respect the injected provider in tests while routing live model IDs."""
    selected = (model or "").strip()
    if not selected:
        return base
    if base.name in {"mock", "unconfigured"}:
        return base
    return build_provider(settings, selected)
