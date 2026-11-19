"""ACE Fallback LLM provider plugin.

The host owns connection resolution, API keys and the actual provider calls.
This plugin only decides which target to try and how to continue after a
failure.  It never sees a secret.

Chain config lives on the fallback connection:

    {
      "chain": [
        {"connection_id": "openrouter-...", "model": "z-ai/glm-4.5-air:free"},
        {"connection_id": "groq-...", "model": "llama-3.3-70b-versatile"}
      ],
      "auto_continue": true
    }

Rules:
- Fail before any answer text: move to the next target.
- Fail mid-answer: only continue when auto_continue is on; the host inserts a
  visible divider for the switch.
- Never continue while a tool call is pending, and pause when the next model
  cannot use tools.
"""
from __future__ import annotations


class FallbackProvider:
    kind = "fallback_llm"

    def __init__(self, host):
        self.host = host

    # ---------------------------------------------------------- helpers
    def _chain(self, connection):
        config = connection.config or {}
        raw = config.get("chain") or []
        auto_continue = config.get("auto_continue", True)
        if not isinstance(raw, list):
            raw = []
        targets = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            connection_id = str(item.get("connection_id") or "").strip()
            model = str(item.get("model") or "").strip()
            if not connection_id or not model:
                continue
            label = str(item.get("label") or "").strip()
            try:
                target = self.host.get_connection(connection_id)
            except Exception as exc:
                targets.append(
                    {
                        "connection_id": connection_id,
                        "model": model,
                        "label": label or label_for(connection_id, model),
                        "missing": str(exc),
                    }
                )
                continue
            if str(target.get("kind") or "") == "fallback_llm":
                targets.append(
                    {
                        "connection_id": connection_id,
                        "model": model,
                        "label": label or target.get("label") or connection_id,
                        "nested": True,
                    }
                )
                continue
            targets.append(
                {
                    "connection_id": connection_id,
                    "model": model,
                    "label": label
                    or f"{target.get('label') or connection_id} · {model}",
                    "connection": target,
                }
            )
        return targets, bool(auto_continue)

    # ---------------------------------------------------------- provider API
    async def list_models(self, connection, secret=None):
        targets, _auto = self._chain(connection)
        usable = [item for item in targets if item.get("connection")]
        return [
            self.host.ModelInfo(
                id="chain",
                name=f"Fallback chain ({len(usable)} models)",
                connection_id=connection.id,
                connection_label=connection.label,
                provider=self.kind,
                context_window=None,
                supports_tools=True,
                supports_vision=False,
                free=bool(usable)
                and all(
                    bool((item.get("connection") or {}).get("free_tier"))
                    for item in usable
                ),
                pricing=None,
                details={
                    "chain_length": len(usable),
                    "auto_continue": bool(
                        (connection.config or {}).get("auto_continue", True)
                    ),
                },
            )
        ]

    async def health(self, connection, secret=None):
        targets, auto_continue = self._chain(connection)
        usable = [item for item in targets if item.get("connection")]
        problems = []
        for item in targets:
            if item.get("nested"):
                problems.append(f"{item['label']}: nested fallback chains are not allowed")
            elif item.get("missing"):
                problems.append(f"{item['label']}: connection is missing")
        if not usable:
            problems.append("the chain has no usable targets")
        return {
            "ok": not problems,
            "provider": self.kind,
            "targets": len(usable),
            "auto_continue": auto_continue,
            "error": "; ".join(problems) if problems else None,
            "code": "bad_config" if problems else None,
        }

    async def chat_stream(
        self, connection, secret, model, messages, tools, temperature
    ):
        targets, auto_continue = self._chain(connection)
        if not targets:
            raise self.host.ProviderError(
                "This fallback chain has no models. Add at least one target in Settings.",
                code="bad_config",
            )

        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        any_usage = False
        cumulative_text = ""
        last_error = None

        for index, target in enumerate(targets):
            next_target = targets[index + 1] if index + 1 < len(targets) else None
            if target.get("nested"):
                error = self.host.ProviderError(
                    f"“{target['label']}” is another fallback chain. Nested chains are not allowed.",
                    code="fallback_loop",
                )
                last_error = error
                if next_target:
                    yield self.host.ChatChunk(
                        event={
                            "kind": "fallback_switch",
                            "from": target["label"],
                            "to": next_target["label"],
                            "from_connection_id": target["connection_id"],
                            "to_connection_id": next_target["connection_id"],
                            "to_model": next_target["model"],
                            "reason": str(error),
                            "mid_answer": False,
                            "code": error.code,
                        }
                    )
                    continue
                raise error
            if target.get("missing"):
                error = self.host.ProviderError(
                    f"“{target['label']}” is not available: {target['missing']}",
                    code="not_found",
                )
                last_error = error
                if next_target:
                    yield self.host.ChatChunk(
                        event={
                            "kind": "fallback_switch",
                            "from": target["label"],
                            "to": next_target["label"],
                            "from_connection_id": target["connection_id"],
                            "to_connection_id": next_target["connection_id"],
                            "to_model": next_target["model"],
                            "reason": str(error),
                            "mid_answer": False,
                            "code": error.code,
                        }
                    )
                    continue
                raise error

            attempt_text = []
            attempt_tools = []
            attempt_usage = None
            attempt_done = False
            try:
                if tools and index > 0:
                    capable = await self.host.supports_tools(
                        target["connection_id"], target["model"]
                    )
                    if not capable:
                        raise self.host.ProviderError(
                            f"Fallback paused: “{target['label']}” cannot use tools, "
                            "so ACE will not continue this tool-capable step on it.",
                            code="fallback_paused",
                        )

                async for chunk in self.host.chat_stream(
                    target["connection_id"],
                    target["model"],
                    messages,
                    tools,
                    temperature,
                ):
                    if chunk.event:
                        yield chunk
                    if chunk.content:
                        attempt_text.append(chunk.content)
                        cumulative_text += chunk.content
                        yield self.host.ChatChunk(content=chunk.content)
                    if chunk.tool_calls:
                        attempt_tools.extend(chunk.tool_calls)
                    if chunk.usage:
                        attempt_usage = chunk.usage
                    if chunk.done:
                        attempt_done = True
                        break

                if attempt_tools and not attempt_done:
                    raise self.host.ProviderError(
                        "Fallback paused because a tool call was in progress.",
                        code="fallback_paused",
                    )
                if not attempt_done:
                    raise self.host.ProviderError(
                        f"“{target['label']}” ended the stream unexpectedly.",
                        code="provider_error",
                        retryable=True,
                    )

                if attempt_usage:
                    any_usage = True
                    prompt_tokens += int(attempt_usage.get("prompt_tokens") or 0)
                    completion_tokens += int(
                        attempt_usage.get("completion_tokens") or 0
                    )
                    total_tokens += int(attempt_usage.get("total_tokens") or 0)

                usage = None
                if any_usage:
                    usage = {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens
                        or (prompt_tokens + completion_tokens),
                        "estimated": bool((attempt_usage or {}).get("estimated")),
                    }
                yield self.host.ChatChunk(
                    done=True,
                    tool_calls=attempt_tools,
                    usage=usage,
                    stats={
                        "fallback_target": target["label"],
                        "fallback_model": target["model"],
                        "fallback_attempts": index + 1,
                        "fallback_continued": bool(cumulative_text) and index > 0,
                    },
                )
                return
            except self.host.ProviderError as exc:
                if attempt_tools:
                    raise self.host.ProviderError(
                        "Fallback paused because a tool call was in progress. "
                        "Nothing was switched automatically.",
                        code="fallback_paused",
                        partial="".join(attempt_text),
                    ) from exc
                last_error = exc
                if exc.code == "fallback_paused":
                    raise
                if not next_target:
                    raise
                mid_answer = bool(attempt_text)
                if mid_answer and not auto_continue:
                    raise self.host.ProviderError(
                        f"“{target['label']}” failed after it started answering, and "
                        "automatic mid-answer continuation is off. The partial answer "
                        "was kept; send a new message to try again.",
                        code="fallback_paused",
                        partial="".join(attempt_text),
                    ) from exc
                yield self.host.ChatChunk(
                    event={
                        "kind": "fallback_switch",
                        "from": target["label"],
                        "to": next_target["label"],
                        "from_connection_id": target["connection_id"],
                        "to_connection_id": next_target["connection_id"],
                        "to_model": next_target["model"],
                        "reason": str(exc),
                        "mid_answer": mid_answer,
                        "code": exc.code,
                    }
                )
                continue
            except Exception as exc:
                error = self.host.ProviderError(
                    f"“{target['label']}” failed: {exc}",
                    code="provider_error",
                )
                last_error = error
                if attempt_tools:
                    raise self.host.ProviderError(
                        "Fallback paused because a tool call was in progress.",
                        code="fallback_paused",
                        partial="".join(attempt_text),
                    ) from exc
                if not next_target:
                    raise error from exc
                mid_answer = bool(attempt_text)
                if mid_answer and not auto_continue:
                    raise self.host.ProviderError(
                        f"“{target['label']}” failed after it started answering, and "
                        "automatic mid-answer continuation is off.",
                        code="fallback_paused",
                        partial="".join(attempt_text),
                    ) from exc
                yield self.host.ChatChunk(
                    event={
                        "kind": "fallback_switch",
                        "from": target["label"],
                        "to": next_target["label"],
                        "from_connection_id": target["connection_id"],
                        "to_connection_id": next_target["connection_id"],
                        "to_model": next_target["model"],
                        "reason": str(error),
                        "mid_answer": mid_answer,
                        "code": error.code,
                    }
                )
                continue

        if last_error:
            raise last_error
        raise self.host.ProviderError(
            "Every model in the fallback chain failed. Check the connection settings.",
            code="provider_error",
        )


def label_for(connection_id, model):
    return f"{connection_id} · {model}"


def register(host):
    return FallbackProvider(host)
