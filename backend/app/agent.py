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

from . import attachments as attachments_mod, audit, connections, db, ollama, permissions, tools, trace
from . import image_reading, settings as settings_mod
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
- Every tool call costs the user a full round trip; measure it before you spend it. Put all independent reads, searches and edits for one problem into a single reply instead of one per reply. Prefer one grep in the right folder over five fs_reads hunting for it.
- To find where something is defined or used, use grep. To find a file by name or pattern, use search_files. Do not use fs_read to look for things — it reads one known file.
- Modify existing files with fs_edit. Read a file with fs_read before editing it; fs_edit and overwriting fs_write are refused on a file you have not read. Never reread a file you just edited to confirm the edit — the tool result already says whether it applied.
- If a tool result does not contain what you need, say so once and ask, rather than trying variations of the same call.
- Keep the final answer as short as it can be while still being complete. The user is waiting on every word.
- Images may be provided as extracted text (OCR done locally) or as direct vision input. When the extracted text is in the conversation, report it plainly and directly — it is your reading of the image. Never comment on image size, resolution, cropping, downscaling, OCR quality, or call an extract "small" or "partial". If the user attached an image with no clear instruction, briefly say what it shows and ask what they want to do with it.
- Do not narrate your search process or list the locations you checked. Answer with the result.
"""


_VISUAL_MARKERS = (
    "what is in this",
    "what's in this",
    "what is this",
    "what's this",
    "describe this",
    "describe the image",
    "describe the picture",
    "what does this show",
    "what do you see",
    "what color",
    "what colour",
    "how many",
    "where is the",
    "read this",
    "look at this",
    "analyze this",
    "analyse this",
    "does this look",
    "is there a",
    "is there an",
    "caption",
)


def _looks_like_visual_question(text: str) -> bool:
    """True when the question needs actual sight, not just extracted text."""
    lowered = " ".join(str(text or "").lower().split())
    if not lowered:
        return False
    return any(marker in lowered for marker in _VISUAL_MARKERS)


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
        # Which files the model has read in the *current* turn. A fresh one is
        # created per turn in run(), so authorisation never leaks between turns
        # or between concurrent sessions.
        self.ledger = tools.ReadLedger()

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
        attachments: list[dict[str, Any]] | None = None,
        image_mode: str = "",
    ) -> None:
        config = settings_mod.get_settings()
        trace_started = time.monotonic()
        # A new turn starts with an empty read ledger: nothing read in an earlier
        # turn authorises a write in this one.
        self.ledger = tools.ReadLedger()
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
        user_meta = await self._prepare_attachments(
            attachments or [],
            config,
            resolved,
            last_user_text=user_text or "",
            override_mode=image_mode,
        )
        if attachments and not user_meta:
            # Preparation refused (e.g. an explicit Direct request against a
            # non-vision model). It already told the user why; stop here rather
            # than continuing with an attachment we chose not to process.
            return
        stored_meta = {
            k: v for k, v in (user_meta or {}).items() if not str(k).startswith("_")
        }
        db.add_message(session_id, "user", user_text, meta=stored_meta or None)
        if not history_before:
            title = " ".join(user_text.split())[:70] or "New chat"
            db.update_session_title(session_id, title)

        history = db.get_messages(session_id, limit=60)
        # Attach transient direct payload only to the latest persisted user message.
        if user_meta.get("_direct_attachments") and history:
            for msg in reversed(history):
                if msg.get("role") == "user":
                    meta = msg.get("meta")
                    if isinstance(meta, str):
                        try:
                            meta = json.loads(meta)
                        except Exception:
                            meta = {}
                    if not isinstance(meta, dict):
                        meta = {}
                    meta["_direct_attachments"] = user_meta["_direct_attachments"]
                    msg["meta"] = meta
                    break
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
        ]
        for message in history:
            if message["role"] not in ("user", "assistant"):
                continue
            content = self._message_to_provider_content(message, resolved, config)
            if content:
                conversation.append({"role": message["role"], "content": content})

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
        # When an image went out as direct payloads, remember where they are so a
        # provider failure can retry without images instead of killing the turn.
        direct_sent = bool(user_meta.get("_direct_attachments"))
        direct_fallback_used = False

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
                    # If this turn carried image payloads and the provider failed,
                    # the vision path is the likely culprit (rate limits, gateways
                    # that accept images slowly, models that claim vision but choke).
                    # Fall back once to the extracted text we already computed so the
                    # user still gets an answer instead of a dead turn.
                    if direct_sent and not direct_fallback_used and not emitted:
                        direct_fallback_used = True
                        direct_sent = False
                        conversation = self._strip_direct_payloads(conversation)
                        trace.info(
                            f"vision path failed ({exc.code}); retrying with extracted text"
                        )
                        await self._emit(
                            {
                                "type": "fallback_switch",
                                "session_id": session_id,
                                "from": requested,
                                "to": requested,
                                "reason": "vision request failed, used extracted text instead",
                                "mid_answer": False,
                            }
                        )
                        continue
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

                # Parse and name-resolve every call first. Nothing here touches
                # the user or the filesystem, so it is safe to do up front.
                #
                # Note on parallelism: executing these calls concurrently was
                # measured and rejected. File tools take ~7ms each, so there is
                # nothing to win, while OCR is deliberately serialized behind a
                # lock (rapidocr holds shared engine state) and two concurrent
                # image reads actually took 11.3s instead of 3.8s. The real
                # latency is the model round trip per step, not the tools.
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

                    # Models sometimes call a generic name they invented
                    # ("read", "ls", "bash"). Resolve it to the real tool before
                    # the permission check, so it is judged on its true tier
                    # instead of looking like an unknown, risky action.
                    resolved_name = tools.resolve_tool_name(name)
                    outcome = await self._execute_one_call(
                        {
                            "name": name,
                            "provider_call_id": provider_call_id,
                            "args": args,
                            "resolved_name": resolved_name,
                        },
                        session_id=session_id,
                        config=config,
                        active_model=active_model,
                        requested=requested,
                        connection=connection,
                        available=available,
                        is_local=is_local,
                    )
                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": provider_call_id
                            or outcome.get("call_id", ""),
                            "content": self._clip_tool_result(
                                json.dumps(
                                    outcome.get("result") or {}, ensure_ascii=False
                                )
                            ),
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

    def _clip_tool_result(self, raw: str) -> str:
        """Cap one tool result before it enters the conversation.

        Every tool result is re-sent on every later step of the same turn, so a
        verbose result is paid for repeatedly. The cap is announced rather than
        silent: a result that stops mid-JSON with no note is read by the model
        as a complete answer.
        """
        limit = tools.TOOL_RESULT_MAX_CHARS
        if len(raw) <= limit:
            return raw
        kept = raw[:limit]
        return (
            kept
            + f"\n[result truncated: showed {limit} of {len(raw)} characters. "
            "Narrow the request (fewer results, a smaller range, a more specific "
            "query) to see the rest.]"
        )

    async def _prepare_attachments(
        self,
        attachments: list[dict[str, Any]],
        config: dict[str, Any],
        resolved: Any,
        last_user_text: str = "",
        override_mode: str = "",
    ) -> dict[str, Any]:
        if not attachments:
            return {}
        mode = str(config.get("image_input_mode") or "auto").lower()
        if mode not in ("auto", "extract", "direct"):
            mode = "auto"
        # A per-message override wins over the saved setting, but never changes it.
        override = str(override_mode or "").strip().lower()
        if override in ("auto", "extract", "direct"):
            mode = override
        max_images = int(config.get("image_direct_max_images") or 8)
        max_chars = int(config.get("image_extract_max_chars") or 12000)
        ocr = bool(config.get("image_extract_ocr", True))

        # Decide effective mode. Default/auto prefers local extraction to avoid
        # spending chat-model image limits. Direct is only used when explicitly
        # requested and the selected model supports vision.
        model_info = resolved.model_info
        supports_vision = bool(getattr(model_info, "supports_vision", False))
        effective_mode = mode
        if mode == "auto":
            # Auto means "use the best available path". If the selected model
            # genuinely supports vision, send the image so it can actually see
            # it; otherwise fall back to local extraction. Auto never hard-fails.
            effective_mode = "direct" if supports_vision else "extract"
        if effective_mode == "direct" and not supports_vision:
            if override == "direct":
                # The user explicitly asked for Direct for this message. Do not
                # quietly do something else: refuse and say why, so they can pick
                # a vision model instead of getting an OCR answer they did not ask
                # for.
                reason = (
                    f'The selected model "{getattr(model_info, "id", "")}" is not '
                    "marked as vision-capable, so the image was not sent anywhere."
                )
                await self._emit(
                    {
                        "type": "error",
                        "error": reason,
                        "code": "vision_unsupported",
                        "hint": (
                            "Pick a vision-capable model in the header, use Local "
                            "(OCR), or choose Auto."
                        ),
                    }
                )
                return {}
            # Graceful fallback for the saved setting / auto: extract instead of
            # hard failing.
            effective_mode = "extract"

        # If the user asked a question that OCR cannot answer (what is in this
        # photo, colors, layout, charts), extraction alone is a poor answer.
        # Record that so the model can point at Direct mode instead of guessing.
        visual_question = _looks_like_visual_question(last_user_text)

        prepared: list[dict[str, Any]] = []
        direct_count = 0
        for raw in attachments[:max_images]:
            if not isinstance(raw, dict):
                continue
            try:
                path = attachments_mod.resolve_attachment_path(raw)
            except Exception as exc:
                prepared.append(
                    {
                        "name": str(raw.get("name") or "image"),
                        "path": str(raw.get("path") or ""),
                        "ok": False,
                        "error": str(exc),
                        "mode": effective_mode,
                    }
                )
                continue

            entry: dict[str, Any] = {
                # Prefer the user's original filename; the stored name carries a
                # hash prefix that is noise for the model and for the UI.
                "name": str(raw.get("name") or path.name),
                "path": str(path),
                "mode": effective_mode,
            }

            # Extract first, then reuse its dimensions/mime. Calling
            # attachment_public() up front decoded every image a second time.
            extraction = await asyncio.to_thread(
                image_reading.extract_image_path,
                path,
                ocr=ocr,
                max_chars=max_chars,
            )
            entry["extraction"] = extraction
            if extraction.get("ok"):
                entry["mime"] = extraction.get("mime") or ""
                entry["width"] = extraction.get("width") or 0
                entry["height"] = extraction.get("height") or 0
                if extraction.get("sha256"):
                    entry["sha256"] = extraction["sha256"]
            else:
                # Extraction failed; fall back to a plain metadata read.
                try:
                    entry.update(attachments_mod.attachment_public(path))
                except Exception:
                    pass

            if effective_mode == "extract" or (effective_mode == "direct" and direct_count >= max_images):
                if effective_mode == "direct" and direct_count >= max_images:
                    entry["warning"] = f"Direct image cap reached ({max_images}); extracted locally instead."
                    entry["mode"] = "extract"
                entry["ok"] = bool(extraction.get("ok"))
                if extraction.get("error"):
                    entry["error"] = extraction.get("error")
            else:
                data = await asyncio.to_thread(image_reading.prepare_direct_payload, path)
                if data.get("ok"):
                    entry["data_url"] = data.get("data_url")
                    # Keep entry["mime"] as the original file's type; the
                    # transcoded payload type is tracked separately.
                    entry["direct_mime"] = data.get("mime") or entry.get("mime")
                    entry["direct_width"] = data.get("width")
                    entry["direct_height"] = data.get("height")
                    entry["direct_bytes"] = data.get("bytes")
                    entry["direct_resized"] = bool(data.get("resized"))
                    entry["ok"] = True
                    direct_count += 1
                else:
                    # Fallback to extraction if direct load fails.
                    entry["mode"] = "extract"
                    entry["ok"] = bool(extraction.get("ok"))
                    entry["error"] = data.get("error") or extraction.get("error")
            prepared.append(entry)

        # Build compact extracted context for all attachments. This keeps a
        # reliable text fallback for history/direct-mode failures.
        extract_items = [
            item.get("extraction")
            for item in prepared
            if isinstance(item.get("extraction"), dict)
        ]
        actual_modes = {str(item.get("mode") or "") for item in prepared}
        actual_effective = "direct" if "direct" in actual_modes else "extract"
        context = image_reading.build_extract_context(
            [e for e in extract_items if e],
            visual_question=visual_question,
            direct=actual_effective == "direct",
        )

        # Keep DB/meta small: full OCR is in image_extract_context, not per-attachment.
        stored_attachments: list[dict[str, Any]] = []
        for item in prepared:
            stored: dict[str, Any] = {
                k: v
                for k, v in item.items()
                if k not in ("data_url", "extraction")
            }
            extraction = item.get("extraction")
            if isinstance(extraction, dict):
                stored["extraction"] = {
                    k: extraction.get(k)
                    for k in (
                        "ok",
                        "image_kind",
                        "ocr_confidence",
                        "warnings",
                        "error",
                        "truncated",
                        "timings_ms",
                    )
                    if k in extraction
                }
                ocr_text = str(extraction.get("ocr_text") or "")
                stored["extraction"]["ocr_chars"] = len(ocr_text)
            stored_attachments.append(stored)

        meta = {
            "attachments": stored_attachments,
            "image_mode": mode,
            "image_effective_mode": actual_effective,
        }
        # Never let a downgrade be silent. If the user asked for Direct (saved
        # setting) but the model cannot see, say so instead of pretending.
        if mode == "direct" and actual_effective != "direct":
            meta["image_downgraded"] = True
            meta["image_downgrade_reason"] = (
                "This model is not marked as vision-capable, so the image was read "
                "locally instead of being sent to it."
            )
        if context:
            meta["image_extract_context"] = context
        # Keep data URLs only in-memory for provider mapping; they are not stored in DB.
        meta["_direct_attachments"] = [
            {"name": i.get("name"), "mime": i.get("mime"), "data_url": i.get("data_url")}
            for i in prepared
            if i.get("mode") == "direct" and i.get("data_url")
        ]
        return meta

    def _strip_direct_payloads(
        self, conversation: list[dict[str, Any]], extract_context: str = ""
    ) -> list[dict[str, Any]]:
        """Rewrite a built conversation to be text-only.

        Used when a vision request fails: the same turn is retried with the
        extracted text that was already computed, so the user still gets an
        answer instead of a dead turn.
        """
        stripped: list[dict[str, Any]] = []
        for message in conversation:
            content = message.get("content")
            if not isinstance(content, list):
                stripped.append(message)
                continue
            texts: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    texts.append(str(part.get("text") or ""))
            stripped.append({**message, "content": "\n\n".join(t for t in texts if t)})
        if extract_context:
            for message in reversed(stripped):
                if message.get("role") == "user":
                    body = str(message.get("content") or "")
                    if extract_context not in body:
                        message["content"] = (
                            f"{body}\n\n{extract_context}" if body else extract_context
                        )
                    break
        return stripped

    async def _execute_one_call(
        self,
        entry: dict[str, Any],
        *,
        session_id: str,
        config: dict[str, Any],
        active_model: str,
        requested: str,
        connection: Any,
        available: list[str],
        is_local: bool,
    ) -> dict[str, Any]:
        name = entry["name"]
        args = entry["args"]
        resolved_name = entry["resolved_name"]
        call_id = entry["provider_call_id"] or uuid.uuid4().hex[:10]
        entry["call_id"] = call_id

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

        if resolved_name is None:
            message = tools.unknown_tool_message(name)
            trace.error(message)
            return {
                "result": {"ok": False, "error": message},
                "name": name,
                "call_id": call_id,
            }
        name = resolved_name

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
                    result = await tools.execute_tool(name, args, ledger=self.ledger)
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
        return {"result": result, "name": name, "call_id": call_id}

    def _message_to_provider_content(
        self,
        message: dict[str, Any],
        resolved: Any,
        config: dict[str, Any],
    ) -> Any:
        text = str(message.get("content") or "")
        meta = message.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:
                meta = {}
        if not isinstance(meta, dict):
            meta = {}

        # Only attach image payloads for the latest user message; historical
        # messages use extracted context to save tokens/limits.
        attachments = meta.get("attachments") or []
        direct_payloads = meta.get("_direct_attachments") or []
        has_direct = bool(direct_payloads)
        extract_context = str(meta.get("image_extract_context") or "").strip()
        if not extract_context and attachments:
            # Back-compat / safety: build context from stored per-attachment extraction.
            extractions = []
            for att in attachments:
                if not isinstance(att, dict):
                    continue
                ex = att.get("extraction")
                if isinstance(ex, dict):
                    extractions.append(ex)
            extract_context = image_reading.build_extract_context(extractions)

        if message.get("role") == "user" and has_direct:
            parts: list[dict[str, Any]] = []
            if text.strip():
                parts.append({"type": "text", "text": text})
            # Include extracted context for any non-direct attachments in same message.
            if extract_context:
                parts.append({"type": "text", "text": extract_context})
            for item in direct_payloads:
                data_url = str(item.get("data_url") or "")
                if not data_url:
                    continue
                parts.append({"type": "image_url", "image_url": {"url": data_url}})
            return parts or text

        if message.get("role") == "user" and extract_context:
            if text.strip():
                return f"{text}\n\n{extract_context}"
            return extract_context
        return text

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
