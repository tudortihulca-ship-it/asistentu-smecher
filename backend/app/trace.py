"""Human-readable AI trace log, shown live in the second console window."""
import json
import threading
from datetime import datetime
from typing import Any, Optional

from .config import AI_TRACE_PATH

_lock = threading.Lock()


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _write(line: str) -> None:
    with _lock:
        AI_TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AI_TRACE_PATH.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")


def _line(tag: str, message: str) -> None:
    _write(f"[{_now()}] {tag:<8} {message}")


def _one_line(text: str, limit: int = 0) -> str:
    clean = (
        str(text)
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    if limit and len(clean) > limit:
        clean = clean[:limit] + "…"
    return clean


def _preview(value: Any, limit: int = 700) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        text = str(value)
    return _one_line(text, limit)


def reset() -> None:
    AI_TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    AI_TRACE_PATH.write_text("", encoding="utf-8")


def chat_start(session_id: str, model_hint: str, user_text: str) -> None:
    _write("")
    _write("=" * 78)
    _write(f"CHAT  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  session {session_id[:10]}")
    _write(f"model  {model_hint or '(auto)'}")
    _write(f"user   {_one_line(user_text, 600)}")
    _write("-" * 78)


def model(name: str) -> None:
    _line("MODEL", name)


def request(
    step: int,
    max_steps: int,
    message_count: int,
    tool_count: int,
    temperature: float,
) -> None:
    _line(
        "REQUEST",
        f"step {step}/{max_steps} · {message_count} messages · "
        f"{tool_count} tools · temp {temperature:g}",
    )


def token(text: str) -> None:
    if not text:
        return
    _line("TOKEN", _one_line(text, 2000))


def tool_call(name: str, args: Any) -> None:
    _line("TOOL", f"{name} {_preview(args, 900)}")


def policy(decision: str, reason: str, tier: str) -> None:
    _line("POLICY", f"{tier} {decision} — {reason}")


def approval(outcome: str) -> None:
    _line("APPROVAL", outcome)


def tool_result(name: str, decision: str, result: Any, duration_ms: int) -> None:
    ok = isinstance(result, dict) and result.get("ok")
    mark = "ok" if ok else "error"
    detail = ""
    if isinstance(result, dict):
        if result.get("error"):
            detail = f" · {_one_line(result['error'], 300)}"
        else:
            keys = [key for key in result.keys() if key != "ok"]
            detail = f" · {', '.join(keys[:8])}"
    _line(
        "RESULT",
        f"{name} [{decision}] {mark} in {duration_ms} ms{detail}",
    )


def step_stats(stats: dict[str, Any]) -> None:
    if not stats:
        return
    parts: list[str] = []
    load_ns = stats.get("load_duration")
    if load_ns:
        parts.append(f"load {load_ns / 1e9:.1f}s")
    prompt_count = stats.get("prompt_eval_count")
    if prompt_count:
        parts.append(f"prompt {prompt_count} tok")
    eval_count = stats.get("eval_count")
    eval_ns = stats.get("eval_duration")
    if eval_count:
        if eval_ns:
            parts.append(f"eval {eval_count} tok @ {eval_count / (eval_ns / 1e9):.1f} tok/s")
        else:
            parts.append(f"eval {eval_count} tok")
    total_ns = stats.get("total_duration")
    if total_ns:
        parts.append(f"total {total_ns / 1e9:.1f}s")
    if parts:
        _line("STATS", " · ".join(parts))


def finished(text: str, steps: int, elapsed_seconds: float) -> None:
    _line(
        "DONE",
        f"steps={steps} time={elapsed_seconds:.1f}s chars={len(text)}",
    )


def stopped(partial: str, elapsed_seconds: float) -> None:
    _line("STOPPED", f"time={elapsed_seconds:.1f}s partial_chars={len(partial)}")


def error(message: str) -> None:
    _line("ERROR", _one_line(message, 1200))


def info(message: str) -> None:
    _line("INFO", message)
