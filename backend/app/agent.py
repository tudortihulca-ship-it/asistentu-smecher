"""The agent loop: model -> tool calls -> approvals -> results -> answer."""
import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from . import audit, db, ollama, permissions, tools, trace
from . import settings as settings_mod
from .config import WORKSPACE_DIR
from .permissions import ApprovalManager

Broadcast = Callable[[dict[str, Any]], Awaitable[None]]

SYSTEM_PROMPT = f"""You are ACE, a personal AI assistant running locally on a Windows PC.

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


def ensure_model_answer(
    user_text: str, answer: str, current: str, installed: list[str]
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
        return canonical_model_answer(current, installed)
    return answer


class Agent:
    def __init__(self, broadcast: Broadcast, approvals: ApprovalManager) -> None:
        self.broadcast = broadcast
        self.approvals = approvals

    async def _emit(self, payload: dict[str, Any]) -> None:
        await self.broadcast(payload)

    async def run(self, session_id: str, model: str, user_text: str) -> None:
        config = settings_mod.get_settings()
        trace_started = time.monotonic()
        session = db.get_session(session_id)
        if not session:
            trace.error("Session not found.")
            await self._emit(
                {"type": "error", "session_id": session_id, "error": "Session not found."}
            )
            return

        trace.chat_start(session_id, model or config.get("default_model", ""), user_text)

        current = await ollama.status()
        if not current.get("online"):
            message = "Ollama is not running. Start it from the model menu, then try again."
            trace.error(message)
            await self._emit(
                {
                    "type": "error",
                    "session_id": session_id,
                    "error": message,
                }
            )
            return
        installed = [str(item.get("name")) for item in current.get("models", [])]
        if not installed:
            message = (
                "No Ollama models are installed. Run 'ollama pull qwen2.5:1.5b' "
                "(or another model), then refresh."
            )
            trace.error(message)
            await self._emit(
                {
                    "type": "error",
                    "session_id": session_id,
                    "error": message,
                }
            )
            return

        requested = (model or config.get("default_model") or "").strip()
        if not requested:
            smallest = min(
                current.get("models", []),
                key=lambda item: item.get("size") or 0,
                default=None,
            )
            requested = str(smallest.get("name")) if smallest else installed[0]
        if requested not in installed:
            base_requested = requested.split(":")[0]
            match = next(
                (name for name in installed if name.split(":")[0] == base_requested),
                None,
            )
            if not match:
                message = f"Model '{requested}' is not installed. Available: {', '.join(installed)}"
                trace.error(message)
                await self._emit(
                    {
                        "type": "error",
                        "session_id": session_id,
                        "error": message,
                    }
                )
                return
            requested = match

        trace.model(requested)

        history_before = db.get_messages(session_id, limit=1)
        db.add_message(session_id, "user", user_text)
        if not history_before:
            title = " ".join(user_text.split())[:70] or "New chat"
            db.update_session_title(session_id, title)

        history = db.get_messages(session_id, limit=60)
        runtime_note = (
            f'Runtime facts: current model "{requested}"; '
            f"installed models: {', '.join(installed)}.\n"
        )
        conversation: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT + "\n\n" + runtime_note}
        ] + [
            {"role": message["role"], "content": message["content"]}
            for message in history
            if message["role"] in ("user", "assistant")
        ]

        await self._emit(
            {"type": "assistant_start", "session_id": session_id, "model": requested}
        )

        emitted: list[str] = []
        last_text = ""
        steps_used = 0
        final_text = ""
        max_steps = int(config.get("max_steps", 12))
        temperature = float(config.get("temperature", 0.4))

        try:
            for step in range(max_steps):
                steps_used = step + 1
                content_parts: list[str] = []
                tool_calls: list[dict[str, Any]] = []
                stats: dict[str, Any] = {}

                trace.request(
                    step + 1,
                    max_steps,
                    len(conversation),
                    len(tools.TOOLS_SCHEMA),
                    temperature,
                )

                async for chunk in ollama.chat_stream(
                    requested,
                    conversation,
                    tools.TOOLS_SCHEMA,
                    temperature,
                ):
                    if chunk.get("error"):
                        raise RuntimeError(str(chunk.get("error")))
                    message = chunk.get("message") or {}
                    content = message.get("content") or ""
                    if content:
                        content_parts.append(content)
                        emitted.append(content)
                        trace.token(content)
                        await self._emit(
                            {"type": "token", "session_id": session_id, "text": content}
                        )
                    if message.get("tool_calls"):
                        tool_calls.extend(message["tool_calls"])
                    if chunk.get("done"):
                        stats = chunk
                        break

                trace.step_stats(stats)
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

                    call_id = uuid.uuid4().hex[:10]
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
                                    "current_model": requested,
                                    "installed_models": installed,
                                }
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
                user_text, final_text, requested, installed
            )

            db.add_message(session_id, "assistant", final_text)
            trace.finished(final_text, steps_used, time.monotonic() - trace_started)
            await self._emit(
                {
                    "type": "done",
                    "session_id": session_id,
                    "message": final_text,
                    "model": requested,
                    "steps": steps_used,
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
        except Exception as exc:
            trace.error(f"{type(exc).__name__}: {exc}")
            await self._emit(
                {"type": "error", "session_id": session_id, "error": str(exc)}
            )
