"""Audit-log helpers with light redaction/truncation."""
import json
from typing import Any, Optional

from . import db


def sanitize_args(args: Any, max_string: int = 1200) -> Any:
    if not isinstance(args, dict):
        text = str(args)
        return text[:max_string] + ("... [truncated]" if len(text) > max_string else "")
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > max_string:
            out[key] = value[:max_string] + "... [truncated]"
        else:
            out[key] = value
    return out


def log(
    session_id: Optional[str],
    tool: str,
    args: Any,
    decision: str,
    result: Any = None,
    error: Optional[str] = None,
    duration_ms: int = 0,
) -> int:
    return db.add_audit(
        session_id=session_id,
        tool=tool,
        args=sanitize_args(args),
        decision=decision,
        result=result,
        error=error,
        duration_ms=duration_ms,
    )


def recent(limit: int = 200) -> list[dict[str, Any]]:
    return db.list_audit(limit)
