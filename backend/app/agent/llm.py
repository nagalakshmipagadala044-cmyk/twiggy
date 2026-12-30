"""Single OpenAI-compatible httpx LLM client supporting Groq and Gemini with 429 failover."""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.config import Settings

PROVIDER_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openrouter": "https://openrouter.ai/api/v1",
}
DEFAULT_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (1.0,)
MAX_429_RETRIES = 1
MAX_FAST_RETRY_AFTER_SECONDS = 3.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_TOKENS = 400

_DAILY_LIMIT_RE = re.compile(
    r"\b(?:daily|per[\s_]?day|tpd|rpd)\b|perday",
    re.IGNORECASE,
)


class AgentConfigError(ValueError):
    """Raised when a required LLM or MCP setting is missing or invalid."""


class LLMError(RuntimeError):
    """Raised on non-rate-limit provider errors without leaking secrets."""


class RateLimited(LLMError):
    """Distinct error type raised when LLM call(s) fail with HTTP 429."""

    def __init__(self, message: str, providers: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.providers = providers


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    base_url: str
    api_key: str = field(repr=False)
    model: str


@dataclass(frozen=True)
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str
    # Opaque provider metadata (e.g. Gemini extra_content.google.thought_signature).
    extra_content: dict[str, Any] | None = None


@dataclass(frozen=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    content: str | None
    tool_calls: list[LLMToolCall]
    usage: LLMUsage
    provider: str
    model: str


class LLMClientProtocol(Protocol):
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse: ...


def resolve_provider_config(settings: Settings, provider_name: str | None, env_var: str) -> ProviderConfig:
    """Resolve and validate API key and model for a provider without hardcoding defaults."""
    if not provider_name or not provider_name.strip():
        raise AgentConfigError(f"Missing required setting: {env_var}")
    provider = provider_name.strip().lower()
    if provider not in PROVIDER_BASE_URLS:
        raise AgentConfigError(
            f"Unsupported provider {provider!r} in {env_var}; expected 'groq', 'gemini' or 'openrouter'"
        )
    if provider == "groq":
        if not settings.groq_api_key or not settings.groq_api_key.strip():
            raise AgentConfigError("Missing required setting: GROQ_API_KEY")
        if not settings.groq_model or not settings.groq_model.strip():
            raise AgentConfigError("Missing required setting: GROQ_MODEL")
        return ProviderConfig(
            provider="groq",
            base_url=PROVIDER_BASE_URLS["groq"],
            api_key=settings.groq_api_key.strip(),
            model=settings.groq_model.strip(),
        )

    if provider == "openrouter":
        key = (settings.openrouter_api_key or "").strip()
        model = (settings.openrouter_model or "").strip()
        if not key:
            raise AgentConfigError("Missing required setting: OPENROUTER_API_KEY")
        if not model:
            raise AgentConfigError("Missing required setting: OPENROUTER_MODEL")
        return ProviderConfig(
            provider="openrouter",
            base_url=PROVIDER_BASE_URLS["openrouter"],
            api_key=key,
            model=model,
        )

    if not settings.gemini_api_key or not settings.gemini_api_key.strip():
        raise AgentConfigError("Missing required setting: GEMINI_API_KEY")
    if not settings.gemini_model or not settings.gemini_model.strip():
        raise AgentConfigError("Missing required setting: GEMINI_MODEL")
    return ProviderConfig(
        provider="gemini",
        base_url=PROVIDER_BASE_URLS["gemini"],
        api_key=settings.gemini_api_key.strip(),
        model=settings.gemini_model.strip(),
    )


def resolve_fallback_config(settings: Settings, primary: ProviderConfig) -> ProviderConfig | None:
    """Resolve optional fallback provider config if configured and distinct from primary."""
    raw = settings.llm_fallback_provider
    if not raw or not raw.strip():
        return None
    fallback = raw.strip().lower()
    if fallback == primary.provider:
        return None
    return resolve_provider_config(settings, fallback, "LLM_FALLBACK_PROVIDER")


def _parse_retry_after_header(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    if delay < 0:
        return None
    return delay


def _is_daily_limit(response: httpx.Response) -> bool:
    """Return True if a 429 response body indicates a daily quota/limit."""
    return bool(_DAILY_LIMIT_RE.search(response.text or ""))


def _prepare_messages_for_provider(
    messages: list[dict[str, Any]],
    provider: str,
) -> list[dict[str, Any]]:
    """Forward Gemini thought_signature metadata only to Gemini."""
    prepared: list[dict[str, Any]] = []
    for msg in messages:
        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            prepared.append(msg)
            continue
        sanitized_calls: list[dict[str, Any]] = []
        for tc in tool_calls:
            clean_tc: dict[str, Any] = {
                "id": tc["id"],
                "type": tc.get("type", "function"),
                "function": tc["function"],
            }
            extra = tc.get("extra_content")
            if provider == "gemini" and isinstance(extra, dict):
                clean_tc["extra_content"] = extra
            sanitized_calls.append(clean_tc)
        if provider == "gemini" and sanitized_calls and "extra_content" not in sanitized_calls[0]:
            # Tool call came from another provider, so it has no Gemini signature.
            sanitized_calls[0]["extra_content"] = {
                "google": {"thought_signature": "skip_thought_signature_validator"}
            }
        prepared.append({**msg, "tool_calls": sanitized_calls})
    return prepared


def _parse_tool_arguments(raw_args: Any) -> tuple[dict[str, Any], str]:
    if isinstance(raw_args, dict):
        return raw_args, json.dumps(raw_args, separators=(",", ":"))
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}, "{}"
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed, raw_args
        except json.JSONDecodeError:
            return {}, raw_args
    return {}, "{}"


def _parse_response(data: dict[str, Any], cfg: ProviderConfig) -> LLMResponse:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError(f"{cfg.provider} returned no choices")

    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    elif content is not None:
        content = str(content)

    parsed_calls: list[LLMToolCall] = []
    for tc in message.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        args_dict, raw_args = _parse_tool_arguments(fn.get("arguments"))
        extra = tc.get("extra_content")
        parsed_calls.append(
            LLMToolCall(
                id=str(tc.get("id") or f"call_{len(parsed_calls) + 1}"),
                name=name,
                arguments=args_dict,
                raw_arguments=raw_args,
                extra_content=extra if isinstance(extra, dict) else None,
            )
        )

    raw_usage = data.get("usage") or {}
    usage = LLMUsage(
        prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
        completion_tokens=int(raw_usage.get("completion_tokens") or 0),
        total_tokens=int(raw_usage.get("total_tokens") or 0),
    )
    return LLMResponse(
        content=content,
        tool_calls=parsed_calls,
        usage=usage,
        provider=cfg.provider,
        model=cfg.model,
    )


class OpenAICompatLLMClient:
    """Async httpx client for OpenAI-compatible Groq & Gemini chat completions."""

    def __init__(
        self,
        primary: ProviderConfig,
        fallback: ProviderConfig | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        third: ProviderConfig | None = None,
    ) -> None:
        self.third = third
        self.primary = primary
        self.fallback = fallback
        self._external_client = http_client
        self._sleep = sleep_fn
        self._timeout = timeout

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> OpenAICompatLLMClient:
        primary = resolve_provider_config(settings, settings.llm_provider, "LLM_PROVIDER")
        fallback = resolve_fallback_config(settings, primary)
        third = None
        name = (settings.llm_third_provider or "").strip().lower()
        used = {primary.provider, fallback.provider if fallback else None}
        if name and name not in used:
            third = resolve_provider_config(settings, name, "LLM_THIRD_PROVIDER")
        return cls(
            third=third,
            primary=primary,
            fallback=fallback,
            http_client=http_client,
            sleep_fn=sleep_fn,
        )

    async def _post_chat(
        self,
        client: httpx.AsyncClient,
        cfg: ProviderConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> httpx.Response:
        payload: dict[str, Any] = {
            "model": cfg.model,
            "messages": _prepare_messages_for_provider(messages, cfg.provider),
            "max_tokens": DEFAULT_MAX_TOKENS,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{cfg.base_url}/chat/completions"
        return await client.post(url, headers=headers, json=payload)

    async def _call_with_retries(
        self,
        client: httpx.AsyncClient,
        cfg: ProviderConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        max_429_retries: int,
    ) -> LLMResponse:
        for attempt in range(max_429_retries + 1):
            try:
                response = await self._post_chat(client, cfg, messages, tools)
            except httpx.HTTPError as exc:
                raise LLMError(f"{cfg.provider} request failed: {type(exc).__name__}") from None

            if response.status_code == 429:
                retry_after = _parse_retry_after_header(response.headers.get("retry-after"))
                skip_retry = (
                    (retry_after is not None and retry_after > MAX_FAST_RETRY_AFTER_SECONDS)
                    or _is_daily_limit(response)
                )
                if not skip_retry and attempt < max_429_retries:
                    fallback_wait = DEFAULT_RETRY_BACKOFF_SECONDS[
                        min(attempt, len(DEFAULT_RETRY_BACKOFF_SECONDS) - 1)
                    ]
                    wait_seconds = retry_after if retry_after is not None else fallback_wait
                    await self._sleep(wait_seconds)
                    continue
                raise RateLimited(
                    f"{cfg.provider} rate limited (HTTP 429)",
                    providers=(cfg.provider,),
                )

            if response.status_code >= 400:
                raise LLMError(f"{cfg.provider} returned HTTP {response.status_code}")

            try:
                data = response.json()
            except ValueError:
                raise LLMError(f"{cfg.provider} returned invalid JSON") from None
            return _parse_response(data, cfg)

        raise RateLimited(f"{cfg.provider} rate limited (HTTP 429)", providers=(cfg.provider,))

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send a chat completions request, retrying at most once on short 429 before fallback."""
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout)
        chain = [c for c in (self.primary, self.fallback, self.third) if c is not None]
        try:
            for index, cfg in enumerate(chain):
                try:
                    return await self._call_with_retries(
                        client,
                        cfg,
                        messages,
                        tools,
                        max_429_retries=MAX_429_RETRIES if index == 0 else 0,
                    )
                except RateLimited:
                    if len(chain) == 1:
                        raise
                except LLMError:
                    # Try the next provider; re-raise if this was the last one.
                    if index == len(chain) - 1:
                        raise
            raise RateLimited(
                "All configured LLM providers are rate limited",
                providers=tuple(c.provider for c in chain),
            )
        finally:
            if owns_client:
                await client.aclose()