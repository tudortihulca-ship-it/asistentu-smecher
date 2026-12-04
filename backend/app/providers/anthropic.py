"""Native Anthropic Messages API provider.

The Messages API is not OpenAI-compatible: the system prompt is a top-level
field, tools use ``input_schema``, and tool results are user content blocks.
This adapter normalizes all of that to the same ``ChatChunk`` stream the rest
of ACE uses.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, AsyncIterator, Optional

import httpx

from .base import (
    ChatChunk,
    Connection,
    ModelInfo,
    ProviderError,
    classify_status,
    error_message_from_body,
    estimate_tokens,
    iter_sse,
    normalize_tool_call,
    sanitize_text,
    usage_from_counts,
)

API_VERSION = "2023-06-01"

# Published list prices in USD per million tokens. Used only for the cost
# estimate in the UI; providers remain the source of truth for billing.
_PRICING: list[tuple[str, dict[str, float]]] = [
    ("claude-opus-4", {"input": 15.0, "output": 75.0}),
    ("claude-sonnet-4", {"input": 3.0, "output": 15.0}),
    ("claude-haiku-4", {"input": 1.0, "output": 5.0}),
    ("claude-3-7-sonnet", {"input": 3.0, "output": 15.0}),
    ("claude-3-5-sonnet", {"input": 3.0, "output": 15.0}),
    ("claude-3-5-haiku", {"input": 0.8, "output": 4.0}),
    ("claude-3-opus", {"input": 15.0, "output": 75.0}),
    ("claude-3-sonnet", {"input": 3.0, "output": 15.0}),
    ("claude-3-haiku", {"input": 0.25, "output": 1.25}),
]


def _pricing_for(model_id: str) -> Optional[dict[str, float]]:
    lowered = (model_id or "").lower()
    for prefix, pricing in _PRICING:
        if lowered.startswith(prefix):
            return dict(pricing)
    return None


def _url(connection: Connection, path: str) -> str:
    base = (connection.base_url or "").strip().rstrip("/")
    if not base:
        raise ProviderError(
            "This connection has no base URL. Add one in Settings.",
            code="bad_config",
        )
    # Accept both https://api.anthropic.com and .../v1 style base URLs.
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return f"{base}{path}"


def _headers(connection: Connection, secret: Optional[str]) -> dict[str, str]:
    config = connection.config or {}
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": str(config.get("api_version") or API_VERSION),
    }
    custom = config.get("headers") or {}
    if isinstance(custom, dict):
        for key, value in custom.items():
            if str(key).lower() in ("x-api-key", "authorization"):
                continue
            headers[str(key)] = str(value)
    if secret:
        headers["x-api-key"] = secret
    return headers


def _tool_schema(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for tool in tools or []:
        function = tool.get("function") or tool
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        schema = function.get("parameters")
        if not isinstance(schema, dict) or not schema:
            schema = {"type": "object", "properties": {}}
        converted.append(
            {
                "name": name,
                "description": str(function.get("description") or ""),
                "input_schema": schema,
            }
        )
    return converted


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in (None, "text"):
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, dict) and part.get("type") == "image_url":
                parts.append("[image]")
        return "".join(parts)
    return str(content or "")


_ANTHROPIC_MEDIA_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        text = str(content or "")
        return [{"type": "text", "text": text}] if text else []
    blocks: list[dict[str, Any]] = []
    for part in content:
        if isinstance(part, str):
            if part:
                blocks.append({"type": "text", "text": part})
            continue
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "text")
        if ptype == "text":
            text = str(part.get("text") or "")
            if text:
                blocks.append({"type": "text", "text": text})
        elif ptype == "image_url":
            url = part.get("image_url")
            if isinstance(url, dict):
                url = url.get("url")
            url = str(url or "")
            if url.startswith("data:") and "," in url:
                header, data = url.split(",", 1)
                media_type = "image/png"
                if ";" in header:
                    media_type = header[5:].split(";", 1)[0].strip().lower() or media_type
                if media_type in _ANTHROPIC_MEDIA_TYPES:
                    blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": media_type,
                                "data": data,
                            },
                        }
                    )
                else:
                    blocks.append(
                        {
                            "type": "text",
                            "text": f"[image omitted: unsupported media type {media_type}]",
                        }
                    )
            elif url.startswith("http://") or url.startswith("https://"):
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
            elif url:
                blocks.append({"type": "text", "text": f"[image: {url}]"})
    return blocks


def _convert_messages(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Convert OpenAI-style history into Anthropic ``system`` + ``messages``."""
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].extend(blocks)
        else:
            converted.append({"role": role, "content": blocks})

    for message in messages:
        role = str(message.get("role") or "user")
        if role == "system":
            text = _text(message.get("content"))
            if text:
                system_parts.append(text)
            continue

        if role == "tool":
            result_text = _text(message.get("content"))
            block = {
                "type": "tool_result",
                "tool_use_id": str(message.get("tool_call_id") or ""),
                "content": result_text[:60000],
            }
            if not block["tool_use_id"]:
                # No matching id: keep the result visible as plain text.
                push("user", [{"type": "text", "text": f"Tool result: {result_text}"}])
            else:
                push("user", [block])
            continue

        content_text = _text(message.get("content"))
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if content_text:
                blocks.append({"type": "text", "text": content_text})
            for call in message.get("tool_calls") or []:
                normalized = normalize_tool_call(call)
                function = normalized["function"]
                arguments = function.get("arguments") or "{}"
                try:
                    parsed = json.loads(arguments)
                except json.JSONDecodeError:
                    parsed = {}
                if not isinstance(parsed, dict):
                    parsed = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": normalized["id"] or f"toolu_{uuid.uuid4().hex[:16]}",
                        "name": function.get("name") or "",
                        "input": parsed,
                    }
                )
            if blocks:
                push("assistant", blocks)
            continue

        # Default: user message.
        blocks = _content_blocks(message.get("content"))
        if blocks:
            push("user", blocks)

    return "\n\n".join(system_parts), converted


class AnthropicProvider:
    kind = "anthropic"

    async def list_models(
        self, connection: Connection, secret: Optional[str] = None
    ) -> list[ModelInfo]:
        url = _url(connection, "/v1/models")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
                response = await client.get(
                    url, headers=_headers(connection, secret), params={"limit": 1000}
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Anthropic did not answer the model list request in time.",
                code="timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Could not reach Anthropic: {sanitize_text(str(exc), secret)}",
                code="network",
                retryable=True,
            ) from exc

        if response.status_code != 200:
            message = error_message_from_body(response.text)
            code, retryable = classify_status(response.status_code, message)
            raise ProviderError(
                message or f"Anthropic returned HTTP {response.status_code}.",
                code=code,
                status=response.status_code,
                retryable=retryable,
            )

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "Anthropic returned an invalid model list.",
                code="bad_response",
            ) from exc

        models: list[ModelInfo] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id:
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    name=str(item.get("display_name") or model_id),
                    connection_id=connection.id,
                    connection_label=connection.label,
                    provider=self.kind,
                    context_window=int(
                        (connection.config or {}).get("context_window") or 200000
                    ),
                    supports_tools=True,
                    supports_vision=True,
                    free=False,
                    pricing=_pricing_for(model_id),
                    details={
                        "created_at": item.get("created_at"),
                        "pricing_source": "builtin_estimate",
                    },
                )
            )
        models.sort(key=lambda model: model.name.lower())
        return models

    async def health(
        self, connection: Connection, secret: Optional[str] = None
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            models = await self.list_models(connection, secret)
            return {
                "ok": True,
                "provider": self.kind,
                "models": len(models),
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
        except ProviderError as exc:
            return {
                "ok": False,
                "provider": self.kind,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "error": str(exc),
                "code": exc.code,
            }

    async def chat_stream(
        self,
        connection: Connection,
        secret: Optional[str],
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
    ) -> AsyncIterator[ChatChunk]:
        config = connection.config or {}
        system, converted = _convert_messages(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": converted,
            "max_tokens": int(config.get("max_tokens") or 4096),
            "stream": True,
            "temperature": max(0.0, min(float(temperature), 1.0)),
        }
        if system:
            payload["system"] = system
        converted_tools = _tool_schema(tools)
        if converted_tools:
            payload["tools"] = converted_tools

        url = _url(connection, "/v1/messages")
        headers = _headers(connection, secret)

        content_text: list[str] = []
        blocks: dict[int, dict[str, Any]] = {}
        tool_calls: list[dict[str, Any]] = []
        prompt_tokens = 0
        completion_tokens = 0
        stats: dict[str, Any] = {}
        done_sent = False

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=5.0, read=None, write=30.0, pool=5.0)
            ) as client:
                async with client.stream(
                    "POST", url, json=payload, headers=headers
                ) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode("utf-8", errors="replace")
                        message = error_message_from_body(body)
                        code, retryable = classify_status(response.status_code, message)
                        retry_after: Optional[float] = None
                        header = response.headers.get("retry-after")
                        if header:
                            try:
                                retry_after = float(header)
                            except ValueError:
                                retry_after = None
                        raise ProviderError(
                            sanitize_text(
                                message or f"Anthropic returned HTTP {response.status_code}.",
                                secret,
                            ),
                            code=code,
                            status=response.status_code,
                            retryable=retryable,
                            retry_after=retry_after,
                            partial="".join(content_text),
                        )

                    async for data in iter_sse(response):
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        event_type = str(event.get("type") or "")
                        if event_type == "error":
                            error = event.get("error") or {}
                            raise ProviderError(
                                sanitize_text(
                                    str(error.get("message") or "Anthropic reported an error."),
                                    secret,
                                ),
                                code="server",
                                retryable=True,
                                partial="".join(content_text),
                            )
                        if event_type == "message_start":
                            usage = (event.get("message") or {}).get("usage") or {}
                            prompt_tokens = int(usage.get("input_tokens") or 0)
                            completion_tokens = int(usage.get("output_tokens") or 0)
                        elif event_type == "content_block_start":
                            index = int(event.get("index") or 0)
                            block = event.get("content_block") or {}
                            if block.get("type") == "tool_use":
                                blocks[index] = {
                                    "id": str(block.get("id") or ""),
                                    "name": str(block.get("name") or ""),
                                    "arguments": "",
                                }
                            elif block.get("text"):
                                text = str(block["text"])
                                content_text.append(text)
                                yield ChatChunk(content=text)
                        elif event_type == "content_block_delta":
                            index = int(event.get("index") or 0)
                            delta = event.get("delta") or {}
                            delta_type = str(delta.get("type") or "")
                            if delta_type == "text_delta":
                                text = str(delta.get("text") or "")
                                if text:
                                    content_text.append(text)
                                    yield ChatChunk(content=text)
                            elif delta_type == "input_json_delta":
                                slot = blocks.setdefault(
                                    index, {"id": "", "name": "", "arguments": ""}
                                )
                                slot["arguments"] += str(
                                    delta.get("partial_json") or ""
                                )
                        elif event_type == "content_block_stop":
                            index = int(event.get("index") or 0)
                            slot = blocks.pop(index, None)
                            if slot and slot.get("name"):
                                arguments = slot.get("arguments") or "{}"
                                try:
                                    json.loads(arguments)
                                except json.JSONDecodeError:
                                    arguments = "{}"
                                tool_calls.append(
                                    normalize_tool_call(
                                        {
                                            "id": slot.get("id")
                                            or uuid.uuid4().hex[:12],
                                            "function": {
                                                "name": slot.get("name"),
                                                "arguments": arguments,
                                            },
                                        }
                                    )
                                )
                        elif event_type == "message_delta":
                            usage = event.get("usage") or {}
                            if usage.get("output_tokens") is not None:
                                completion_tokens = int(usage["output_tokens"])
                            stop_reason = (event.get("delta") or {}).get("stop_reason")
                            if stop_reason:
                                stats["finish_reason"] = stop_reason
                        elif event_type == "message_stop":
                            done_sent = True
                            break

                    if not done_sent:
                        done_sent = True
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Anthropic timed out before finishing the response.",
                code="timeout",
                retryable=True,
                partial="".join(content_text),
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Could not reach Anthropic: {sanitize_text(str(exc), secret)}",
                code="network",
                retryable=True,
                partial="".join(content_text),
            ) from exc

        if prompt_tokens or completion_tokens:
            usage = usage_from_counts(prompt_tokens, completion_tokens)
        else:
            usage = usage_from_counts(
                estimate_tokens(json.dumps(messages, ensure_ascii=False)),
                estimate_tokens("".join(content_text)),
                estimated=True,
            )
        if done_sent:
            yield ChatChunk(done=True, tool_calls=tool_calls, usage=usage, stats=stats)
