"""Tool implementations exposed to the model, with schemas and tiers."""
import asyncio
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from send2trash import send2trash

from .config import APP_VERSION, SCREENSHOT_DIR, WORKSPACE_DIR
from . import image_reading
from .permissions import resolve_path

MAX_READ_BYTES = 1_000_000
MAX_OUTPUT = 30_000
MAX_SEARCH_FILES = 5000
# Content search only reads files below this size; larger ones are skipped
# instead of being read into memory during a "where is this file?" query.
MAX_SEARCH_BYTES = 512 * 1024
# Reading is paged. A model that is handed a whole 4000-line file pays for it on
# this step *and* on every later step of the same turn, so the default window is
# small and the paging footer tells the model exactly how to continue.
READ_DEFAULT_LINES = 400
READ_MAX_LINES = 2000
# A single minified line can be megabytes. Cap the characters taken from one
# line so one pathological file cannot blow the whole context.
READ_MAX_LINE_CHARS = 2000
# Tool output is capped before it goes into the conversation. 25k chars is
# roughly 6k tokens; anything larger is re-sent on every subsequent step.
TOOL_RESULT_MAX_CHARS = 12_000
# Only match a bounded number of hits inside one file, so a search for "e" in a
# 10k-line log returns a readable answer instead of the log.
GREP_MAX_PER_FILE = 20
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", "data", "dist", ".ollama"}
# Extensions that never contain searchable text. Skipping them avoids reading
# and decoding binaries (images, archives, executables) on every search.
BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".heif", ".ico", ".tif", ".tiff",
    ".mp3", ".mp4", ".wav", ".avi", ".mkv", ".mov", ".webm", ".flac",
    ".zip", ".7z", ".rar", ".gz", ".tar", ".bz2", ".xz",
    ".exe", ".dll", ".pyd", ".so", ".bin", ".dat", ".msi", ".cab",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".onnx", ".pt", ".pth", ".safetensors", ".gguf",
    ".pyc", ".class", ".jar", ".woff", ".woff2", ".ttf", ".otf", ".db", ".sqlite",
}
# Size units for format_bytes, in base-1024 steps.
_UNITS: tuple[str, ...] = ("B", "KB", "MB", "GB", "TB", "PB")


# ------------------------------------------------------------------ schemas
TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fs_list",
            "description": "List files and folders at a path. Returns name, type, size, human_size and modified time. Defaults to the ACE workspace. Use this whenever the user asks what is in a folder. This is the only directory-listing tool; there is no separate 'ls' or 'dir'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Absolute path, or a path relative to the ACE workspace.",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_read",
            "description": (
                "Read a text file. Returns numbered lines so you can refer to and "
                "edit exact places. Large files are paged: when the output ends with "
                "a '[lines X-Y of N' note, call again with offset=Y+1 to continue. "
                "Fails if the path is a folder — use fs_list to list a folder. "
                "This is the only file-reading tool; there is no 'read' or 'cat'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "offset": {
                        "type": "integer",
                        "description": "1-based line to start at. Default 1.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": (
                            f"Max lines to return (default {READ_DEFAULT_LINES}, "
                            f"max {READ_MAX_LINES})."
                        ),
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": (
                "Find files by name or glob pattern, e.g. '*.py' or '**/test*'. "
                "Returns full paths sorted by most recently modified. Never reads "
                "file contents, so it is always cheap. Use this to locate a file; "
                "use grep to search inside files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Glob pattern ('*.log') or part of a filename ('invoice').",
                    },
                    "root": {
                        "type": "string",
                        "description": "Folder to search. Defaults to the ACE workspace.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum files (default 100, max 200).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": (
                "Search inside file contents and return matching lines as "
                "path:line: text. Uses ripgrep, so it is fast and skips ignored "
                "folders automatically. This is the way to find where something is "
                "defined or used. Use search_files instead to locate a file by name."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Text to find. Pass regex=true to use a regular expression.",
                    },
                    "root": {
                        "type": "string",
                        "description": "Folder to search. Defaults to the ACE workspace.",
                    },
                    "glob": {
                        "type": "string",
                        "description": "Only search files matching this filter, e.g. '*.py'.",
                    },
                    "regex": {
                        "type": "boolean",
                        "description": "Treat query as a regular expression. Default false (literal text).",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "Match case exactly. Default false.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum matching lines (default 50, max 200).",
                    },
                    "output_mode": {
                        "type": "string",
                        "enum": ["content", "files", "count"],
                        "description": "'content' for matching lines (default), 'files' for just the file names, 'count' for matches per file.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_write",
            "description": "Create a new text file. To replace an existing file completely you must read it first with fs_read, then pass overwrite=true. To change part of an existing file, use fs_edit instead — it cannot lose the rest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Destination file path."},
                    "content": {"type": "string", "description": "Full text to write."},
                    "overwrite": {
                        "type": "boolean",
                        "description": "Replace the file if it already exists. Default false.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_edit",
            "description": (
                "Change part of an existing file by replacing one exact block of "
                "text. The file must have been read with fs_read first in this "
                "conversation. old_string must match the file exactly once, "
                "including whitespace and indentation, and must not include the "
                "line numbers added by fs_read. Nothing else in the file is "
                "touched. This is the safe way to modify a file; fs_write replaces "
                "the whole file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File to modify."},
                    "old_string": {
                        "type": "string",
                        "description": "Exact existing text to replace. Must occur exactly once unless replace_all is true.",
                    },
                    "new_string": {
                        "type": "string",
                        "description": "Text to put in its place. Use an empty string to delete the block.",
                    },
                    "replace_all": {
                        "type": "boolean",
                        "description": "Replace every occurrence instead of requiring a unique match. Default false.",
                    },
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_delete",
            "description": "Delete a file or folder by moving it to the Recycle Bin. Reversible.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File or folder to trash."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell_run",
            "description": "Run a PowerShell command and return its exit code and output. Commands run in the ACE workspace unless cwd is given. Quote file paths that contain spaces.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to run."},
                    "cwd": {
                        "type": "string",
                        "description": "Working directory. Defaults to the ACE workspace.",
                    },
                    "timeout_seconds": {
                        "type": "integer",
                        "description": "Timeout in seconds (default 60, max 300).",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_capture",
            "description": "Capture the full virtual screen to a PNG file and return its path.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "image_read",
            "description": "Read an image file and extract local OCR/text evidence without sending image bytes to the chat model. Use this for screenshots, documents, UI images, or when you need to understand an image file on disk.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Image file path to read."},
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum OCR characters to return (default 12000).",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "model_info",
            "description": (
                "The AI model ACE is currently running on and the Ollama models "
                "installed on this PC. Use this for every question about which model "
                "you are, what model ACE uses, or which models are available. Never "
                "use system_info for model questions."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_info",
            "description": (
                "Hardware and OS information: operating system, Python version, CPU "
                "count, memory, disk and ACE version. Not for questions about AI "
                "models or which model ACE runs on; use model_info for those."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


# ------------------------------------------------------------------ tool names
TOOL_NAMES: set[str] = {entry["function"]["name"] for entry in TOOLS_SCHEMA}


def unknown_tool_message(name: str) -> str:
    """Build the error message for an unknown tool, listing every valid name."""
    return (
        f"Unknown tool: {name}. Valid tool names are: "
        f"{', '.join(sorted(TOOL_NAMES))}."
    )


# Models routinely call tools by a generic name they invented ("read", "ls",
# "bash") instead of the advertised one. That used to land in the *unknown tool*
# branch of permissions.decide(), which defaults to tier T2 and therefore raised
# an approval card for a read-only action — nine times, in the user's log, each
# waiting up to 300 s. Resolving the common aliases to the real tool removes
# both the wrong-name error and the bogus approval prompt.
TOOL_ALIASES: dict[str, str] = {
    "read": "fs_read",
    "read_file": "fs_read",
    "readfile": "fs_read",
    "cat": "fs_read",
    "open": "fs_read",
    "open_file": "fs_read",
    "view": "fs_read",
    "write": "fs_write",
    "write_file": "fs_write",
    "writefile": "fs_write",
    "create_file": "fs_write",
    "createfile": "fs_write",
    "save_file": "fs_write",
    "append_file": "fs_write",
    # Editing is its own tool now. Pointing "edit" at fs_write is what let a
    # model empty a file: it was told to set overwrite=true and did.
    "edit": "fs_edit",
    "edit_file": "fs_edit",
    "editfile": "fs_edit",
    "replace": "fs_edit",
    "replace_in_file": "fs_edit",
    "patch": "fs_edit",
    "apply_patch": "fs_edit",
    "str_replace": "fs_edit",
    "ls": "fs_list",
    "list": "fs_list",
    "list_files": "fs_list",
    "listfiles": "fs_list",
    "list_dir": "fs_list",
    "listdir": "fs_list",
    "dir": "fs_list",
    "search": "search_files",
    "find": "search_files",
    "find_file": "search_files",
    "find_files": "search_files",
    "locate": "search_files",
    "glob": "search_files",
    "search_files": "search_files",
    "file_search": "search_files",
    "list_glob": "search_files",
    "fs_search": "search_files",
    "grep": "grep",
    "search_content": "grep",
    "search_text": "grep",
    "ripgrep": "grep",
    "rg": "grep",
    "find_in_files": "grep",
    "content_search": "grep",
    "search_in_files": "grep",
    "delete": "fs_delete",
    "remove": "fs_delete",
    "remove_file": "fs_delete",
    "rm": "fs_delete",
    "del": "fs_delete",
    "shell": "shell_run",
    "bash": "shell_run",
    "sh": "shell_run",
    "run": "shell_run",
    "exec": "shell_run",
    "execute": "shell_run",
    "run_command": "shell_run",
    "powershell": "shell_run",
    "pwsh": "shell_run",
    "cmd": "shell_run",
    "screenshot": "screen_capture",
    "screen_shot": "screen_capture",
    "capture_screen": "screen_capture",
    "capture": "screen_capture",
    "read_image": "image_read",
    "view_image": "image_read",
    "ocr": "image_read",
    "image_ocr": "image_read",
    "describe_image": "image_read",
    "model": "model_info",
    "current_model": "model_info",
    "get_model_info": "model_info",
    "sys_info": "system_info",
    "systeminfo": "system_info",
    "os_info": "system_info",
    "get_system_info": "system_info",
}


def resolve_tool_name(name: str) -> Optional[str]:
    """Map a model's tool name onto a real tool, or None if there is none.

    Only exact, case-insensitive matches are accepted. Fuzzy guessing would be
    dangerous on a deleting tool, so an unrecognised name stays unknown.
    """
    clean = str(name or "").strip()
    if not clean:
        return None
    if clean in TOOL_NAMES:
        return clean
    lowered = clean.lower()
    if lowered in TOOL_NAMES:
        return lowered
    alias = TOOL_ALIASES.get(lowered)
    if alias in TOOL_NAMES:
        return alias
    # Tolerate the common "namespace.tool" and "tool:v2" decoration.
    for separator in (".", ":", "/"):
        if separator in lowered:
            segments = [part for part in lowered.split(separator) if part]
            for segment in reversed(segments):
                if segment in TOOL_NAMES:
                    return segment
                if TOOL_ALIASES.get(segment) in TOOL_NAMES:
                    return TOOL_ALIASES[segment]
    return None


# ------------------------------------------------------------------ helpers
def _safe_size(path: Path) -> Optional[int]:
    try:
        return path.stat().st_size
    except OSError:
        return None


class ReadLedger:
    """Which files this turn's model has actually read, and at what version.

    This is the guard that makes editing safe. Claude Code refuses to modify a
    file that has not been read in the current conversation, and refuses again if
    the file changed on disk since it was read. Without it, a model can replace a
    file it has never seen with a guess, and the user finds out afterwards.

    A single shared module global would be wrong: sessions run concurrently, so a
    read in one chat would authorise a destructive write in another. The ledger is
    therefore owned by one agent turn and passed down explicitly.
    """

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def record(self, path: str) -> None:
        try:
            stamp = Path(path).stat().st_mtime_ns
        except OSError:
            return
        self._seen[str(Path(path).resolve())] = stamp

    def forget(self, path: str) -> None:
        self._seen.pop(str(Path(path).resolve()), None)

    def check(self, path: str) -> Optional[str]:
        """Return an error message if this file must not be modified yet."""
        key = str(Path(path).resolve())
        if key not in self._seen:
            return (
                "This file has not been read in this conversation, so it cannot be "
                "modified yet. Read it with fs_read first — fs_read returns numbered "
                "lines that tell you exactly what to change."
            )
        try:
            current = Path(path).stat().st_mtime_ns
        except OSError:
            return None
        if current != self._seen[key]:
            return (
                "This file changed on disk after it was read, so the version in the "
                "conversation is out of date. Read it again with fs_read before "
                "modifying it."
            )
        return None


def _mutate_guard(
    ledger: Optional["ReadLedger"], target: Path
) -> Optional[dict[str, Any]]:
    """Common pre-write check: the model must have read the file it changes."""
    if ledger is None:
        return None
    problem = ledger.check(str(target))
    if problem:
        return {
            "ok": False,
            "error": problem,
            "path": str(target),
            "needs_read": True,
        }
    return None


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def format_bytes(size: Optional[int]) -> Optional[str]:
    """Render a byte count as a short human-readable string.

    >>> format_bytes(512)
    '512 B'
    >>> format_bytes(1536)
    '1.5 KB'
    >>> format_bytes(1048576)
    '1.0 MB'
    """
    if size is None:
        return None
    value = float(max(int(size), 0))
    index = 0
    while index < len(_UNITS) - 1 and value >= 1024:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} B"
    # 1048575 bytes is 1023.999 KB, which would print as "1024.0 KB"; promote
    # it to the next unit so a rounded size never reads as 1024.0 of a unit.
    if round(value, 1) >= 1024 and index < len(_UNITS) - 1:
        value /= 1024
        index += 1
    return f"{value:.1f} {_UNITS[index]}"


def _entry(path: Path) -> dict[str, Any]:
    stat = path.stat()
    size = stat.st_size if path.is_file() else None
    return {
        "name": path.name,
        "path": str(path),
        "type": "folder" if path.is_dir() else "file",
        "size": size,
        "human_size": format_bytes(size),
        "modified": _iso(stat.st_mtime),
    }


def _read_text(
    path: Path, max_bytes: int = MAX_READ_BYTES, offset: int = 1, limit: int = 0
) -> dict[str, Any]:
    """Read a text file as numbered lines, paged.

    Line numbers are coordinates for the model: they let it name an exact place
    and let fs_edit target one. When the window ends before the file does, the
    last line says so and says how to continue; a cut that is not announced is
    read as a complete file, which is how a model ends up summarising half a
    document and believing it saw all of it.
    """
    size = path.stat().st_size
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_bytes)
    except OSError as exc:
        return {"ok": False, "error": f"Cannot read file: {exc}", "path": str(path)}
    if b"\x00" in raw[:4096]:
        return {
            "ok": False,
            "error": (
                f"Binary file ({format_bytes(size)}). Use image_read for images; "
                "this tool only reads text."
            ),
            "path": str(path),
        }

    text = raw.decode("utf-8", errors="replace")
    byte_truncated = size > len(raw)
    # Normalise newlines for display and for matching. A file with CRLF endings
    # would otherwise put a stray \r at the end of every line, and a model
    # copying text back into fs_edit would then fail to match the file.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    total_lines = len(lines)

    start = max(1, int(offset or 1))
    count = int(limit or READ_DEFAULT_LINES)
    count = max(1, min(count, READ_MAX_LINES))

    if start > total_lines:
        return {
            "ok": False,
            "error": (
                f"offset {start} is past the end: {path.name} has "
                f"{total_lines} lines. Use offset=1 to read from the start."
            ),
            "path": str(path),
            "total_lines": total_lines,
        }

    window = lines[start - 1 : start - 1 + count]
    numbered: list[str] = []
    for index, line in enumerate(window):
        if len(line) > READ_MAX_LINE_CHARS:
            line = line[:READ_MAX_LINE_CHARS] + f"… (+{len(line) - READ_MAX_LINE_CHARS} chars)"
        numbered.append(f"{start + index}\t{line}")

    end = start + len(window) - 1
    more = end < total_lines
    body = "\n".join(numbered)
    if more:
        body += f"\n[lines {start}-{end} of {total_lines}: use offset={end + 1} to continue]"
    if byte_truncated:
        body += (
            f"\n[stopped at the {format_bytes(len(raw))} read limit; "
            "this file is larger than one read can return]"
        )

    return {
        "ok": True,
        "path": str(path),
        "content": body,
        "lines": f"{start}-{end}",
        "total_lines": total_lines,
        "has_more": more,
        "file_size": size,
        "truncated": more or byte_truncated,
    }


# ------------------------------------------------------------------ tools
def _fs_list(path: Optional[str] = None) -> dict[str, Any]:
    target = resolve_path(path)
    if not target.exists():
        return {"ok": False, "error": f"Path does not exist: {target}"}
    if target.is_file():
        return {"ok": True, "path": str(target), "entries": [_entry(target)]}
    entries: list[dict[str, Any]] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        return {"ok": False, "error": f"Cannot list folder: {exc}"}
    children.sort(key=lambda item: (not item.is_dir(), item.name.lower()))
    for child in children[:400]:
        try:
            entries.append(_entry(child))
        except OSError:
            continue
    return {
        "ok": True,
        "path": str(target),
        "entries": entries,
        "total": len(children),
        "truncated": len(children) > 400,
    }


def _fs_read(
    path: str,
    max_bytes: int = MAX_READ_BYTES,
    offset: int = 1,
    limit: int = 0,
    ledger: Optional[ReadLedger] = None,
) -> dict[str, Any]:
    target = resolve_path(path)
    if not target.exists():
        return {"ok": False, "error": f"File does not exist: {target}"}
    if target.is_dir():
        # A model that points fs_read at a folder is asking "what is in here?".
        # Answering that is deterministic and harmless, so list it instead of
        # failing and costing a whole round trip (~20-90s) to learn the same
        # thing. The note keeps the correction visible in the transcript.
        listing = _fs_list(str(target))
        if listing.get("ok"):
            listing["note"] = (
                "That path is a folder, so its contents are listed. Use fs_read "
                "on a file path, or fs_list to list folders directly."
            )
        return listing
    try:
        cap = max(1024, min(int(max_bytes or MAX_READ_BYTES), MAX_READ_BYTES))
        result = _read_text(target, cap, offset=offset, limit=limit)
    except OSError as exc:
        return {"ok": False, "error": f"Cannot read file: {exc}"}
    # Reading is what authorises a later edit of this exact version of the file.
    if result.get("ok") and ledger is not None:
        ledger.record(str(target))
    return result


def _walk_files(base: Path, cap: int) -> tuple[list[Path], bool]:
    """Collect searchable files under base, skipping noise directories."""
    files: list[Path] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [
            name for name in dirnames if name.lower() not in SKIP_DIRS
        ]
        for filename in filenames:
            if len(files) >= cap:
                truncated = True
                break
            files.append(Path(dirpath) / filename)
        if truncated:
            break
    return files, truncated


def _glob_match(name: str, pattern: str) -> bool:
    """Match a filename against a glob, tolerating '**/' on Windows paths."""
    from fnmatch import fnmatch

    pat = pattern.strip().replace("\\", "/").lower()
    target = name.replace("\\", "/").lower()
    if not pat:
        return False
    if any(ch in pat for ch in "*?["):
        # "**/*.py" should match "a.py" at the root as well as "sub/a.py".
        if pat.startswith("**/"):
            pat = pat[3:]
        if "/" in pat:
            return fnmatch(target, pat) or fnmatch("/" + target, "/" + pat)
        return fnmatch(target.rsplit("/", 1)[-1], pat)
    # A plain word is a substring match, which is what people expect from
    # "find the file called notes".
    return pat in target


def _search_files(
    query: str,
    root: Optional[str] = None,
    max_results: int = 100,
) -> dict[str, Any]:
    """Locate files by name or glob. Never reads a file body.

    This is deliberately a separate tool from grep. Locating a file and finding
    text inside files are different questions, and the single merged tool that
    tried to answer both answered each one badly: it compared `**/*.py` with a
    substring check and returned nothing, and any filename hit silently
    cancelled the content search.

    Results are newest-first, because "find the export I just made" is the
    overwhelmingly common case and the most recent file is the answer.
    """
    needle = (query or "").strip()
    if not needle:
        return {"ok": False, "error": "Search query is empty."}

    base = resolve_path(root or str(WORKSPACE_DIR))
    if not base.exists():
        return {"ok": False, "error": f"Search root does not exist: {base}"}

    limit = max(1, min(int(max_results or 100), 200))
    files, walk_truncated = _walk_files(base, MAX_SEARCH_FILES)

    found: list[tuple[float, Path]] = []
    for file_path in files:
        if _glob_match(file_path.name, needle):
            try:
                stamp = file_path.stat().st_mtime
            except OSError:
                stamp = 0.0
            found.append((stamp, file_path))

    found.sort(key=lambda pair: pair[0], reverse=True)
    picked = found[:limit]

    result: dict[str, Any] = {
        "ok": True,
        "query": needle,
        "root": str(base),
        "matches": [
            {
                "path": str(file_path),
                "modified": _iso(stamp),
                "size": format_bytes(_safe_size(file_path)),
            }
            for stamp, file_path in picked
        ],
        "total_matches": len(found),
        "files_considered": len(files),
        "truncated": walk_truncated or len(found) > limit,
    }
    # A plain word that matches no filename is almost always a content question.
    # Saying so costs nothing here and saves a full model round trip, which on
    # this user's relay is 20-90 seconds.
    if not found and not any(ch in needle for ch in "*?[\\/"):
        result["hint"] = (
            "No file name matches. To search text inside files, use the grep tool."
        )
    return result





def _rg_path() -> Optional[str]:
    """Locate the ripgrep binary.

    It ships as a Windows wheel, so in development it sits next to python.exe in
    the virtualenv, and the packaging step copies it beside the frozen backend
    executable. Falling back to PATH keeps a system install working too.
    """
    candidates = [Path(sys.executable).resolve().parent / "rg.exe"]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates += [exe_dir / "rg.exe", exe_dir / "_internal" / "rg.exe"]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return shutil.which("rg")


def _grep_ripgrep(
    args: list[str], base: Path, limit: int, mode: str
) -> Optional[dict[str, Any]]:
    """Run ripgrep and normalise its output. Returns None if rg is unavailable."""
    rg = _rg_path()
    if not rg:
        return None
    command = [
        rg,
        "--line-number",
        "--no-heading",
        "--color=never",
        "--no-messages",
        "--max-columns",
        "300",
        "--max-columns-preview",
    ]
    if mode == "files":
        command.append("--files-with-matches")
    elif mode == "count":
        command.append("--count")
    command += args

    try:
        completed = subprocess.run(
            command,
            cwd=str(base),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"ripgrep failed: {exc}"}

    # Exit code 1 means "no matches", which is a valid answer, not an error.
    if completed.returncode not in (0, 1):
        return {
            "ok": False,
            "error": f"ripgrep exited {completed.returncode}: "
            f"{(completed.stderr or '').strip()[:300]}",
        }

    matches: list[dict[str, Any]] = []
    counts: list[dict[str, Any]] = []
    for line in (completed.stdout or "").splitlines():
        if not line.strip():
            continue
        if mode == "files":
            if len(matches) >= limit:
                break
            matches.append({"path": str((base / line).resolve())})
            continue
        if mode == "count":
            # "--count" prints "<path>:<n>", and the path may contain colons on
            # Windows ("C:\..."), so split from the right.
            path_text, _, total = line.rpartition(":")
            if not total.strip().isdigit():
                continue
            counts.append(
                {"path": str((base / path_text).resolve()), "hits": int(total)}
            )
            continue
        if len(matches) >= limit:
            break
        path_text, sep, rest = line.partition(":")
        if not sep:
            continue
        number, sep2, text = rest.partition(":")
        if not sep2 or not number.strip().isdigit():
            continue
        matches.append(
            {
                "path": str((base / path_text).resolve()),
                "line": int(number),
                "text": text.strip()[:300],
            }
        )

    if mode == "count":
        counts.sort(key=lambda entry: entry["hits"], reverse=True)
        return {
            "ok": True,
            "mode": "count",
            "counts": counts[:limit],
            "files_with_matches": len(counts),
            "engine": "ripgrep",
        }
    if mode == "files":
        return {
            "ok": True,
            "mode": "files",
            "files": matches,
            "files_with_matches": len(matches),
            "engine": "ripgrep",
        }
    return {
        "ok": True,
        "mode": "content",
        "matches": matches,
        "truncated": len(matches) >= limit,
        "engine": "ripgrep",
    }


def _grep_python(
    needle: str,
    base: Path,
    limit: int,
    mode: str,
    regex: bool,
    case_sensitive: bool,
    glob: str,
) -> dict[str, Any]:
    """Fallback grep used only if ripgrep is missing.

    Slower and does not honour .gitignore, but it keeps the tool working if the
    binary is ever lost from a build.
    """
    files, walk_truncated = _walk_files(base, MAX_SEARCH_FILES)
    if glob:
        files = [path for path in files if _glob_match(path.name, glob)]

    pattern = None
    if regex:
        try:
            pattern = re.compile(needle, 0 if case_sensitive else re.IGNORECASE)
        except re.error as exc:
            return {"ok": False, "error": f"Invalid regular expression: {exc}"}
    lowered = needle.lower()

    matches: list[dict[str, Any]] = []
    counts: list[dict[str, Any]] = []
    for file_path in files:
        if file_path.suffix.lower() in BINARY_EXT:
            continue
        try:
            if file_path.stat().st_size > MAX_SEARCH_BYTES:
                continue
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        hits = 0
        per_file = 0
        for line_number, line in enumerate(content.splitlines(), start=1):
            hit = (
                bool(pattern.search(line))
                if pattern
                else (needle in line if case_sensitive else lowered in line.lower())
            )
            if not hit:
                continue
            hits += 1
            if mode == "content" and per_file < GREP_MAX_PER_FILE and len(matches) < limit:
                per_file += 1
                matches.append(
                    {
                        "path": str(file_path),
                        "line": line_number,
                        "text": line.strip()[:300],
                    }
                )
        if hits:
            counts.append({"path": str(file_path), "hits": hits})

    if mode == "count":
        counts.sort(key=lambda entry: entry["hits"], reverse=True)
        return {
            "ok": True,
            "mode": "count",
            "counts": counts[:limit],
            "files_with_matches": len(counts),
            "engine": "python",
            "truncated": walk_truncated,
        }
    if mode == "files":
        picked = [{"path": entry["path"]} for entry in counts[:limit]]
        return {
            "ok": True,
            "mode": "files",
            "files": picked,
            "files_with_matches": len(counts),
            "engine": "python",
            "truncated": walk_truncated,
        }
    return {
        "ok": True,
        "mode": "content",
        "matches": matches,
        "files_with_matches": len(counts),
        "engine": "python",
        "truncated": walk_truncated or len(matches) >= limit,
    }


def _grep(
    query: str,
    root: Optional[str] = None,
    glob: str = "",
    regex: bool = False,
    case_sensitive: bool = False,
    max_results: int = 50,
    output_mode: str = "content",
) -> dict[str, Any]:
    """Search text inside files, returning matching lines with their numbers.

    Backed by ripgrep, which is what makes this cheap: measured 30 ms against
    461 ms for the previous pure-Python walk on this repo, and it honours
    .gitignore so it does not wade through node_modules or a virtualenv.
    """
    needle = (query or "").strip()
    if not needle:
        return {"ok": False, "error": "Search query is empty."}

    mode = (output_mode or "content").strip().lower()
    if mode in ("files_with_matches", "paths"):
        mode = "files"
    if mode not in ("content", "files", "count"):
        return {
            "ok": False,
            "error": f"Unknown output_mode '{output_mode}'. Use 'content', 'files' or 'count'.",
        }

    base = resolve_path(root or str(WORKSPACE_DIR))
    if not base.exists():
        return {"ok": False, "error": f"Search root does not exist: {base}"}
    limit = max(1, min(int(max_results or 50), 200))

    args: list[str] = []
    if regex:
        args += ["--regexp", needle]
    else:
        args += ["--fixed-strings", "--regexp", needle]
    if not case_sensitive:
        args.append("--ignore-case")
    if glob:
        args += ["--glob", glob]
    if mode == "content":
        # One pathological file should not fill the whole answer.
        args += ["--max-count", str(GREP_MAX_PER_FILE)]

    via_rg = _grep_ripgrep(args, base, limit, mode)
    if via_rg is not None:
        if not via_rg.get("ok"):
            # A broken rg (missing shared library, unsupported flag) should not
            # take the whole search tool with it.
            fallback = _grep_python(
                needle, base, limit, mode, regex, case_sensitive, glob
            )
            fallback["note"] = via_rg.get("error", "")
            return fallback
    else:
        via_rg = _grep_python(needle, base, limit, mode, regex, case_sensitive, glob)

    result = dict(via_rg)
    result["query"] = needle
    result["root"] = str(base)
    if regex:
        result["regex"] = True
    if glob:
        result["glob"] = glob
    if mode == "content" and not result.get("matches"):
        result["note"] = (
            "No line contains that text. If you are looking for a file by name, "
            "use search_files."
        )
    return result


def _fs_write(
    path: str,
    content: str,
    overwrite: bool = False,
    ledger: Optional[ReadLedger] = None,
) -> dict[str, Any]:
    """Create a file, or replace one that has been read.

    Replacing an existing file is a destructive whole-file operation, so it is
    gated on the file having been read in this conversation. The old refusal here
    said "File already exists. Set overwrite=true to replace it" — which is what
    led a model to empty a real file: it followed the advice without ever having
    seen the contents.
    """
    target = resolve_path(path)
    existed = target.exists()
    if existed:
        if target.is_dir():
            return {"ok": False, "error": "Destination is a folder, not a file."}
        if not overwrite:
            return {
                "ok": False,
                "error": (
                    "File already exists. To change part of it, use fs_edit — it "
                    "replaces one block and cannot lose the rest. To replace the "
                    "whole file, read it with fs_read first, then call fs_write "
                    "with overwrite=true."
                ),
                "path": str(target),
            }
        blocked = _mutate_guard(ledger, target)
        if blocked:
            return blocked
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else str(content)
        target.write_bytes(text.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": f"Cannot write file: {exc}"}
    if ledger is not None:
        ledger.record(str(target))
    return {
        "ok": True,
        "path": str(target),
        "bytes": len(text.encode("utf-8")),
        "overwritten": existed,
    }


def _fs_delete(path: str) -> dict[str, Any]:
    target = resolve_path(path)
    if not target.exists():
        return {"ok": False, "error": f"Path does not exist: {target}"}
    try:
        send2trash(str(target))
    except Exception as exc:  # send2trash raises platform-specific errors
        return {"ok": False, "error": f"Cannot move to Recycle Bin: {exc}"}
    return {"ok": True, "path": str(target), "trashed": True}


def _edit_miss_hint(old_string: str, original: str) -> str:
    """Explain a failed match instead of just refusing.

    A bare "does not appear" leaves the model guessing, and each guess is a full
    round trip. Three failures are both common and mechanically diagnosable:
    copied line numbers, a CRLF/LF mismatch, and a small typo.
    """
    # 1. Copied the line numbers that fs_read adds.
    stripped = re.sub(r"(?m)^\s*\d+\t", "", old_string)
    if stripped != old_string and stripped and original.count(stripped):
        return (
            " The match was found once the leading line numbers from fs_read were "
            "removed; those numbers are not part of the file."
        )

    # 2. Line endings differ.
    variants = {
        old_string.replace("\n", "\r\n"),
        old_string.replace("\r\n", "\n"),
    }
    variants.discard(old_string)
    if any(v and original.count(v) for v in variants):
        return (
            " The text matches except for line endings: this file uses "
            + ("CRLF" if "\r\n" in original else "LF")
            + ". Resend old_string with the same line endings as the file."
        )

    # 3. Whitespace differs (very common when a model re-indents by eye).
    loose = re.sub(r"[ \t]+", " ", old_string).strip()
    if loose:
        for line in original.splitlines():
            if re.sub(r"[ \t]+", " ", line).strip() == loose:
                return (
                    " The text matches a line except for whitespace. Copy the line "
                    "exactly as fs_read returned it, including its indentation."
                )

    # 4. A small typo or paraphrase. Show the nearest real line so the model can
    #    correct itself in one step rather than guessing again.
    closest, score = _closest_line(old_string, original)
    if closest and score >= 0.6:
        return (
            f" The closest line in the file is: {closest.strip()[:200]!r}. "
            "Copy it exactly, or read the file again with fs_read."
        )
    return ""


def _closest_line(old_string: str, original: str) -> tuple[str, float]:
    """Find the most similar line in the file, using difflib."""
    from difflib import SequenceMatcher

    needle = old_string.strip()
    if not needle:
        return "", 0.0
    # Compare the first non-empty line of the block: that is what the model
    # usually mistyped, and comparing a whole block against single lines would
    # score everything low.
    anchor = next((line for line in needle.splitlines() if line.strip()), needle)
    best, best_score = "", 0.0
    for line in original.splitlines():
        if not line.strip():
            continue
        score = SequenceMatcher(None, anchor.strip(), line.strip()).ratio()
        if score > best_score:
            best, best_score = line, score
    return best, best_score


def _fs_edit(
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    ledger: Optional[ReadLedger] = None,
) -> dict[str, Any]:
    """Replace one exact block of text inside an existing file.

    This is the only way a model should change part of a file. Before it
    existed, the alias ``edit_file`` pointed at ``fs_write``, so a model asking
    to replace one line was told "File already exists. Set overwrite=true" and,
    following that advice, wrote an empty file over the original.

    The contract is deliberately strict: the match must be exact (including
    indentation), and ambiguous matches are refused rather than guessed at.
    """
    target = resolve_path(path)
    if not target.exists():
        return {
            "ok": False,
            "error": f"File does not exist: {target}. Use fs_write to create it.",
        }
    if target.is_dir():
        return {"ok": False, "error": "That is a folder, not a file."}
    if not old_string:
        return {
            "ok": False,
            "error": (
                "old_string is empty. To create or replace a whole file, use "
                "fs_write. To insert at the start, include an existing anchor line."
            ),
        }

    blocked = _mutate_guard(ledger, target)
    if blocked:
        return blocked

    try:
        # newline="" keeps the file's own line endings instead of translating
        # them, so an edit rewrites only the matched block. Using the default
        # universal-newline read turned a CRLF file into an LF file on write:
        # the edit "succeeded" while silently changing every line in it.
        with target.open("r", encoding="utf-8", newline="") as handle:
            original = handle.read()
    except UnicodeDecodeError:
        return {
            "ok": False,
            "error": "File is not valid UTF-8 text; refusing to edit it.",
        }
    except OSError as exc:
        return {"ok": False, "error": f"Cannot read file: {exc}"}

    # fs_read normalises line endings for display, so text copied back out of a
    # read arrives with LF even when the file uses CRLF. Translate the request to
    # the file's own convention so a correct edit is not rejected over it.
    file_eol = "\r\n" if "\r\n" in original else "\n"
    if file_eol == "\r\n":
        old_string = old_string.replace("\r\n", "\n").replace("\n", "\r\n")
        new_string = new_string.replace("\r\n", "\n").replace("\n", "\r\n")

    occurrences = original.count(old_string)
    if occurrences == 0:
        return {
            "ok": False,
            "error": (
                "old_string does not appear in the file. It must match the file "
                "exactly, including whitespace and indentation."
                + _edit_miss_hint(old_string, original)
            ),
        }
    if occurrences > 1 and not replace_all:
        return {
            "ok": False,
            "error": (
                f"old_string appears {occurrences} times. Include more surrounding "
                "text to make it unique, or set replace_all=true to change every one."
            ),
        }

    updated = (
        original.replace(old_string, new_string)
        if replace_all
        else original.replace(old_string, new_string, 1)
    )
    try:
        target.write_bytes(updated.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": f"Cannot write file: {exc}"}
    # The model produced this content, so it knows the file's new state. Re-record
    # the new version rather than forgetting it: a second edit in the same turn is
    # then allowed without a redundant read, while a change made by anything else
    # still invalidates the record and forces a fresh read.
    if ledger is not None:
        ledger.record(str(target))

    return {
        "ok": True,
        "path": str(target),
        "replacements": occurrences if replace_all else 1,
        "bytes_before": len(original.encode("utf-8")),
        "bytes_after": len(updated.encode("utf-8")),
    }


async def _shell_run(
    command: str,
    cwd: Optional[str] = None,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    command = (command or "").strip()
    if not command:
        return {"ok": False, "error": "Command is empty."}
    workdir = resolve_path(cwd or str(WORKSPACE_DIR))
    if not workdir.exists():
        return {"ok": False, "error": f"Working directory does not exist: {workdir}"}
    timeout = max(1, min(int(timeout_seconds or 60), 300))
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        process = await asyncio.create_subprocess_exec(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
            cwd=str(workdir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=flags,
        )
    except FileNotFoundError:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=str(workdir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    timed_out = False
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        process.kill()
        output, _ = await process.communicate()
    text = (output or b"").decode("utf-8", errors="replace")
    return {
        "ok": process.returncode == 0 and not timed_out,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "output": text[:MAX_OUTPUT],
        "truncated": len(text) > MAX_OUTPUT,
        "cwd": str(workdir),
    }


async def _screen_capture() -> dict[str, Any]:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"screenshot-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
    target = SCREENSHOT_DIR / filename

    # Direct screen read first: spawning PowerShell costs ~4s (interpreter
    # startup plus two Add-Type compilations) for work Pillow does in ~0.06s.
    # Measured 4.2s -> 0.27s for a 3840x1080 capture.
    fast = await asyncio.to_thread(_grab_screen_pillow, target)
    if fast.get("ok"):
        return fast

    safe_path = str(target).replace("'", "''")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
        "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
        "$g=[System.Drawing.Graphics]::FromImage($bmp);"
        "$g.CopyFromScreen($b.Left,$b.Top,0,0,$b.Size);"
        f"$bmp.Save('{safe_path}',[System.Drawing.Imaging.ImageFormat]::Png);"
        "$g.Dispose();$bmp.Dispose();"
        "Write-Output 'captured'"
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        process = await asyncio.create_subprocess_exec(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=flags,
        )
        output, _ = await asyncio.wait_for(process.communicate(), timeout=30)
    except Exception as exc:
        return {"ok": False, "error": f"Screenshot failed: {exc}"}
    if not target.exists():
        text = (output or b"").decode("utf-8", errors="replace")
        return {"ok": False, "error": f"Screenshot was not created. {text[:500]}"}
    return {"ok": True, "path": str(target), "bytes": target.stat().st_size}


def _grab_screen_pillow(target: Path) -> dict[str, Any]:
    """Capture the whole virtual desktop with Pillow. Fastest path."""
    try:
        from PIL import ImageGrab
    except Exception as exc:
        return {"ok": False, "error": f"Pillow unavailable: {exc}"}
    try:
        image = ImageGrab.grab(all_screens=True)
    except Exception as exc:
        return {"ok": False, "error": f"Screen grab failed: {exc}"}
    try:
        image.save(target, "PNG")
    except Exception as exc:
        return {"ok": False, "error": f"Could not save screenshot: {exc}"}
    if not target.exists():
        return {"ok": False, "error": "Screenshot was not created."}
    return {"ok": True, "path": str(target), "bytes": target.stat().st_size}


def _image_read(path: str, max_chars: int = 12000) -> dict[str, Any]:
    target = resolve_path(path)
    if not target.exists():
        return {"ok": False, "error": f"Image does not exist: {target}"}
    if target.is_dir():
        return {"ok": False, "error": "That is a folder. Provide an image file path."}
    try:
        limit = max(1000, min(int(max_chars or 12000), 60000))
        return image_reading.extract_image_path(target, ocr=True, max_chars=limit)
    except Exception as exc:
        return {"ok": False, "error": f"Image read failed: {exc}", "path": str(target)}


def _system_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "ace_version": APP_VERSION,
        "workspace": str(WORKSPACE_DIR),
    }
    try:
        usage = shutil.disk_usage(str(WORKSPACE_DIR))
        info["disk"] = {
            "total_gb": round(usage.total / (1024**3), 1),
            "free_gb": round(usage.free / (1024**3), 1),
        }
    except OSError:
        pass
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            info["memory"] = {
                "total_gb": round(status.ullTotalPhys / (1024**3), 1),
                "free_gb": round(status.ullAvailPhys / (1024**3), 1),
                "used_percent": int(status.dwMemoryLoad),
            }
    except Exception:
        pass
    return {"ok": True, **info}


# ------------------------------------------------------------------ dispatch
async def execute_tool(
    name: str, args: dict[str, Any], ledger: Optional[ReadLedger] = None
) -> dict[str, Any]:
    if not isinstance(args, dict):
        args = {}
    resolved = resolve_tool_name(name)
    if resolved is None:
        return {
            "ok": False,
            "error": unknown_tool_message(name),
            "unknown_tool": True,
        }
    name = resolved
    try:
        if name == "fs_list":
            return await asyncio.to_thread(_fs_list, args.get("path"))
        if name == "fs_read":
            return await asyncio.to_thread(
                _fs_read,
                args.get("path", ""),
                args.get("max_bytes", MAX_READ_BYTES),
                args.get("offset", 1),
                args.get("limit", 0),
                ledger,
            )
        if name == "search_files":
            return await asyncio.to_thread(
                _search_files,
                args.get("query", ""),
                args.get("root"),
                args.get("max_results", 100),
            )
        if name == "grep":
            return await asyncio.to_thread(
                _grep,
                args.get("query", ""),
                args.get("root"),
                args.get("glob", ""),
                bool(args.get("regex", False)),
                bool(args.get("case_sensitive", False)),
                args.get("max_results", 50),
                args.get("output_mode", "content"),
            )
        if name == "fs_edit":
            return await asyncio.to_thread(
                _fs_edit,
                args.get("path", ""),
                args.get("old_string", ""),
                args.get("new_string", ""),
                bool(args.get("replace_all", False)),
                ledger,
            )
        if name == "fs_write":
            return await asyncio.to_thread(
                _fs_write,
                args.get("path", ""),
                args.get("content", ""),
                bool(args.get("overwrite", False)),
                ledger,
            )
        if name == "fs_delete":
            return await asyncio.to_thread(_fs_delete, args.get("path", ""))
        if name == "shell_run":
            return await _shell_run(
                args.get("command", ""),
                args.get("cwd"),
                args.get("timeout_seconds", 60),
            )
        if name == "screen_capture":
            return await _screen_capture()
        if name == "image_read":
            return await asyncio.to_thread(
                _image_read, args.get("path", ""), args.get("max_chars", 12000)
            )
        if name == "system_info":
            return await asyncio.to_thread(_system_info)
        return {"ok": False, "error": f"Unknown tool: {name}"}
    except Exception as exc:  # never crash the agent loop on tool errors
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
