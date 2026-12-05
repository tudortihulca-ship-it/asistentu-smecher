"""Tool implementations exposed to the model, with schemas and tiers."""
import asyncio
import ctypes
import json
import os
import platform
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
            "description": "List files and folders at a path. Returns name, type, size, human_size and modified time. Defaults to the ACE workspace. This is the only directory-listing tool; there is no separate 'ls' or 'dir'.",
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
            "description": "Read a text file and return its contents. Binary files are rejected. This is the only file-reading tool; there is no 'read' or 'cat'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "max_bytes": {
                        "type": "integer",
                        "description": "Maximum bytes to read (default 200000, max 1000000).",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_search",
            "description": "Find files by name, and optionally by text inside them. Name matching is fast; content matching reads files and is slower. Use search_content=false when you only need to locate a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Text to find (case-insensitive)."},
                    "root": {
                        "type": "string",
                        "description": "Folder to search. Defaults to the ACE workspace.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum matches (default 50, max 200).",
                    },
                    "search_content": {
                        "type": "boolean",
                        "description": "Also search text inside files. Default true. Set false to match file names only (much faster).",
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
            "description": "Create or overwrite a text file. Creates parent folders. Set overwrite=true to replace an existing file.",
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
    "edit_file": "fs_write",
    "append_file": "fs_write",
    "ls": "fs_list",
    "list": "fs_list",
    "list_files": "fs_list",
    "listfiles": "fs_list",
    "list_dir": "fs_list",
    "listdir": "fs_list",
    "dir": "fs_list",
    "search": "fs_search",
    "find": "fs_search",
    "find_file": "fs_search",
    "grep": "fs_search",
    "glob": "fs_search",
    "search_files": "fs_search",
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


def _read_text(path: Path, max_bytes: int) -> dict[str, Any]:
    size = path.stat().st_size
    with path.open("rb") as handle:
        raw = handle.read(max_bytes)
    if b"\x00" in raw[:4096]:
        return {"ok": False, "error": "Binary file detected; refusing to read as text.", "path": str(path)}
    text = raw.decode("utf-8", errors="replace")
    return {
        "ok": True,
        "path": str(path),
        "content": text,
        "bytes_read": len(raw),
        "file_size": size,
        "truncated": size > len(raw),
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


def _fs_read(path: str, max_bytes: int = 200_000) -> dict[str, Any]:
    target = resolve_path(path)
    if not target.exists():
        return {"ok": False, "error": f"File does not exist: {target}"}
    if target.is_dir():
        return {"ok": False, "error": "That is a folder. Use fs_list to see its contents."}
    try:
        limit = max(1024, min(int(max_bytes or 200_000), MAX_READ_BYTES))
        return _read_text(target, limit)
    except OSError as exc:
        return {"ok": False, "error": f"Cannot read file: {exc}"}


def _fs_search(
    query: str,
    root: Optional[str] = None,
    max_results: int = 50,
    search_content: bool = True,
) -> dict[str, Any]:
    """Find files by name, then (optionally) by text content.

    Name matching runs first and costs only a directory walk, so "where is this
    file?" answers in milliseconds instead of reading every file on disk.
    Content matching only starts if name matching fell short.
    """
    needle = (query or "").strip().lower()
    if not needle:
        return {"ok": False, "error": "Search query is empty."}
    base = resolve_path(root or str(WORKSPACE_DIR))
    if not base.exists():
        return {"ok": False, "error": f"Search root does not exist: {base}"}
    limit = max(1, min(int(max_results or 50), 200))

    files: list[Path] = []
    walk_truncated = False
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name.lower() not in SKIP_DIRS]
        for filename in filenames:
            if len(files) >= MAX_SEARCH_FILES:
                walk_truncated = True
                break
            files.append(Path(dirpath) / filename)
        if walk_truncated:
            break

    # Pass 1: filename matches. No file is read in this pass.
    matches: list[dict[str, Any]] = []
    name_hits: set[str] = set()
    for file_path in files:
        if needle in file_path.name.lower():
            name_hits.add(str(file_path))
            matches.append(
                {"path": str(file_path), "match": "filename", "line": None, "snippet": file_path.name}
            )
            if len(matches) >= limit:
                break

    content_scanned = 0
    content_skipped = 0
    # Only read file bodies when the user explicitly wanted content matching.
    # A filename hit is already the answer to "where is this file?".
    if search_content and not name_hits and len(matches) < limit:
        # Pass 2: content matches, skipping binary and oversized files.
        for file_path in files:
            if len(matches) >= limit:
                break
            if str(file_path) in name_hits:
                continue
            if file_path.suffix.lower() in BINARY_EXT:
                content_skipped += 1
                continue
            try:
                if file_path.stat().st_size > MAX_SEARCH_BYTES:
                    content_skipped += 1
                    continue
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content_skipped += 1
                continue
            content_scanned += 1
            index = content.lower().find(needle)
            if index == -1:
                continue
            line_number = content.count("\n", 0, index) + 1
            line_start = content.rfind("\n", 0, index) + 1
            line_end = content.find("\n", index)
            if line_end == -1:
                line_end = min(len(content), index + 300)
            snippet = content[line_start : line_end].strip()
            matches.append(
                {
                    "path": str(file_path),
                    "match": "content",
                    "line": line_number,
                    "snippet": snippet[:300],
                }
            )

    return {
        "ok": True,
        "query": query,
        "root": str(base),
        "matches": matches,
        "files_considered": len(files),
        "content_scanned": content_scanned,
        "content_skipped": content_skipped,
        # Only true when results are cut short by a hard cap.
        "truncated": walk_truncated or len(matches) >= limit,
    }


def _fs_write(path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
    target = resolve_path(path)
    existed = target.exists()
    if existed:
        if target.is_dir():
            return {"ok": False, "error": "Destination is a folder, not a file."}
        if not overwrite:
            return {
                "ok": False,
                "error": "File already exists. Set overwrite=true to replace it.",
                "path": str(target),
            }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else str(content)
        target.write_bytes(text.encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": f"Cannot write file: {exc}"}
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
async def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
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
                _fs_read, args.get("path", ""), args.get("max_bytes", 200_000)
            )
        if name == "fs_search":
            return await asyncio.to_thread(
                _fs_search,
                args.get("query", ""),
                args.get("root"),
                args.get("max_results", 50),
                bool(args.get("search_content", True)),
            )
        if name == "fs_write":
            return await asyncio.to_thread(
                _fs_write,
                args.get("path", ""),
                args.get("content", ""),
                bool(args.get("overwrite", False)),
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
