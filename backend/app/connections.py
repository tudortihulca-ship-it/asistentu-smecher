"""Connection management: CRUD, secrets, model discovery, resolution.

A connection is a provider endpoint plus non-secret configuration.  API keys
live only in Windows Credential Manager and are looked up at request time.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from . import db, secrets
from . import settings as settings_mod
from .providers import registry
from .providers.base import Connection, ModelInfo, Provider, ProviderError
from .providers.presets import PRESETS

MODEL_CACHE_TTL = 60.0
_test_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_model_cache: dict[str, tuple[float, list[ModelInfo]]] = {}
_model_errors: dict[str, tuple[float, ProviderError]] = {}
_key_cache: dict[str, bool] = {}

# Preset fields copied into the connection config (never secrets).
_CONFIG_KEYS = (
    "preset_id",
    "description",
    "key_url",
    "docs_url",
    "free_tier",
    "requires_key",
    "suggested_models",
    "headers",
    "supports_tools",
    "supports_vision",
    "context_window",
    "max_tokens",
    "pricing",
    "auth_header",
    "auth_prefix",
    "pricing_source",
)
_BANNED_CONFIG_KEYS = {"api_key", "apikey", "key", "secret", "token", "password"}


@dataclass
class Resolved:
    connection: Connection
    model: str
    secret: Optional[str]
    provider: Provider
    models: list[ModelInfo] = field(default_factory=list)
    model_info: Optional[ModelInfo] = None

    @property
    def pricing(self) -> Optional[dict[str, float]]:
        for info in self.models:
            if info.id == self.model:
                return info.pricing
        return self.model_info.pricing if self.model_info else None


def clear_cache(connection_id: Optional[str] = None) -> None:
    if connection_id:
        _model_cache.pop(connection_id, None)
        _model_errors.pop(connection_id, None)
        _test_cache.pop(connection_id, None)
        _key_cache.pop(connection_id, None)
    else:
        _model_cache.clear()
        _model_errors.clear()
        _test_cache.clear()
        _key_cache.clear()


# ------------------------------------------------------------------ helpers
def _load_config(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("config")
    parsed: dict[str, Any] = {}
    if isinstance(raw, dict):
        parsed = dict(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            candidate = json.loads(raw)
            if isinstance(candidate, dict):
                parsed = candidate
        except json.JSONDecodeError:
            parsed = {}
    # Defense in depth: legacy or hand-edited rows must never expose secrets
    # through the API, logs, or a provider.
    return {
        key: value
        for key, value in parsed.items()
        if str(key).lower() not in _BANNED_CONFIG_KEYS
    }


def _has_key(connection_id: str, refresh: bool = False) -> bool:
    # Only positive results are cached. A false result is re-checked so a key
    # added directly in Windows Credential Manager is picked up immediately.
    if not refresh and _key_cache.get(connection_id):
        return True
    try:
        present = secrets.has_connection_key(connection_id)
    except secrets.SecretError:
        present = False
    if present:
        _key_cache[connection_id] = True
    else:
        _key_cache.pop(connection_id, None)
    return present


def _to_connection(row: dict[str, Any]) -> Connection:
    return Connection(
        id=str(row.get("id") or ""),
        kind=str(row.get("kind") or ""),
        label=str(row.get("label") or ""),
        base_url=str(row.get("base_url") or ""),
        default_model=str(row.get("default_model") or ""),
        config=_load_config(row),
        enabled=bool(row.get("enabled")),
        has_key=_has_key(str(row.get("id") or "")),
    )


def _connection_public(conn: Connection) -> dict[str, Any]:
    config = conn.config or {}
    return {
        "id": conn.id,
        "kind": conn.kind,
        "label": conn.label,
        "base_url": conn.base_url,
        "default_model": conn.default_model,
        "config": config,
        "enabled": conn.enabled,
        "has_key": conn.has_key,
        "requires_key": bool(config.get("requires_key")),
        "free_tier": bool(config.get("free_tier")),
        "is_local": conn.kind == "ollama"
        or "localhost" in conn.base_url
        or "127.0.0.1" in conn.base_url,
        "preset_id": config.get("preset_id"),
        "provider_available": registry.has(conn.kind),
        "docs_url": config.get("docs_url"),
        "key_url": config.get("key_url"),
        "description": config.get("description"),
    }


def _validate_url(value: str) -> str:
    clean = (value or "").strip().rstrip("/")
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Base URL must start with http:// or https:// and include a host.")
    return clean


def _preset_by_id(preset_id: str) -> Optional[dict[str, Any]]:
    for preset in presets():
        if preset.get("id") == preset_id:
            return preset
    return None


def presets() -> list[dict[str, Any]]:
    """Built-in presets plus presets supplied by enabled plugins."""
    merged = [dict(preset) for preset in PRESETS]
    try:
        from . import plugins

        merged.extend(plugins.plugin_presets())
    except Exception:
        pass
    return merged


def _config_from_preset(preset: Optional[dict[str, Any]], extra: Any) -> dict[str, Any]:
    config: dict[str, Any] = {}
    for source in (preset or {}, extra if isinstance(extra, dict) else {}):
        for key, value in source.items():
            name = str(key)
            if name.lower() in _BANNED_CONFIG_KEYS or value is None:
                continue
            if name in ("id", "label", "kind"):
                continue
            config[name] = value
    return config


def _validate_fallback_chain(connection_id: str, config: dict[str, Any]) -> None:
    chain = config.get("chain")
    if chain is None:
        return
    if not isinstance(chain, list):
        raise ValueError("The fallback chain must be a list of targets.")
    if not chain:
        raise ValueError("Add at least one model to the fallback chain.")
    for target in chain:
        if not isinstance(target, dict):
            raise ValueError("Each fallback target must be an object.")
        target_id = str(target.get("connection_id") or "").strip()
        if not target_id:
            raise ValueError("Each fallback target needs a connection.")
        if target_id == connection_id:
            raise ValueError("A fallback chain cannot include itself.")
        row = db.get_connection_row(target_id)
        if not row:
            raise ValueError("A fallback target connection no longer exists.")
        if str(row.get("kind") or "") == "fallback_llm":
            raise ValueError("Fallback chains cannot include another fallback chain.")
        if not target.get("model"):
            raise ValueError("Each fallback target needs a model.")


# ------------------------------------------------------------------ reads
def list_connections() -> list[dict[str, Any]]:
    return [_connection_public(_to_connection(row)) for row in db.list_connection_rows()]


def get_connection(connection_id: str) -> dict[str, Any]:
    row = db.get_connection_row(connection_id)
    if not row:
        raise ProviderError("Connection not found.", code="not_found", status=404)
    return _connection_public(_to_connection(row))


def _get_conn(connection_id: str) -> Connection:
    row = db.get_connection_row(connection_id)
    if not row:
        raise ProviderError("Connection not found.", code="not_found", status=404)
    return _to_connection(row)


def connection_for_kind(kind: str) -> Optional[Connection]:
    for row in db.list_connection_rows():
        if row.get("kind") == kind and row.get("enabled"):
            return _to_connection(row)
    return None


# ------------------------------------------------------------------ writes
def create_connection(payload: dict[str, Any]) -> dict[str, Any]:
    preset = _preset_by_id(str(payload.get("preset_id") or "")) if payload.get("preset_id") else None
    kind = str(payload.get("kind") or (preset or {}).get("kind") or "").strip()
    if not kind:
        raise ValueError("Choose a provider preset.")
    if not registry.has(kind):
        raise ValueError(
            f"Provider '{kind}' is not available. Install and enable its plugin first."
        )
    label = str(payload.get("label") or (preset or {}).get("label") or "").strip()
    if not label:
        raise ValueError("Give this connection a name.")
    if len(label) > 80:
        raise ValueError("Connection name must be 80 characters or fewer.")

    base_url = _validate_url(
        str(payload.get("base_url") or (preset or {}).get("base_url") or "")
    )
    if not base_url and kind in ("openai_compat", "anthropic"):
        raise ValueError("Add the provider's base URL.")

    config = _config_from_preset(preset, payload.get("config"))
    if preset:
        config["preset_id"] = preset.get("id")
    if kind == "fallback_llm":
        config["requires_key"] = False
        _validate_fallback_chain("", config)
    elif kind != "ollama":
        config.setdefault("requires_key", True)

    row = db.create_connection(
        kind=kind,
        label=label,
        base_url=base_url,
        default_model=str(payload.get("default_model") or "").strip(),
        config=config,
        enabled=bool(payload.get("enabled", True)),
    )
    connection_id = str(row.get("id") or "")
    key = str(payload.get("api_key") or "").strip()
    if key:
        try:
            secrets.set_connection_key(connection_id, key)
        except Exception:
            db.delete_connection(connection_id)
            raise
    if kind == "fallback_llm":
        _validate_fallback_chain(connection_id, config)
    clear_cache(connection_id)
    _key_cache[connection_id] = bool(key)
    return get_connection(connection_id)


def update_connection(connection_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    row = db.get_connection_row(connection_id)
    if not row:
        raise ProviderError("Connection not found.", code="not_found", status=404)
    current = _to_connection(row)
    patch: dict[str, Any] = {}

    if "label" in payload:
        label = str(payload.get("label") or "").strip()
        if not label:
            raise ValueError("Connection name cannot be empty.")
        if len(label) > 80:
            raise ValueError("Connection name must be 80 characters or fewer.")
        patch["label"] = label
    if "base_url" in payload:
        patch["base_url"] = _validate_url(str(payload.get("base_url") or ""))
    if "default_model" in payload:
        patch["default_model"] = str(payload.get("default_model") or "").strip()
    if "enabled" in payload:
        patch["enabled"] = bool(payload["enabled"])

    config = dict(current.config)
    if isinstance(payload.get("config"), dict):
        for key, value in payload["config"].items():
            name = str(key)
            if name.lower() in _BANNED_CONFIG_KEYS:
                continue
            if value is None:
                config.pop(name, None)
            else:
                config[name] = value
    if "config" in payload:
        patch["config"] = config
    if current.kind == "fallback_llm":
        _validate_fallback_chain(connection_id, config)
        patch["config"] = config

    if patch:
        db.update_connection(connection_id, patch)

    key = str(payload.get("api_key") or "").strip()
    if key:
        secrets.set_connection_key(connection_id, key)
        _key_cache[connection_id] = True
    elif payload.get("clear_key"):
        secrets.delete_connection_key(connection_id)
        _key_cache[connection_id] = False

    clear_cache(connection_id)
    return get_connection(connection_id)


def delete_connection(connection_id: str) -> None:
    row = db.get_connection_row(connection_id)
    if not row:
        raise ProviderError("Connection not found.", code="not_found", status=404)
    config = _load_config(row)
    if config.get("preset_id") == "ollama" or row.get("id") == "ollama-local":
        # Keep the built-in local entry; deleting the row breaks legacy UI/test
        # expectations for status.ollama. It can be disabled instead.
        raise ValueError("The built-in Ollama connection cannot be deleted. Disable it instead.")
    secrets.delete_connection_key(connection_id)
    db.delete_connection(connection_id)
    clear_cache(connection_id)
    settings = settings_mod.get_settings()
    if settings.get("default_connection_id") == connection_id:
        settings_mod.update_settings(
            {"default_connection_id": "", "default_model": ""}
        )


# ------------------------------------------------------------------ model discovery
async def _fetch_models(
    connection: Connection, refresh: bool = False
) -> list[ModelInfo]:
    now = time.monotonic()
    if not refresh:
        cached = _model_cache.get(connection.id)
        if cached and now - cached[0] < MODEL_CACHE_TTL:
            return list(cached[1])
        error = _model_errors.get(connection.id)
        if error and now - error[0] < 8.0:
            raise error[1]

    provider = registry.get(connection.kind)
    if connection.config.get("requires_key") and not _has_key(connection.id):
        raise ProviderError(
            "Add an API key for this connection in Settings.",
            code="missing_key",
            retryable=False,
        )
    secret = secrets.get_connection_key(connection.id)
    try:
        models = await provider.list_models(connection, secret)
    except ProviderError as exc:
        _model_errors[connection.id] = (now, exc)
        raise
    _model_errors.pop(connection.id, None)
    _model_cache[connection.id] = (now, list(models))
    return models


async def models_for(
    connection_id: str, refresh: bool = False
) -> dict[str, Any]:
    connection = _get_conn(connection_id)
    if not connection.enabled:
        raise ProviderError("This connection is disabled.", code="disabled")
    models = await _fetch_models(connection, refresh=refresh)
    return {
        "connection": _connection_public(connection),
        "models": [model.public() for model in models],
    }


async def catalog(refresh: bool = False) -> dict[str, Any]:
    """Every enabled connection with its models, failures included."""
    rows = db.list_connection_rows()
    connections = [_to_connection(row) for row in rows if row.get("enabled")]
    settings = settings_mod.get_settings()
    default_id = str(settings.get("default_connection_id") or "")
    connections.sort(
        key=lambda conn: (
            0 if conn.id == default_id else 1,
            0 if conn.kind == "ollama" else 1,
            conn.label.lower(),
        )
    )

    async def load(conn: Connection) -> dict[str, Any]:
        entry = _connection_public(conn)
        entry["status"] = "ok"
        entry["error"] = None
        entry["models"] = []
        if not registry.has(conn.kind):
            entry["status"] = "error"
            entry["error"] = "Provider plugin is not installed or enabled."
            return entry
        try:
            models = await _fetch_models(conn, refresh=refresh)
            entry["models"] = [model.public() for model in models]
        except ProviderError as exc:
            entry["status"] = "error"
            entry["error"] = str(exc)
            entry["error_code"] = exc.code
        except Exception as exc:  # pragma: no cover - defensive
            entry["status"] = "error"
            entry["error"] = f"{type(exc).__name__}: {exc}"
        return entry

    results = await asyncio.gather(*(load(conn) for conn in connections))
    return {
        "connections": list(results),
        "default_connection_id": default_id,
        "default_model": str(settings.get("default_model") or ""),
    }


async def _all_model_records(
    refresh: bool = False,
) -> list[tuple[Connection, list[ModelInfo]]]:
    rows = db.list_connection_rows()
    enabled = [_to_connection(row) for row in rows if row.get("enabled")]
    settings = settings_mod.get_settings()
    default_id = str(settings.get("default_connection_id") or "")
    enabled.sort(
        key=lambda conn: (
            0 if conn.id == default_id else 1,
            0 if conn.kind == "ollama" else 1,
            conn.label.lower(),
        )
    )

    async def load(conn: Connection) -> tuple[Connection, list[ModelInfo]]:
        try:
            return conn, await _fetch_models(conn, refresh=refresh)
        except Exception:
            return conn, []

    return list(await asyncio.gather(*(load(conn) for conn in enabled)))


def _connection_is_local(connection: Connection) -> bool:
    return (
        connection.kind == "ollama"
        or "localhost" in connection.base_url
        or "127.0.0.1" in connection.base_url
    )


def _model_tier(connection: Connection, model: ModelInfo) -> str:
    """Classify a model as free or paid for the simple picker.

    Free means a local model, a model the provider reports at $0, or a model
    on a provider with a known free tier and no published per-token price.
    """
    if _connection_is_local(connection):
        return "free"
    if model.free:
        return "free"
    if connection.config.get("free_tier") and model.pricing is None:
        return "free"
    return "paid"


def _choose_auto_model(
    connection: Connection, models: list[ModelInfo], cost: str
) -> ModelInfo:
    """Pick a sensible model for Auto mode without asking the user."""
    preference = cost if cost in settings_mod.MODEL_COSTS else "any"
    candidates = [
        model
        for model in models
        if preference == "any" or _model_tier(connection, model) == preference
    ]
    if not candidates:
        if preference == "free":
            raise ProviderError(
                f"“{connection.label}” lists no free models. Choose Paid or Any.",
                code="no_model",
            )
        if preference == "paid":
            raise ProviderError(
                f"“{connection.label}” lists no paid models. Choose Free or Any.",
                code="no_model",
            )
        raise ProviderError(
            f"“{connection.label}” returned no models.", code="no_models"
        )

    # Prefer the provider's own suggestions when they are still offered.
    suggested = connection.config.get("suggested_models") or []
    if isinstance(suggested, list):
        for name in suggested:
            match = _match_model(candidates, str(name))
            if match:
                return match

    tool_capable = [model for model in candidates if model.supports_tools]
    if tool_capable:
        candidates = tool_capable

    if _connection_is_local(connection):
        return min(
            candidates,
            key=lambda model: int((model.details or {}).get("size") or 0)
            or 10**18,
        )
    return candidates[0]


def _match_model(models: list[ModelInfo], model: str) -> Optional[ModelInfo]:
    clean = (model or "").strip()
    if not clean:
        return None
    for info in models:
        if info.id == clean:
            return info
    lowered = clean.lower()
    for info in models:
        if info.id.lower() == lowered or info.name.lower() == lowered:
            return info
    if ":" not in clean:
        for info in models:
            if info.id.split(":")[0].lower() == lowered:
                return info
    return None


async def resolve_model(
    connection_id: str = "",
    model: str = "",
    refresh: bool = False,
    cost: str = "",
) -> Resolved:
    settings = settings_mod.get_settings()
    requested_connection = (connection_id or "").strip()
    requested_model = (model or "").strip()
    preference = (cost or str(settings.get("default_model_cost") or "")).strip()
    if preference not in settings_mod.MODEL_COSTS:
        preference = "any"

    if requested_connection:
        connection = _get_conn(requested_connection)
        if not connection.enabled:
            raise ProviderError("This connection is disabled.", code="disabled")
        provider = registry.get(connection.kind)
        if connection.config.get("requires_key") and not _has_key(connection.id):
            raise ProviderError(
                f"Add an API key for “{connection.label}” in Settings.",
                code="missing_key",
            )
        secret = secrets.get_connection_key(connection.id)
        models: list[ModelInfo] = []
        model_error: Optional[ProviderError] = None
        try:
            models = await _fetch_models(connection, refresh=refresh)
        except ProviderError as exc:
            model_error = exc
        chosen = requested_model
        if not chosen and not cost:
            chosen = connection.default_model
        match = _match_model(models, chosen) if chosen else None
        if not chosen:
            if models:
                preferred = _choose_auto_model(connection, models, preference)
                chosen = preferred.id
                match = preferred
            elif connection.default_model:
                chosen = connection.default_model
        if not chosen:
            raise model_error or ProviderError(
                f"Choose a model for “{connection.label}” or set a default in Settings.",
                code="no_model",
            )
        if connection.kind == "ollama" and models:
            if not match:
                raise ProviderError(
                    f"Model '{chosen}' is not installed. Available: {', '.join(item.id for item in models)}",
                    code="not_found",
                )
            chosen = match.id
        return Resolved(
            connection=connection,
            model=chosen,
            secret=secret,
            provider=provider,
            models=models,
            model_info=match,
        )

    records = await _all_model_records(refresh=refresh)

    if requested_model:
        for connection, models in records:
            match = _match_model(models, requested_model)
            if match:
                provider = registry.get(connection.kind)
                return Resolved(
                    connection=connection,
                    model=match.id,
                    secret=secrets.get_connection_key(connection.id),
                    provider=provider,
                    models=models,
                    model_info=match,
                )
        # A model id may be valid without appearing in /models (some custom
        # endpoints). Only allow that when the target is unambiguous.
        default_id = str(settings.get("default_connection_id") or "")
        default_conn = next(
            (conn for conn, _ in records if conn.id == default_id), None
        )
        if default_conn:
            provider = registry.get(default_conn.kind)
            return Resolved(
                connection=default_conn,
                model=requested_model,
                secret=secrets.get_connection_key(default_conn.id),
                provider=provider,
                models=next(models for conn, models in records if conn.id == default_conn.id),
            )
        if len(records) == 1:
            connection, models = records[0]
            provider = registry.get(connection.kind)
            return Resolved(
                connection=connection,
                model=requested_model,
                secret=secrets.get_connection_key(connection.id),
                provider=provider,
                models=models,
            )
        if not records:
            raise ProviderError(
                "No enabled AI connections. Add one in Settings.",
                code="no_connection",
            )
        raise ProviderError(
            "That model is not listed by any connection. Pick a model from a specific connection.",
            code="not_found",
        )

    default_id = str(settings.get("default_connection_id") or "")
    default_conn = next((conn for conn, _ in records if conn.id == default_id), None)
    if default_conn:
        models = next(models for conn, models in records if conn.id == default_conn.id)
        chosen = ""
        if not cost:
            chosen = default_conn.default_model or str(settings.get("default_model") or "")
        match = _match_model(models, chosen)
        if not chosen and models:
            preferred = _choose_auto_model(default_conn, models, preference)
            chosen = preferred.id
            match = preferred
        if not chosen:
            raise ProviderError(
                f"Choose a model for “{default_conn.label}”.",
                code="no_model",
            )
        return Resolved(
            connection=default_conn,
            model=match.id if match else chosen,
            secret=secrets.get_connection_key(default_conn.id),
            provider=registry.get(default_conn.kind),
            models=models,
            model_info=match,
        )

    # No explicit default. Prefer the only connection that actually has
    # models; this keeps the v0.1.0 "one local model just works" behaviour.
    with_models = [(conn, models) for conn, models in records if models]
    if len(with_models) == 1:
        connection, models = with_models[0]
        preferred = _choose_auto_model(connection, models, preference)
        return Resolved(
            connection=connection,
            model=preferred.id,
            secret=secrets.get_connection_key(connection.id),
            provider=registry.get(connection.kind),
            models=models,
            model_info=preferred,
        )
    if len(records) == 1:
        # A single connection with no model list still gets a clean
        # provider-specific error from the agent (for example Ollama offline).
        connection, models = records[0]
        return Resolved(
            connection=connection,
            model=connection.default_model,
            secret=secrets.get_connection_key(connection.id),
            provider=registry.get(connection.kind),
            models=models,
        )
    if not records:
        raise ProviderError(
            "No enabled AI connections. Add one in Settings.",
            code="no_connection",
        )
    raise ProviderError(
        "Choose a model in the header before sending a message.",
        code="no_model",
    )


async def test_connection(connection_id: str, refresh: bool = True) -> dict[str, Any]:
    connection = _get_conn(connection_id)
    started = time.monotonic()
    entry: dict[str, Any] = {
        "connection_id": connection.id,
        "label": connection.label,
        "kind": connection.kind,
        "ok": False,
    }
    if not registry.has(connection.kind):
        entry["error"] = "Provider plugin is not installed or enabled."
        entry["code"] = "provider_missing"
        return entry
    if connection.config.get("requires_key") and not _has_key(connection.id, refresh=True):
        entry["error"] = "Add an API key for this connection."
        entry["code"] = "missing_key"
        return entry
    try:
        secret = secrets.get_connection_key(connection.id)
        provider = registry.get(connection.kind)
        health = await provider.health(connection, secret)
        entry.update(health)
        entry["ok"] = bool(health.get("ok"))
        if entry["ok"]:
            try:
                models = await _fetch_models(connection, refresh=refresh)
                entry["models"] = len(models)
                entry["model_ids"] = [model.id for model in models]
                entry["vision_models"] = [
                    model.id for model in models if model.supports_vision
                ]
                # Capability metadata is often missing on compatible gateways.
                # Probe a model only when its vision support is still unknown.
                probe = getattr(provider, "probe_vision", None)
                if probe is not None and models:
                    known = entry["vision_models"]
                    unknown = [m for m in models if m.id not in known]
                    if unknown and connection.kind == "openai_compat":
                        target = unknown[0]
                        verdict = await probe(connection, secret, target.id)
                        entry["vision_probe"] = {
                            "model": target.id,
                            "supports_vision": verdict,
                        }
                        if verdict is True and target.id not in known:
                            entry["vision_models"].append(target.id)
            except ProviderError:
                pass
    except ProviderError as exc:
        entry["ok"] = False
        entry["error"] = str(exc)
        entry["code"] = exc.code
    except Exception as exc:  # pragma: no cover - defensive
        entry["ok"] = False
        entry["error"] = f"{type(exc).__name__}: {exc}"
    entry["latency_ms"] = int((time.monotonic() - started) * 1000)
    _test_cache[connection_id] = (time.monotonic(), entry)
    return entry
