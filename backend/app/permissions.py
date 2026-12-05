"""Safety tiers, path scopes and the approval queue."""
import asyncio
import os
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .config import DATA_DIR, ROOT, WORKSPACE_DIR

TIERS: dict[str, str] = {
    "fs_list": "T0",
    "fs_read": "T0",
    "fs_search": "T0",
    "search_files": "T0",
    "grep": "T0",
    "model_info": "T0",
    "system_info": "T0",
    "screen_capture": "T0",
    "image_read": "T0",
    "fs_write": "T1",
    # fs_edit changes an existing file, so it is a write (T1) — but it is a
    # strictly narrower action than fs_write, which replaces the whole file.
    "fs_edit": "T1",
    "fs_delete": "T2",
    "shell_run": "T2",
}

_SYSTEM_ROOTS: list[Path] = []
for _env in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
    _value = os.environ.get(_env)
    if _value:
        try:
            _SYSTEM_ROOTS.append(Path(_value).resolve())
        except OSError:
            pass


def resolve_path(value: Optional[str], default: Optional[Path] = None) -> Path:
    raw = str(value).strip() if value is not None and str(value).strip() else ""
    if not raw:
        return (default or WORKSPACE_DIR).resolve()
    expanded = os.path.expandvars(os.path.expanduser(raw))
    # Models often use a virtual "/workspace" root; map it to the real folder.
    normalized = expanded.replace("\\", "/")
    if normalized.lower() == "/workspace":
        return WORKSPACE_DIR.resolve()
    if normalized.lower().startswith("/workspace/"):
        return (WORKSPACE_DIR / normalized[len("/workspace/") :]).resolve()
    # Models often drop the leading slash and write "workspace/file" for the root.
    if normalized.lower() == "workspace":
        return WORKSPACE_DIR.resolve()
    if normalized.lower().startswith("workspace/"):
        return (WORKSPACE_DIR / normalized[len("workspace/") :]).resolve()
    path = Path(expanded)
    if not path.is_absolute():
        path = WORKSPACE_DIR / path
    return path.resolve()


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def is_allowed_path(value: Optional[str], settings: dict[str, Any]) -> bool:
    target = resolve_path(value)
    for folder in settings.get("allowed_folders", []):
        try:
            if _inside(target, Path(str(folder)).expanduser().resolve()):
                return True
        except OSError:
            continue
    return False


def protection_reason(value: Optional[str]) -> Optional[str]:
    """Return a reason if this path must never be written/deleted by tools."""
    target = resolve_path(value)
    if _inside(target, WORKSPACE_DIR):
        return None
    for base in _SYSTEM_ROOTS:
        if _inside(target, base):
            return f"protected system folder ({base})"
    if _inside(target, ROOT) or _inside(target, DATA_DIR):
        return "protected ACE application folder"
    return None


def decide(tool: str, args: dict[str, Any], settings: dict[str, Any]) -> tuple[str, str]:
    """Return (allow | ask | deny, human-readable reason)."""
    known = TIERS.get(tool)
    if known is None:
        # An unknown tool name is a model mistake, not a user decision. Asking
        # for approval here produced a 300-second wait for a tool that does not
        # exist; deny instead so the model gets an immediate, actionable error
        # and can retry with a real tool.
        return "deny", f"unknown tool '{tool}'"
    tier = known
    if tier == "T0":
        return "allow", "read-only action"

    mode = settings.get("safety_mode", "balanced")
    target = args.get("path") or args.get("cwd") or ""

    if tool in ("fs_write", "fs_delete"):
        blocked = protection_reason(target)
        if blocked:
            return "deny", blocked

    if mode == "unrestricted":
        return "allow", "unrestricted mode"

    if tool == "fs_write":
        if not is_allowed_path(target, settings):
            return "ask", "writing outside the allowed folders"
        if mode == "safe":
            return "ask", "safe mode asks before writing files"
        return "allow", "write inside an allowed folder"

    if tool == "fs_delete":
        if mode in ("safe", "balanced"):
            return "ask", f"{mode} mode requires approval for deletes"
        if not is_allowed_path(target, settings):
            return "ask", "deleting outside the allowed folders"
        return "allow", "trusted mode"

    if tool == "shell_run":
        if mode in ("safe", "balanced"):
            return "ask", f"{mode} mode requires approval for shell commands"
        return "allow", f"{mode} mode"

    # A tool that is declared in TIERS but has no rule above is a programming
    # gap, not a user choice. Never surface that as an approval prompt.
    return "deny", f"no policy for tool '{tool}'"


def _display_args(args: dict[str, Any], max_string: int = 2500) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > max_string:
            out[key] = value[:max_string] + "... [truncated]"
        else:
            out[key] = value
    return out


class ApprovalManager:
    """Pending user approvals, resolved over HTTP from the UI."""

    def __init__(self, timeout_seconds: float = 300.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._pending: dict[str, dict[str, Any]] = {}

    async def request(
        self,
        broadcast: Callable[[dict[str, Any]], Awaitable[None]],
        session_id: str,
        tool: str,
        args: dict[str, Any],
        reason: str,
        tier: str,
    ) -> tuple[bool, str]:
        approval_id = uuid.uuid4().hex
        event = asyncio.Event()
        payload = {
            "id": approval_id,
            "session_id": session_id,
            "tool": tool,
            "tier": tier,
            "reason": reason,
            "args": _display_args(args),
        }
        self._pending[approval_id] = {
            "event": event,
            "decision": None,
            "payload": payload,
        }
        await broadcast({"type": "approval", "approval": payload})
        try:
            await asyncio.wait_for(event.wait(), timeout=self.timeout_seconds)
        except asyncio.TimeoutError:
            pass
        item = self._pending.pop(approval_id, None)
        decision = (item or {}).get("decision") or "timeout"
        return decision == "approve", decision

    def resolve(self, approval_id: str, decision: str) -> bool:
        item = self._pending.get(approval_id)
        if not item:
            return False
        item["decision"] = "approve" if decision == "approve" else "deny"
        item["event"].set()
        return True

    def pending_count(self) -> int:
        return len(self._pending)
