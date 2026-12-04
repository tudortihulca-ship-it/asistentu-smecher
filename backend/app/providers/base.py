"""Normalized provider types shared by built-in and plugin providers."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Protocol


@dataclass
class Connection:
    id: str
    kind: str
    label: str
    base_url: str = ""
    default_model: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    has_key: bool = False
    key_last4: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "base_url": self.base_url,
            "default_model": self.default_model,
            "config": self.config,
            "enabled": self.enabled,
            "has_key": self.has_key,
            "key_last4": self.key_last4,
        }


@dataclass
class ModelInfo:
    id: str
    name: str
    connection_id: str = ""
    connection_label: str = ""
    provider: str = ""
    context_window: Optional[int] = None
    supports_tools: bool = False
    supports_vision: bool = False
    free: bool = False
    pricing: Optional[dict[str, float]] = None
    details: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "connection_id": self.connection_id,
            "connection_label": self.connection_label,
            "provider": self.provider,
            "context_window": self.context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "free": self.free,
            "pricing": self.pricing,
            "details": self.details,
        }


@dataclass
class ChatChunk:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    usage: Optional[dict[str, Any]] = None
    stats: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    event: Optional[dict[str, Any]] = None


class ProviderError(RuntimeError):
    """A provider failure with a stable code the UI can explain."""

    def __init__(
        self,
        message: str,
        code: str = "provider_error",
        status: Optional[int] = None,
        retryable: bool = False,
        retry_after: Optional[float] = None,
        partial: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.partial = partial

    def public(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "status": self.status,
            "retryable": self.retryable,
            "retry_after": self.retry_after,
        }


class Provider(Protocol):
    kind: str

    async def list_models(
        self, connection: Connection, secret: Optional[str]
    ) -> list[ModelInfo]: ...

    def chat_stream(
        self,
        connection: Connection,
        secret: Optional[str],
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
    ) -> AsyncIterator[ChatChunk]: ...

    async def health(
        self, connection: Connection, secret: Optional[str]
    ) -> dict[str, Any]: ...

    async def probe_vision(
        self, connection: Connection, secret: Optional[str], model: str
    ) -> Optional[bool]: ...


def estimate_tokens(text: str) -> int:
    """Rough fallback when a provider does not return token usage."""
    clean = str(text or "")
    if not clean:
        return 0
    return max(1, len(clean) // 4)


def usage_from_counts(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    estimated: bool = False,
) -> dict[str, Any]:
    prompt = max(0, int(prompt_tokens or 0))
    completion = max(0, int(completion_tokens or 0))
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "estimated": estimated,
    }


def estimate_cost(
    pricing: Optional[dict[str, float]],
    prompt_tokens: int,
    completion_tokens: int,
) -> Optional[float]:
    if not pricing:
        return None
    try:
        input_price = float(pricing.get("input") or 0.0)
        output_price = float(pricing.get("output") or 0.0)
    except (TypeError, ValueError):
        return None
    if input_price <= 0 and output_price <= 0:
        return 0.0
    cost = (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000
    return round(cost, 8)


def normalize_tool_call(call: dict[str, Any]) -> dict[str, Any]:
    function = call.get("function") or {}
    arguments = function.get("arguments")
    if isinstance(arguments, dict):
        argument_text = json.dumps(arguments, ensure_ascii=False)
    elif isinstance(arguments, str):
        argument_text = arguments
    elif arguments is None:
        argument_text = "{}"
    else:
        argument_text = json.dumps(arguments, ensure_ascii=False)
    return {
        "id": str(call.get("id") or ""),
        "type": "function",
        "function": {
            "name": str(function.get("name") or call.get("name") or ""),
            "arguments": argument_text,
        },
    }


async def iter_sse(response: Any) -> AsyncIterator[str]:
    """Yield JSON payloads from a server-sent-events response."""
    async for line in response.aiter_lines():
        line = (line or "").strip()
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                return
            if data:
                yield data


def error_message_from_body(body: str) -> str:
    text = (body or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[:500]
    error = data.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("type") or error.get("code")
        if message:
            return str(message)[:500]
    if isinstance(error, str):
        return error[:500]
    message = data.get("message") or data.get("detail")
    if message:
        return str(message)[:500]
    return text[:500]


def classify_status(status: int, message: str) -> tuple[str, bool]:
    lowered = (message or "").lower()
    if status in (401, 403):
        return "auth", False
    if status == 429:
        return "rate_limit", True
    if status >= 500:
        return "server", True
    if status == 404:
        return "not_found", False
    if status == 408:
        return "timeout", True
    if status == 400:
        if "context" in lowered and ("length" in lowered or "window" in lowered or "token" in lowered):
            return "context_length", False
        if "content" in lowered and "filter" in lowered:
            return "content_filter", False
        return "bad_request", False
    return "provider_error", False


def sanitize_text(text: str, secret: Optional[str]) -> str:
    clean = str(text or "")
    if secret:
        clean = clean.replace(secret, "***")
    clean = re.sub(r"(?i)(api[_-]?key|authorization|bearer)\s*[:=]\s*\S+", r"\1=***", clean)
    return clean[:800]
