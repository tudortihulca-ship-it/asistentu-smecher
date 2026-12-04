"""OpenAI-compatible chat provider.

This one adapter covers OpenAI, OpenRouter, Groq, Mistral, GitHub Models,
Cerebras, Gemini's OpenAI endpoint, LM Studio, vLLM, llama.cpp and similar.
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


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=5.0, read=None, write=30.0, pool=5.0)


def _url(connection: Connection, path: str) -> str:
    base = (connection.base_url or "").strip().rstrip("/")
    if not base:
        raise ProviderError(
            "This connection has no base URL. Add one in Settings.",
            code="bad_config",
        )
    return f"{base}{path}"


def _headers(connection: Connection, secret: Optional[str]) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    config = connection.config or {}
    custom = config.get("headers") or {}
    if isinstance(custom, dict):
        for key, value in custom.items():
            if str(key).lower() == "authorization":
                continue
            headers[str(key)] = str(value)
    if secret:
        auth_header = str(config.get("auth_header") or "Authorization")
        prefix = str(config.get("auth_prefix") if config.get("auth_prefix") is not None else "Bearer ")
        headers[auth_header] = f"{prefix}{secret}"
    return headers


def _parse_pricing(raw: Any) -> Optional[dict[str, float]]:
    if not isinstance(raw, dict):
        return None
    try:
        if "prompt" in raw or "completion" in raw:
            prompt = float(raw.get("prompt") or 0.0) * 1_000_000
            completion = float(raw.get("completion") or 0.0) * 1_000_000
        else:
            prompt = float(raw.get("input") or 0.0)
            completion = float(raw.get("output") or 0.0)
    except (TypeError, ValueError):
        return None
    return {"input": round(prompt, 6), "output": round(completion, 6)}


def _name_looks_vision_capable(model_id: str) -> bool:
    """Best-effort name heuristic for models known to accept images.

    Only used when the provider reports no capability metadata. Deliberately
    conservative: a false negative costs an OCR fallback, while a false positive
    sends image bytes to a text-only model and earns a 400.
    """
    name = (model_id or "").lower()
    markers = (
        "vision",
        "-vl",
        "vl-",
        "llava",
        "bakllava",
        "moondream",
        "qwen-vl",
        "qwen2-vl",
        "qwen2.5-vl",
        "qwen3-vl",
        "gpt-4o",
        "gpt-4.1",
        "gpt-5",
        "claude-3",
        "claude-4",
        "claude-sonnet",
        "claude-opus",
        "claude-haiku",
        "gemini-1.5",
        "gemini-2",
        "pixtral",
        "internvl",
        "minicpm-v",
        "phi-3-vision",
        "phi-4-multimodal",
        "glm-4v",
        "glm-4.5v",
        "yi-vl",
        "deepseek-vl",
        "deepseek-v4",
        "nova-pro",
        "nova-lite",
    )
    return any(marker in name for marker in markers)


def _model_info(connection: Connection, item: dict[str, Any]) -> Optional[ModelInfo]:
    model_id = str(item.get("id") or item.get("name") or "").strip()
    if not model_id:
        return None
    config = connection.config or {}
    pricing = _parse_pricing(item.get("pricing"))
    if pricing is None and isinstance(config.get("pricing"), dict):
        pricing = _parse_pricing(config["pricing"])
    supported = item.get("supported_parameters")
    if isinstance(supported, list):
        supports_tools = "tools" in supported or "tool_choice" in supported
    else:
        supports_tools = bool(config.get("supports_tools", True))
    architecture = item.get("architecture") or {}
    modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None

    # Vision capability, in priority order:
    # 1. explicit true in the provider's /models response
    # 2. explicit override on the connection (user or auto-probe)
    # 3. per-model override map, e.g. {"deepseek-v4.1-flash-free": true}
    # 4. name heuristic for known vision families
    # Many OpenAI-compatible gateways return no capability metadata at all, so
    # without 2-4 a model that can read images is treated as text-only and ACE
    # silently falls back to OCR extraction.
    supports_vision = False
    if isinstance(modalities, list) and "image" in modalities:
        supports_vision = True
    elif config.get("supports_vision") is True:
        supports_vision = True
    else:
        per_model = config.get("vision_models")
        if isinstance(per_model, dict) and per_model.get(model_id) is True:
            supports_vision = True
        elif _name_looks_vision_capable(model_id):
            supports_vision = True
    free = bool(pricing and pricing.get("input", 0) == 0 and pricing.get("output", 0) == 0)
    context = item.get("context_length") or item.get("context_window") or config.get(
        "context_window"
    )
    return ModelInfo(
        id=model_id,
        name=str(item.get("name") or model_id),
        connection_id=connection.id,
        connection_label=connection.label,
        provider="openai_compat",
        context_window=int(context) if isinstance(context, (int, float)) else None,
        supports_tools=supports_tools,
        supports_vision=supports_vision,
        free=free,
        pricing=pricing,
        details={
            "description": item.get("description"),
            "owned_by": item.get("owned_by"),
            "created": item.get("created"),
        },
    )


class OpenAICompatibleProvider:
    kind = "openai_compat"

    async def list_models(
        self, connection: Connection, secret: Optional[str] = None
    ) -> list[ModelInfo]:
        url = _url(connection, "/models")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
                response = await client.get(url, headers=_headers(connection, secret))
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "The provider did not answer the model list request in time.",
                code="timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Could not reach the provider: {sanitize_text(str(exc), secret)}",
                code="network",
                retryable=True,
            ) from exc

        if response.status_code != 200:
            message = error_message_from_body(response.text)
            code, retryable = classify_status(response.status_code, message)
            raise ProviderError(
                message or f"Provider returned HTTP {response.status_code}.",
                code=code,
                status=response.status_code,
                retryable=retryable,
            )

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "The provider returned an invalid model list.",
                code="bad_response",
            ) from exc

        raw_models = data.get("data")
        if not isinstance(raw_models, list):
            raw_models = data.get("models")
        if not isinstance(raw_models, list):
            raw_models = []
        models = [info for item in raw_models if isinstance(item, dict) for info in [_model_info(connection, item)] if info]
        if not models:
            suggested = (connection.config or {}).get("suggested_models") or []
            for name in suggested:
                models.append(
                    ModelInfo(
                        id=str(name),
                        name=str(name),
                        connection_id=connection.id,
                        connection_label=connection.label,
                        provider=self.kind,
                        supports_tools=bool((connection.config or {}).get("supports_tools", True)),
                        supports_vision=bool((connection.config or {}).get("supports_vision", False)),
                        free=bool((connection.config or {}).get("free_tier", False)),
                        pricing=_parse_pricing((connection.config or {}).get("pricing")),
                    )
                )
        models.sort(key=lambda model: (not model.free, model.name.lower()))
        return models

    async def probe_vision(
        self,
        connection: Connection,
        secret: Optional[str],
        model: str,
    ) -> Optional[bool]:
        """Ask the endpoint whether ``model`` actually accepts image input.

        Many OpenAI-compatible gateways publish no capability metadata, so the
        only reliable answer is a tiny real request. Returns True/False, or None
        when the result is inconclusive (network error, auth problem, quota).
        """
        # 1x1 transparent PNG: a valid image with a negligible token cost.
        tiny_png = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
        payload = {
            "model": model,
            "max_tokens": 1,
            "stream": False,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "ok"},
                        {"type": "image_url", "image_url": {"url": tiny_png}},
                    ],
                }
            ],
        }
        try:
            # Image requests on some gateways take far longer than text: the
            # model round-trips through a vision front-end. Be patient here.
            async with httpx.AsyncClient(timeout=90.0, follow_redirects=True) as client:
                response = await client.post(
                    _url(connection, "/chat/completions"),
                    headers=_headers(connection, secret),
                    json=payload,
                )
        except Exception:
            return None
        if response.status_code < 400:
            return True
        body = (response.text or "").lower()
        # Only a clear capability rejection is a definitive "no".
        if response.status_code in (400, 422) and any(
            marker in body
            for marker in (
                "image",
                "vision",
                "multimodal",
                "unsupported content type",
                "invalid content",
            )
        ):
            return False
        return None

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
        # Pass through multimodal content parts; only stringify when needed by
        # non-standard targets is not required for OpenAI-compatible APIs.
        normalized_messages = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            m = dict(msg)
            if m.get("content") is None:
                m["content"] = ""
            normalized_messages.append(m)

        payload: dict[str, Any] = {
            "model": model,
            "messages": normalized_messages,
            "stream": True,
            "temperature": temperature,
        }
        if tools and config.get("supports_tools", True):
            payload["tools"] = tools

        url = _url(connection, "/chat/completions")
        headers = _headers(connection, secret)
        content_text: list[str] = []
        tool_acc: dict[int, dict[str, Any]] = {}
        usage: Optional[dict[str, Any]] = None
        stats: dict[str, Any] = {}
        done_sent = False

        try:
            async with httpx.AsyncClient(timeout=_timeout()) as client:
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
                                message or f"Provider returned HTTP {response.status_code}.",
                                secret,
                            ),
                            code=code,
                            status=response.status_code,
                            retryable=retryable,
                            retry_after=retry_after,
                            partial="".join(content_text),
                        )

                    content_type = (response.headers.get("content-type") or "").lower()
                    if "application/json" in content_type:
                        body = (await response.aread()).decode("utf-8", errors="replace")
                        try:
                            data = json.loads(body)
                        except json.JSONDecodeError as exc:
                            raise ProviderError(
                                "The provider returned an invalid response.",
                                code="bad_response",
                            ) from exc
                        message = (data.get("choices") or [{}])[0].get("message") or {}
                        text = str(message.get("content") or "")
                        if text:
                            content_text.append(text)
                            yield ChatChunk(content=text)
                        calls = [
                            normalize_tool_call(call)
                            for call in (message.get("tool_calls") or [])
                        ]
                        if calls:
                            for call in calls:
                                if not call["id"]:
                                    call["id"] = uuid.uuid4().hex[:12]
                        usage = data.get("usage") or None
                        if usage:
                            usage = self._usage(usage)
                        else:
                            usage = usage_from_counts(
                                estimate_tokens(json.dumps(messages, ensure_ascii=False)),
                                estimate_tokens(text),
                                estimated=True,
                            )
                        done_sent = True
                        yield ChatChunk(
                            done=True, tool_calls=calls, usage=usage, stats={"usage": usage}
                        )
                        return

                    async for data in iter_sse(response):
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if chunk.get("error"):
                            raise ProviderError(
                                sanitize_text(
                                    error_message_from_body(json.dumps(chunk)), secret
                                ),
                                code="server",
                                retryable=True,
                                partial="".join(content_text),
                            )
                        if chunk.get("usage"):
                            usage = self._usage(chunk["usage"])
                        choices = chunk.get("choices") or []
                        for choice in choices:
                            delta = choice.get("delta") or {}
                            content = delta.get("content")
                            if isinstance(content, list):
                                content = "".join(
                                    str(part.get("text") or "")
                                    for part in content
                                    if isinstance(part, dict)
                                )
                            if content:
                                text = str(content)
                                content_text.append(text)
                                yield ChatChunk(content=text)
                            for call in delta.get("tool_calls") or []:
                                if not isinstance(call, dict):
                                    continue
                                try:
                                    index = int(call.get("index") or 0)
                                except (TypeError, ValueError):
                                    index = 0
                                slot = tool_acc.setdefault(
                                    index,
                                    {
                                        "id": "",
                                        "type": "function",
                                        "function": {"name": "", "arguments": ""},
                                    },
                                )
                                if call.get("id"):
                                    slot["id"] = str(call["id"])
                                function = call.get("function") or {}
                                if function.get("name"):
                                    slot["function"]["name"] += str(function["name"])
                                if function.get("arguments") is not None:
                                    args = function["arguments"]
                                    if not isinstance(args, str):
                                        args = json.dumps(args, ensure_ascii=False)
                                    slot["function"]["arguments"] += args
                            finish = choice.get("finish_reason")
                            if finish:
                                stats["finish_reason"] = finish
                            if finish == "content_filter":
                                raise ProviderError(
                                    "The provider blocked this response with a content filter.",
                                    code="content_filter",
                                    partial="".join(content_text),
                                )
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "The provider timed out before finishing the response.",
                code="timeout",
                retryable=True,
                partial="".join(content_text),
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Could not reach the provider: {sanitize_text(str(exc), secret)}",
                code="network",
                retryable=True,
                partial="".join(content_text),
            ) from exc

        calls = [
            normalize_tool_call(tool_acc[index])
            for index in sorted(tool_acc)
        ]
        for call in calls:
            if not call["id"]:
                call["id"] = uuid.uuid4().hex[:12]
        if usage is None:
            usage = usage_from_counts(
                estimate_tokens(json.dumps(messages, ensure_ascii=False)),
                estimate_tokens("".join(content_text)),
                estimated=True,
            )
        if done_sent:
            return
        yield ChatChunk(done=True, tool_calls=calls, usage=usage, stats=stats)

    @staticmethod
    def _usage(raw: dict[str, Any]) -> dict[str, Any]:
        prompt = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
        completion = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)
        total = int(raw.get("total_tokens") or (prompt + completion))
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "estimated": False,
        }
