"""User settings with defaults and validation."""
from pathlib import Path
from typing import Any

from . import db
from .config import WORKSPACE_DIR

SAFETY_MODES = ("safe", "balanced", "trusted", "unrestricted")
MODEL_COSTS = ("free", "paid", "any")
SETTINGS_KEY = "app"


def default_settings() -> dict[str, Any]:
    home = Path.home()
    folders = [
        str(WORKSPACE_DIR),
        str(home / "Downloads"),
        str(home / "Documents"),
        str(home / "Desktop"),
    ]
    return {
        "safety_mode": "balanced",
        "allowed_folders": folders,
        "default_connection_id": "",
        "default_model": "",
        "default_model_cost": "any",
        "max_steps": 12,
        "temperature": 0.4,
        "onboarding_complete": False,
    }


def get_settings() -> dict[str, Any]:
    stored = db.get_setting(SETTINGS_KEY) or {}
    merged = {**default_settings(), **stored}
    if merged.get("safety_mode") not in SAFETY_MODES:
        merged["safety_mode"] = "balanced"
    if not isinstance(merged.get("allowed_folders"), list):
        merged["allowed_folders"] = default_settings()["allowed_folders"]
    try:
        merged["max_steps"] = max(1, min(int(merged.get("max_steps", 12)), 30))
    except (TypeError, ValueError):
        merged["max_steps"] = 12
    try:
        merged["temperature"] = max(0.0, min(float(merged.get("temperature", 0.4)), 1.5))
    except (TypeError, ValueError):
        merged["temperature"] = 0.4
    merged["default_connection_id"] = str(merged.get("default_connection_id") or "").strip()
    merged["default_model"] = str(merged.get("default_model") or "").strip()
    if merged.get("default_model_cost") not in MODEL_COSTS:
        merged["default_model_cost"] = "any"
    merged["onboarding_complete"] = bool(merged.get("onboarding_complete"))
    return merged


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    current = get_settings()
    clean: dict[str, Any] = {}

    if "safety_mode" in patch:
        mode = patch["safety_mode"]
        if mode not in SAFETY_MODES:
            raise ValueError(f"Invalid safety_mode. Choose one of: {', '.join(SAFETY_MODES)}")
        clean["safety_mode"] = mode

    if "allowed_folders" in patch:
        folders = patch["allowed_folders"]
        if not isinstance(folders, list):
            raise ValueError("allowed_folders must be a list of paths")
        clean["allowed_folders"] = [
            str(Path(str(f)).expanduser()).strip()
            for f in folders
            if isinstance(f, str) and str(f).strip()
        ]

    if "default_connection_id" in patch:
        clean["default_connection_id"] = str(patch["default_connection_id"] or "").strip()

    if "default_model" in patch:
        clean["default_model"] = str(patch["default_model"] or "").strip()

    if "default_model_cost" in patch:
        cost = str(patch["default_model_cost"] or "").strip()
        if cost not in MODEL_COSTS:
            raise ValueError(
                f"Invalid default_model_cost. Choose one of: {', '.join(MODEL_COSTS)}"
            )
        clean["default_model_cost"] = cost

    if "onboarding_complete" in patch:
        clean["onboarding_complete"] = bool(patch["onboarding_complete"])

    if "max_steps" in patch:
        try:
            clean["max_steps"] = max(1, min(int(patch["max_steps"]), 30))
        except (TypeError, ValueError):
            raise ValueError("max_steps must be a number between 1 and 30")

    if "temperature" in patch:
        try:
            clean["temperature"] = max(0.0, min(float(patch["temperature"]), 1.5))
        except (TypeError, ValueError):
            raise ValueError("temperature must be a number between 0 and 1.5")

    merged = {**current, **clean}
    db.set_setting(SETTINGS_KEY, merged)
    return merged
