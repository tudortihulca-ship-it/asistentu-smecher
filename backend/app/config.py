"""Shared configuration and paths for the ACE backend."""
import os
import sys
from pathlib import Path

APP_VERSION = "0.2.5"
FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    # Bundled ace-backend.exe: keep runtime files outside the read-only app folder.
    ROOT = Path(sys.executable).resolve().parent
    _local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    _default_data = _local_app / "ACE" / "data"
    _default_workspace = Path.home() / "Documents" / "ACE Workspace"
else:
    ROOT = Path(__file__).resolve().parents[2]
    _default_data = ROOT / "data"
    _default_workspace = ROOT / "workspace"

DATA_DIR = Path(os.environ.get("ACE_DATA_DIR", str(_default_data))).resolve()
WORKSPACE_DIR = Path(os.environ.get("ACE_WORKSPACE_DIR", str(_default_workspace))).resolve()
DB_PATH = DATA_DIR / "ace.db"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
UPLOAD_DIR = DATA_DIR / "uploads"
IMAGE_CACHE_DIR = DATA_DIR / "image_cache"
LOG_DIR = DATA_DIR / "logs"
PLUGIN_DIR = DATA_DIR / "plugins"
AI_TRACE_PATH = LOG_DIR / "ai-trace.log"

PORT = int(os.environ.get("ACE_PORT", "8765"))
TOKEN = os.environ.get("ACE_TOKEN", "")
OLLAMA_BASE = os.environ.get("ACE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
