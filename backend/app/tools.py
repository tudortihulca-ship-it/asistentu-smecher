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
from .permissions import resolve_path

MAX_READ_BYTES = 1_000_000
MAX_OUTPUT = 30_000
MAX_SEARCH_FILES = 5000
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", "data", "dist", ".ollama"}


# ------------------------------------------------------------------ schemas
TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fs_list",
            "description": "List files and folders at a path. Returns name, type, size and modified time. Defaults to the ACE workspace.",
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
            "description": "Read a text file and return its contents. Binary files are rejected.",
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
            "description": "Search files by name or text content under a folder. Skips .git, node_modules and other heavy folders.",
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


# ------------------------------------------------------------------ helpers
def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _entry(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "name": path.name,
        "path": str(path),
        "type": "folder" if path.is_dir() else "file",
        "size": stat.st_size if path.is_file() else None,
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


def _fs_search(query: str, root: Optional[str] = None, max_results: int = 50) -> dict[str, Any]:
    needle = (query or "").strip().lower()
    if not needle:
        return {"ok": False, "error": "Search query is empty."}
    base = resolve_path(root or str(WORKSPACE_DIR))
    if not base.exists():
        return {"ok": False, "error": f"Search root does not exist: {base}"}
    limit = max(1, min(int(max_results or 50), 200))
    matches: list[dict[str, Any]] = []
    scanned = 0
    truncated = False

    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name.lower() not in SKIP_DIRS]
        for filename in filenames:
            if len(matches) >= limit or scanned >= MAX_SEARCH_FILES:
                truncated = True
                break
            scanned += 1
            file_path = Path(dirpath) / filename
            if needle in filename.lower():
                matches.append(
                    {"path": str(file_path), "match": "filename", "line": None, "snippet": filename}
                )
                continue
            try:
                if file_path.stat().st_size > 1_000_000:
                    continue
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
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
        if len(matches) >= limit or scanned >= MAX_SEARCH_FILES:
            truncated = True
            break

    return {
        "ok": True,
        "query": query,
        "root": str(base),
        "matches": matches,
        "scanned_files": scanned,
        "truncated": truncated,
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
        target.write_text(text, encoding="utf-8")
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
        if name == "system_info":
            return await asyncio.to_thread(_system_info)
        return {"ok": False, "error": f"Unknown tool: {name}"}
    except Exception as exc:  # never crash the agent loop on tool errors
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
