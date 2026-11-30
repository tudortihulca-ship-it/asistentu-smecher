"""The agent loop: model -> tool calls -> approvals -> results -> answer.

The loop is provider-agnostic.  It resolves a connection (local Ollama,
built-in cloud adapter, or an enabled provider plugin), then streams
normalized chunks from that provider.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from . import audit, connections, db, ollama, permissions, tools, trace
from . import settings as settings_mod
from .config import WORKSPACE_DIR
from .permissions import ApprovalManager
from .providers.base import ProviderError, estimate_cost

Broadcast = Callable[[dict[str, Any]], Awaitable[None]]

SYSTEM_PROMPT = f"""You are ACE, a personal AI assistant for a Windows PC.

Rules:
- Be concise, direct and honest. No flattery.
- Use tools to inspect reality before making claims about files or the system.
- For files, folders, or system state, call the matching tool even if earlier messages contain an answer; earlier results may be stale.
- Never invent tool output, and never claim an action succeeded unless a tool result says so.
- Read before writing. Prefer the smallest safe action.
- Deletions go to the Recycle Bin. The app asks the user to approve risky actions.
- Shell commands run in PowerShell. Use them only when needed, and quote paths that contain spaces.
- If the user denies an action, stop and ask how they want to proceed.
- The ACE workspace is {WORKSPACE_DIR}. Use it (or "/workspace") for the workspace root; relative paths resolve there. Environment variables like %USERPROFILE% are expanded.
- When a task is done, summarize what changed and where.
"""


def is_model_question(text: str) -> bool:
    """True only for questions about ACE's own model or installed models."""
    lowered = " ".join(str(text).lower().split())
    if "model" not in lowered and "llm" not in lowered:
        return False
    advice_markers = (
        "recommend",
        "suggest",
        "should i",
        "should we",
        "should ace",
        "best model",
        "model is best",
        "choose",
        "pick",
        "for coding",
        "for writing",
        "for programming",
    )
    if any(marker in lowered for marker in advice_markers):
        return False
    patterns = (
        r"\b(what|which)\s+(ai\s+|language\s+)?(model|llm)s?\b.*\b(are|is|does|do)\b.*\b(you|ace|this app|this assistant|this program)\b",
        r"\b(what|which)\s+(ai\s+|language\s+)?(model|llm)s?\b.*\b(you|ace)\b",
        r"\b(are|is)\s+(you|ace)\b.*\b(model|llm)\b",
        r"\b(what|which)\s+(ai\s+|language\s+)?(model|llm)\s+is\s+this\b",
        r"\b(what|which)\s+(ai\s+|language\s+)?(model|llm)s?\b.*\b(do|does)\s+(i|we)\s+have\b",
        r"\b(what|which)\s+(ai\s+|language\s+)?(model|llm)s?\b.*\b(on this (pc|computer|machine)|locally)\b",
        r"\b(installed|available|downloaded|pulled)\b.*\b(models?|llms?)\b",
        r"\b(models?|llms?)\b.*\b(installed|available|downloaded|pulled)\b",
        r"^\s*(list|show)\s+(the\s+)?(installed\s+)?(models?|llms?)\b",
    )
    return any(re.search(pattern, lowered) for pattern in patterns)


def canonical_model_answer(current: str, installed: list[str]) -> str:
    return (
        f'ACE is running on the local Ollama model "{current}". '
        f'Installed models: {", ".join(installed)}.'
    )


def canonical_connection_answer(
    current: str, connection_label: str, available: list[str]
) -> str:
    listed = ", ".join(available) if available else "none listed"
    return (
        f'ACE is running on the "{connection_label}" connection with the model '
        f'"{current}". Available models: {listed}.'
    )


def ensure_model_answer(
    user_text: str,
    answer: str,
    current: str,
    installed: list[str],
    connection_label: str = "",
    is_local: bool = True,
) -> str:
    """Guarantee accurate self-knowledge even when a small model drifts."""
    if not is_model_question(user_text):
        return answer
    lowered = answer.lower()
    lowered_question = user_text.lower()
    missing_current = current.lower() not in lowered
    asks_installed = "install" in lowered_question or "available" in lowered_question
    missing_installed = asks_installed and not all(
        name.lower() in lowered for name in installed
    )
    if missing_current or missing_installed:
        if is_local:
            return canonical_model_answer(current, installed)
        return canonical_connection_answer(
            current, connection_label or "cloud", installed
        )
    return answer


def _clean_model_id(value: Any) -> str:
    return str(value or "").strip()


class Agent:
    def __init__(self, broadcast: Broadcast, approvals: ApprovalManager) -> None:
        self.broadcast = broadcast
        self.approvals = approvals

    async def _emit(self, payload: dict[str, Any]) -> None:
        await self.broadcast(payload)

    async def _fail(self, session_id: str, message: str, **extra: Any) -> None:
        trace.error(message)
        await self._emit(
            {"type": "error", "session_id": session_id, "error": message, **extra}
        )

    async def _local_status(self) -> tuple[list[str], dict[str, Any]]:
        status = await ollama.status()
        installed = [
            str(item.get("name"))
            for item in status.get("models", [])
            if item.get("name")
        ]
        return installed, status

    async def run(
        self,
        session_id: str,
        model: str,
        user_text: str,
        connection_id: str = "",
        model_cost: str = "",
    ) -> None:
        config = settings_mod.get_settings()
        trace_started = time.monotonic()
        session = db.get_session(session_id)
        if not session:
            trace.error("Session not found.")
            await self._emit(
                {"type": "error", "session_id": session_id, "error": "Session not found."}
            )
            return

        trace.chat_start(
            session_id,
            model or config.get("default_model", ""),
            user_text,
        )

        try:
            resolved = await connections.resolve_model(
                connection_id, model, cost=model_cost
            )
        except ProviderError as exc:
            await self._fail(session_id, str(exc), code=exc.code)
            return

        connection = resolved.connection
        requested = resolved.model
        models = resolved.models
        is_local = connection.kind == "ollama"

        if is_local:
            installed, local_status = await self._local_status()
            if not local_status.get("online"):
                await self._fail(
                    session_id,
                    "Ollama is not running. Start it from the model menu, then try again.",
                )
                return
            if not installed:
                await self._fail(
                    session_id,
                    "No Ollama models are installed. Run 'ollama pull qwen2.5:1.5b' "
                    "(or another model), then refresh.",
                )
                return
            if not requested:
                requested = installed[0]
            match = next((name for name in installed if name == requested), None)
            if not match and ":" not in requested:
                match = next(
                    (name for name in installed if name.split(":")[0] == requested),
                    None,
                )
            if not match:
                await self._fail(
                    session_id,
                    f"Model '{requested}' is not installed. Available: {', '.join(installed)}",
                )
                return
            requested = match
            available = installed
        else:
            available = [info.id for info in models]

        trace.model(requested)
        trace.info(
            f"provider {connection.kind} · {connection.label} · {requested}"
        )

        history_before = db.get_messages(session_id, limit=1)
        db.add_message(session_id, "user", user_text)
        if not history_before:
            title = " ".join(user_text.split())[:70] or "New chat"
            db.update_session_title(session_id, title)

        history = db.get_messages(session_id, limit=60)
        runtime_note = (
            f'Runtime facts: connection "{connection.label}" ({connection.kind}); '
            f'current model "{requested}".\n'
        )
        if available:
            runtime_note += (
                "Models available on this connection: "
                + ", ".join(available[:80])
                + ".\n"
            )
        if connection.kind == "fallback_llm":
            runtime_note += (
                "This connection is a fallback chain. ACE may switch models "
                "automatically if a provider fails; a visible divider marks any "
                "mid-answer switch. Do not mention internal failover unless the "
                "user asks about it.\n"
            )
        conversation: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT + "\n\n" + runtime_note}
        ] + [
            {"role": message["role"], "content": message["content"]}
            for message in history
            if message["role"] in ("user", "assistant")
        ]

        await self._emit(
            {
                "type": "assistant_start",
                "session_id": session_id,
                "model": requested,
                "connection_id": connection.id,
                "connection_label": connection.label,
                "provider": connection.kind,
            }
        )

        emitted: list[str] = []
        last_text = ""
        steps_used = 0
        final_text = ""
        max_steps = int(config.get("max_steps", 12))
        temperature = float(config.get("temperature", 0.4))
        pricing = resolved.pricing
        active_model = requested

        try:
            for step in range(max_steps):
                steps_used = step + 1
                content_parts: list[str] = []
                tool_calls: list[dict[str, Any]] = []
                usage: dict[str, Any] = {}
                stats: dict[str, Any] = {}

                trace.request(
                    step + 1,
                    max_steps,
                    len(conversation),
                    len(tools.TOOLS_SCHEMA),
                    temperature,
                )
                step_started = time.monotonic()

                try:
                    async for chunk in resolved.provider.chat_stream(
                        connection,
                        resolved.secret,
                        requested,
                        conversation,
                        tools.TOOLS_SCHEMA,
                        temperature,
                    ):
                        event = chunk.event or {}
                        if event.get("kind") == "fallback_switch":
                            await self._emit(
                                {
                                    "type": "fallback_switch",
                                    "session_id": session_id,
                                    **{
                                        key: value
                                        for key, value in event.items()
                                        if key != "kind"
                                    },
                                }
                            )
                            if event.get("mid_answer"):
                                target = str(event.get("to") or "the next model")
                                divider = (
                                    f"\n\n---\n*Fallback: continued with {target}.*\n\n"
                                )
                                content_parts.append(divider)
                                emitted.append(divider)
                                await self._emit(
                                    {
                                        "type": "token",
                                        "session_id": session_id,
                                        "text": divider,
                                    }
                                )
                                active_model = str(
                                    event.get("to_model") or active_model
                                )
                        if chunk.error:
                            raise ProviderError(
                                str(chunk.error), code="provider_error"
                            )
                        if chunk.content:
                            content_parts.append(chunk.content)
                            emitted.append(chunk.content)
                            trace.token(chunk.content)
                            await self._emit(
                                {
                                    "type": "token",
                                    "session_id": session_id,
                                    "text": chunk.content,
                                }
                            )
                        if chunk.tool_calls:
                            tool_calls.extend(chunk.tool_calls)
                        if chunk.usage:
                            usage = dict(chunk.usage)
                        if chunk.stats:
                            stats.update(chunk.stats)
                        if chunk.done:
                            break
                except ProviderError as exc:
                    self._record_usage(
                        session_id,
                        connection,
                        requested,
                        usage,
                        pricing,
                        int((time.monotonic() - step_started) * 1000),
                        "error",
                        str(exc),
                    )
                    raise

                trace.step_stats(stats)
                cost = self._record_usage(
                    session_id,
                    connection,
                    active_model,
                    usage,
                    pricing,
                    int((time.monotonic() - step_started) * 1000),
                    "ok",
                    None,
                )
                if usage:
                    await self._emit(
                        {
                            "type": "usage",
                            "session_id": session_id,
                            "connection_id": connection.id,
                            "model": active_model,
                            "usage": usage,
                            "cost": cost,
                            "session_usage": db.usage_for_session(session_id),
                        }
                    )

                text = "".join(content_parts)
                last_text = text

                if not tool_calls:
                    final_text = text
                    break

                conversation.append(
                    {"role": "assistant", "content": text, "tool_calls": tool_calls}
                )

                for call in tool_calls:
                    function = call.get("function") or {}
                    name = str(function.get("name") or "")
                    provider_call_id = str(call.get("id") or "")
                    raw_args = function.get("arguments")
                    if isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args)
                        except json.JSONDecodeError:
                            args = {"_raw": raw_args}
                    elif isinstance(raw_args, dict):
                        args = raw_args
                    else:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}

                    call_id = provider_call_id or uuid.uuid4().hex[:10]
                    await self._emit(
                        {
                            "type": "tool_call",
                            "session_id": session_id,
                            "id": call_id,
                            "name": name,
                            "args": audit.sanitize_args(args),
                        }
                    )
                    trace.tool_call(name, args)

                    decision, reason = permissions.decide(name, args, config)
                    tier = permissions.TIERS.get(name, "T2")
                    trace.policy(decision, reason, tier)
                    if decision == "ask":
                        approved, outcome = await self.approvals.request(
                            self.broadcast, session_id, name, args, reason, tier
                        )
                        trace.approval(outcome)
                        if approved:
                            decision = "approved"
                        elif outcome == "timeout":
                            decision = "timeout"
                        else:
                            decision = "denied"

                    started = time.monotonic()
                    if decision in ("deny", "denied", "timeout"):
                        if decision == "timeout":
                            error_text = "Timed out waiting for user approval."
                        elif decision == "deny":
                            error_text = f"Blocked: {reason}."
                        else:
                            error_text = "User denied this action."
                        result: dict[str, Any] = {"ok": False, "error": error_text}
                    else:
                        try:
                            if name == "model_info":
                                result = {
                                    "ok": True,
                                    "current_model": active_model,
                                    "connection_model": requested,
                                    "installed_models": available,
                                    "connection_id": connection.id,
                                    "connection_label": connection.label,
                                    "provider": connection.kind,
                                }
                                if not is_local:
                                    result["available_models"] = available
                            else:
                                result = await tools.execute_tool(name, args)
                        except Exception as exc:
                            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

                    duration_ms = int((time.monotonic() - started) * 1000)
                    if result.get("ok"):
                        error_text = None
                    elif result.get("error"):
                        error_text = str(result["error"])
                    elif result.get("timed_out"):
                        error_text = "Command timed out."
                    elif result.get("exit_code") is not None:
                        error_text = f"Exit code {result['exit_code']}."
                    else:
                        error_text = "Tool reported failure."
                    audit.log(
                        session_id,
                        name,
                        args,
                        decision,
                        result,
                        error_text,
                        duration_ms,
                    )
                    trace.tool_result(name, decision, result, duration_ms)
                    await self._emit(
                        {
                            "type": "tool_result",
                            "session_id": session_id,
                            "id": call_id,
                            "name": name,
                            "decision": decision,
                            "result": result,
                            "duration_ms": duration_ms,
                        }
                    )
                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": provider_call_id or call_id,
                            "content": json.dumps(result, ensure_ascii=False)[:20000],
                        }
                    )
                continue

            if not final_text:
                final_text = last_text or (
                    "I reached the step limit before finishing. "
                    "Try a smaller step or increase max steps in Settings."
                )

            final_text = ensure_model_answer(
                user_text,
                final_text,
                active_model,
                available,
                connection_label=connection.label,
                is_local=is_local,
            )

            db.add_message(session_id, "assistant", final_text)
            trace.finished(final_text, steps_used, time.monotonic() - trace_started)
            totals = db.usage_for_session(session_id)
            await self._emit(
                {
                    "type": "done",
                    "session_id": session_id,
                    "message": final_text,
                    "model": requested,
                    "connection_id": connection.id,
                    "connection_label": connection.label,
                    "provider": connection.kind,
                    "steps": steps_used,
                    "usage": totals,
                    "cost": totals.get("estimated_cost", 0),
                }
            )
        except asyncio.CancelledError:
            partial = "".join(emitted).strip()
            trace.stopped(partial, time.monotonic() - trace_started)
            if partial:
                db.add_message(
                    session_id,
                    "assistant",
                    partial,
                    meta={"interrupted": True},
                )
            await self._emit(
                {
                    "type": "stopped",
                    "session_id": session_id,
                    "message": partial,
                }
            )
            raise
        except ProviderError as exc:
            partial = "".join(emitted).strip()
            if partial:
                db.add_message(
                    session_id,
                    "assistant",
                    partial,
                    meta={"interrupted": True, "error": str(exc)},
                )
            trace.error(f"ProviderError [{exc.code}]: {exc}")
            await self._emit(
                {
                    "type": "error",
                    "session_id": session_id,
                    "error": str(exc),
                    "code": exc.code,
                    "partial": partial,
                }
            )
        except Exception as exc:
            partial = "".join(emitted).strip()
            if partial:
                db.add_message(
                    session_id,
                    "assistant",
                    partial,
                    meta={"interrupted": True, "error": str(exc)},
                )
            trace.error(f"{type(exc).__name__}: {exc}")
            await self._emit(
                {
                    "type": "error",
                    "session_id": session_id,
                    "error": str(exc),
                    "partial": partial,
                }
            )

    def _record_usage(
        self,
        session_id: str,
        connection: Any,
        model: str,
        usage: dict[str, Any],
        pricing: Any,
        duration_ms: int,
        status: str,
        error: Any,
    ) -> Any:
        prompt = int((usage or {}).get("prompt_tokens") or 0)
        completion = int((usage or {}).get("completion_tokens") or 0)
        total = int((usage or {}).get("total_tokens") or (prompt + completion))
        if connection.kind == "ollama":
            cost: Any = 0.0
        else:
            cost = estimate_cost(pricing, prompt, completion)
        try:
            db.add_usage(
                session_id=session_id,
                connection_id=connection.id,
                connection_label=connection.label,
                provider=connection.kind,
                model=model,
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                estimated_cost=cost,
                duration_ms=duration_ms,
                status=status,
                error=str(error)[:500] if error else None,
            )
        except Exception:
            pass
        return cost
