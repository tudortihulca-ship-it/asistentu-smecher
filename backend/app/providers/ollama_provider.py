"""Ollama's native API behind the normalized provider interface."""
from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator, Optional

from .. import ollama
from .base import (
    ChatChunk,
    Connection,
    ModelInfo,
    ProviderError,
    normalize_tool_call,
    usage_from_counts,
)


def _ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert normalized messages to the shape Ollama's /api/chat expects.

    OpenAI-style tool calls carry ``function.arguments`` as a JSON string, but
    Ollama wants an object. Tool result messages also take only ``content``;
    a ``tool_call_id`` is rejected by older Ollama builds.
    """
    clean_messages: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if content is None:
            content = ""
        clean: dict[str, Any] = {"role": role, "content": str(content)}
        if role == "assistant" and message.get("tool_calls"):
            calls: list[dict[str, Any]] = []
            for call in message["tool_calls"]:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {"_raw": arguments}
                elif not isinstance(arguments, dict):
                    arguments = {}
                calls.append(
                    {
                        "function": {
                            "name": str(function.get("name") or ""),
                            "arguments": arguments,
                        }
                    }
                )
            if calls:
                clean["tool_calls"] = calls
        clean_messages.append(clean)
    return clean_messages


class OllamaProvider:
    kind = "ollama"

    async def list_models(
        self, connection: Connection, secret: Optional[str] = None
    ) -> list[ModelInfo]:
        status = await ollama.status()
        if not status.get("online"):
            raise ProviderError(
                "Ollama is not running. Start it from the model menu, then try again.",
                code="offline",
                retryable=True,
            )
        models: list[ModelInfo] = []
        for item in status.get("models", []):
            name = str(item.get("name") or "")
            if not name:
                continue
            models.append(
                ModelInfo(
                    id=name,
                    name=name,
                    connection_id=connection.id,
                    connection_label=connection.label,
                    provider=self.kind,
                    context_window=connection.config.get("context_window"),
                    supports_tools=True,
                    supports_vision=False,
                    free=True,
                    pricing=None,
                    details={
                        "size": item.get("size"),
                        "family": item.get("family"),
                        "parameter_size": item.get("parameter_size"),
                        "quantization": item.get("quantization"),
                    },
                )
            )
        models.sort(key=lambda model: model.name.lower())
        return models

    async def health(
        self, connection: Connection, secret: Optional[str] = None
    ) -> dict[str, Any]:
        status = await ollama.status()
        return {
            "ok": bool(status.get("online")),
            "provider": self.kind,
            "version": status.get("version"),
            "models": len(status.get("models", [])),
            "error": status.get("error"),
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
        # Ollama rejects tool messages with fields meant for other providers.
        clean_messages = _ollama_messages(messages)

        tool_calls: list[dict[str, Any]] = []
        usage: Optional[dict[str, Any]] = None
        stats: dict[str, Any] = {}
        async for raw in ollama.chat_stream(
            model, clean_messages, tools, temperature
        ):
            if raw.get("error"):
                raise ProviderError(
                    str(raw.get("error")),
                    code="server",
                    retryable=True,
                )
            message = raw.get("message") or {}
            content = message.get("content") or ""
            if content:
                yield ChatChunk(content=str(content))
            for call in message.get("tool_calls") or []:
                normalized = normalize_tool_call(call)
                if not normalized["id"]:
                    normalized["id"] = uuid.uuid4().hex[:12]
                tool_calls.append(normalized)
            if raw.get("done"):
                stats = dict(raw)
                prompt = int(raw.get("prompt_eval_count") or 0)
                completion = int(raw.get("eval_count") or 0)
                if prompt or completion:
                    usage = usage_from_counts(prompt, completion)
                break

        if stats:
            prompt = int(stats.get("prompt_eval_count") or 0)
            completion = int(stats.get("eval_count") or 0)
            if prompt or completion:
                usage = usage_from_counts(prompt, completion)
        yield ChatChunk(done=True, tool_calls=tool_calls, usage=usage, stats=stats)
