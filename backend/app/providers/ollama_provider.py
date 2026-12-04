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

_VISION_TAGS = (
    "vision",
    "llava",
    "moondream",
    "bakllava",
    "minicpm-v",
    "minicpmv",
    "llama3.2-vision",
    "llama3.2vision",
    "llama4",
    "qwen-vl",
    "qwen2-vl",
    "qwen2.5-vl",
    "qwen2.5vl",
    "qwen3-vl",
    "qwen3.5",
    "qwen3vl",
    "gemma3",
    "pixtral",
    "mistral-small3",
    "granite3.2-vision",
    "granite3.2vision",
    "internvl",
)


def _vision_haystack(*values: Any) -> str:
    parts: list[str] = []
    for value in values:
        if isinstance(value, (list, tuple, set)):
            parts.extend(str(v).lower() for v in value if v is not None)
        elif value is not None:
            parts.append(str(value).lower())
    raw = " ".join(parts)
    return f"{raw} {raw.replace('-', '').replace('_', '').replace('.', '')}"


def _vision_from_name(name: str) -> bool:
    return any(tag in _vision_haystack(name) for tag in _VISION_TAGS)


def _vision_from_details(details: dict[str, Any]) -> bool:
    haystack = _vision_haystack(details.get("family"), details.get("families"))
    return any(tag in haystack for tag in _VISION_TAGS)


def _content_to_text_and_images(content: Any) -> tuple[str, list[str]]:
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return str(content or ""), []
    texts: list[str] = []
    images: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "")
        if ptype == "text":
            texts.append(str(part.get("text") or ""))
        elif ptype == "image_url":
            url = ((part.get("image_url") or {}).get("url")) if isinstance(part.get("image_url"), dict) else part.get("image_url")
            url = str(url or "")
            if url.startswith("data:") and "," in url:
                images.append(url.split(",", 1)[1])
            elif url:
                # Ollama expects base64; remote URLs not supported here.
                texts.append(f"[image: {url}]")
    return "\n\n".join(t for t in texts if t).strip(), images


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
        text, images = _content_to_text_and_images(content)
        clean: dict[str, Any] = {"role": role, "content": text}
        if images and role == "user":
            clean["images"] = images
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
            family = str(item.get("family") or "")
            families = item.get("families") or []
            vision = _vision_from_name(name) or _vision_from_details(
                {"family": family, "families": families}
            )
            models.append(
                ModelInfo(
                    id=name,
                    name=name,
                    connection_id=connection.id,
                    connection_label=connection.label,
                    provider=self.kind,
                    context_window=connection.config.get("context_window"),
                    supports_tools=True,
                    supports_vision=vision,
                    free=True,
                    pricing=None,
                    details={
                        "size": item.get("size"),
                        "family": family,
                        "families": families,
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
