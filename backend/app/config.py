"""Shared configuration and paths for the ACE backend."""
import os
from pathlib import Path

APP_VERSION = "0.1.0"

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("ACE_DATA_DIR", str(ROOT / "data"))).resolve()
WORKSPACE_DIR = Path(os.environ.get("ACE_WORKSPACE_DIR", str(ROOT / "workspace"))).resolve()
DB_PATH = DATA_DIR / "ace.db"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
LOG_DIR = DATA_DIR / "logs"
AI_TRACE_PATH = LOG_DIR / "ai-trace.log"

PORT = int(os.environ.get("ACE_PORT", "8765"))
TOKEN = os.environ.get("ACE_TOKEN", "")
OLLAMA_BASE = os.environ.get("ACE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
