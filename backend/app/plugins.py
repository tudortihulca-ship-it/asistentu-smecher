"""User-installed plugins.

A ``.aceplugin`` file is a zip archive with an ``ace-plugin.json`` manifest and
a Python entry file.  Plugins are trusted, in-process Python code: ACE shows
their declared permissions and requires an explicit enable step, but this
version does not sandbox or sign them.

Provider plugins receive a host object with connection-aware helpers.  The
host resolves API keys itself; plugin code never sees a key.
"""
from __future__ import annotations

import importlib.util
import inspect
import io
import json
import re
import shutil
import sys
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from . import db
from .config import PLUGIN_DIR
from .providers import registry
from .providers.base import ChatChunk, ModelInfo, ProviderError

API_VERSION = 1
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 60 * 1024 * 1024
MAX_FILES = 2000

TRUST_WARNING = (
    "Plugins are trusted Python code that runs inside ACE with the same access "
    "as the app itself. Only install plugins you trust. This version shows "
    "declared permissions and requires an explicit enable step, but it does not "
    "sandbox plugins or verify signatures."
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+([._+-][0-9A-Za-z.-]+)?$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_BANNED_CONFIG_KEYS = {"api_key", "apikey", "key", "secret", "token", "password"}


@dataclass
class LoadedPlugin:
    manifest: dict[str, Any]
    path: Path
    provider_kind: str
    provider: Any
    module_name: str


_loaded: dict[str, LoadedPlugin] = {}


# ------------------------------------------------------------------ host
class PluginHost:
    """The only surface a provider plugin gets.

    Keys stay in the host.  Plugins pass a connection id and the host resolves
    the secret, calls the built-in provider, and streams normalized chunks.
    """

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        # Stable aliases so plugin code can build provider objects without
        # importing ACE internals.
        self.ChatChunk = ChatChunk
        self.ModelInfo = ModelInfo
        self.ProviderError = ProviderError

    def get_connection(self, connection_id: str) -> dict[str, Any]:
        from . import connections

        return connections.get_connection(connection_id)

    async def list_models(self, connection_id: str) -> list[ModelInfo]:
        from . import connections

        resolved = await connections.resolve_model(connection_id)
        if resolved.connection.kind == "fallback_llm":
            raise ProviderError(
                "Fallback chains cannot reference another fallback chain.",
                code="fallback_loop",
            )
        return resolved.models

    async def supports_tools(self, connection_id: str, model: str = "") -> bool:
        from . import connections

        try:
            resolved = await connections.resolve_model(connection_id, model)
        except ProviderError:
            return True
        if resolved.connection.kind == "fallback_llm":
            return True
        info = resolved.model_info
        if info is not None:
            return bool(info.supports_tools)
        return True

    async def chat_stream(
        self,
        connection_id: str,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
    ) -> AsyncIterator[ChatChunk]:
        from . import connections

        resolved = await connections.resolve_model(connection_id, model)
        if resolved.connection.kind == "fallback_llm":
            raise ProviderError(
                "Fallback chains cannot reference another fallback chain.",
                code="fallback_loop",
            )
        async for chunk in resolved.provider.chat_stream(
            resolved.connection,
            resolved.secret,
            resolved.model,
            messages,
            tools,
            temperature,
        ):
            yield chunk


# ------------------------------------------------------------------ validation
def _clean_manifest(raw: Any, base: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Plugin manifest must be a JSON object.")
    plugin_id = str(raw.get("id") or "").strip()
    if not _ID_RE.match(plugin_id):
        raise ValueError("Plugin id must be 2-64 lowercase letters, digits, dots, dashes or underscores.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("Plugin name is required.")
    version = str(raw.get("version") or "").strip()
    if not _VERSION_RE.match(version):
        raise ValueError("Plugin version must look like 1.0.0.")
    api_version = raw.get("api_version")
    if api_version != API_VERSION:
        raise ValueError(
            f"This plugin targets API version {api_version}; ACE supports {API_VERSION}."
        )
    entry = str(raw.get("entry") or "plugin.py").strip()
    entry_path = Path(entry)
    if entry_path.is_absolute() or ".." in entry_path.parts or entry_path.suffix != ".py":
        raise ValueError("Plugin entry must be a relative .py file inside the plugin.")
    provider_kind = str(raw.get("provider_kind") or "").strip()
    if provider_kind and not _KIND_RE.match(provider_kind):
        raise ValueError("provider_kind must be lowercase letters, digits or underscores.")
    permissions = raw.get("permissions")
    if permissions is None:
        permissions = []
    if not isinstance(permissions, list) or not all(
        isinstance(item, str) and item.strip() for item in permissions
    ):
        raise ValueError("permissions must be a list of short strings.")
    if len(permissions) > 20:
        raise ValueError("Too many permissions declared.")

    presets: list[dict[str, Any]] = []
    raw_presets = raw.get("presets") or []
    if not isinstance(raw_presets, list):
        raise ValueError("presets must be a list.")
    if len(raw_presets) > 50:
        raise ValueError("Too many presets declared.")
    for item in raw_presets:
        if not isinstance(item, dict):
            raise ValueError("Each preset must be an object.")
        preset_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        kind = str(item.get("kind") or provider_kind).strip()
        if not preset_id or not label or not kind:
            raise ValueError("Each preset needs id, label and kind.")
        if provider_kind and kind != provider_kind:
            raise ValueError("Plugin presets can only use the plugin's own provider kind.")
        clean = dict(item)
        for key in ("requires_key", "free_tier"):
            clean.setdefault(key, False)
        for banned in _BANNED_CONFIG_KEYS:
            if banned in clean:
                raise ValueError("Presets must not contain API keys or secrets.")
        presets.append(clean)

    return {
        "id": plugin_id,
        "name": name,
        "version": version,
        "description": str(raw.get("description") or "").strip(),
        "author": str(raw.get("author") or "").strip(),
        "api_version": api_version,
        "entry": entry,
        "provider_kind": provider_kind,
        "permissions": [item.strip() for item in permissions],
        "presets": presets,
    }


def _safe_zip_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > MAX_FILES:
        raise ValueError("Plugin archive contains too many files.")
    total = 0
    for member in members:
        name = member.filename
        if not name or name.endswith("/"):
            continue
        if "\\" in name:
            raise ValueError("Plugin archive paths must use forward slashes.")
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", name):
            raise ValueError("Plugin archive contains an unsafe path.")
        mode = (member.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("Plugin archives must not contain symbolic links.")
        total += member.file_size
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("Plugin archive is too large when unpacked.")
    return [member for member in members if not member.filename.endswith("/")]


# ------------------------------------------------------------------ install
def install_from_bytes(data: bytes) -> dict[str, Any]:
    if not data:
        raise ValueError("The plugin file is empty.")
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("Plugin archive is larger than 25 MB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("This is not a valid .aceplugin zip archive.") from exc

    with archive:
        members = _safe_zip_members(archive)
        manifests = [
            member.filename
            for member in members
            if member.filename == "ace-plugin.json"
            or member.filename.count("/") == 1
            and member.filename.endswith("/ace-plugin.json")
        ]
        if len(manifests) != 1:
            raise ValueError("Plugin archive must contain exactly one ace-plugin.json at its root.")
        manifest_name = manifests[0]
        prefix = manifest_name[: -len("ace-plugin.json")]
        try:
            raw = json.loads(archive.read(manifest_name).decode("utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Plugin manifest is not valid UTF-8 JSON.") from exc

        for member in members:
            if not member.filename.startswith(prefix):
                raise ValueError("All plugin files must share the manifest's folder.")

        temp_dir = PLUGIN_DIR / f".install-{uuid.uuid4().hex}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        try:
            for member in members:
                relative = member.filename[len(prefix):]
                if not relative or relative == "ace-plugin.json":
                    target = temp_dir / "ace-plugin.json" if relative == "ace-plugin.json" else None
                else:
                    target = temp_dir / relative
                if target is None:
                    continue
                resolved = target.resolve()
                if temp_dir.resolve() not in resolved.parents and resolved != temp_dir.resolve():
                    raise ValueError("Plugin archive contains an unsafe path.")
                resolved.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, resolved.open("wb") as handle:
                    shutil.copyfileobj(source, handle)

            manifest = _clean_manifest(raw, temp_dir)
            entry = (temp_dir / manifest["entry"]).resolve()
            if temp_dir.resolve() not in entry.parents:
                raise ValueError("Plugin entry escapes the plugin folder.")
            if not entry.is_file():
                raise ValueError(f"Plugin entry '{manifest['entry']}' is missing.")
            plugin_id = manifest["id"]
            target_dir = (PLUGIN_DIR / plugin_id).resolve()
            if PLUGIN_DIR.resolve() not in target_dir.parents:
                raise ValueError("Plugin id resolves outside the plugin folder.")

            if plugin_id in _loaded:
                _unload(plugin_id)
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.move(str(temp_dir), str(target_dir))
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    db.set_plugin_state(plugin_id, False, manifest["version"])
    clear_plugin_caches()
    return {
        "ok": True,
        "installed": True,
        "enabled": False,
        "plugin": _plugin_entry(target_dir, manifest),
        "trust_warning": TRUST_WARNING,
        "note": "Review the permissions, then enable the plugin to use it.",
    }


def _clear_connection_cache() -> None:
    try:
        from . import connections

        connections.clear_cache()
    except Exception:
        pass


def clear_plugin_caches() -> None:
    _clear_connection_cache()


# ------------------------------------------------------------------ load
def _plugin_entry(path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    state = db.get_plugin_state(manifest["id"])
    loaded = _loaded.get(manifest["id"])
    enabled = bool(state.get("enabled")) if state else False
    return {
        "id": manifest["id"],
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest.get("description"),
        "author": manifest.get("author"),
        "api_version": manifest.get("api_version"),
        "provider_kind": manifest.get("provider_kind"),
        "permissions": manifest.get("permissions") or [],
        "presets": manifest.get("presets") or [],
        "enabled": enabled,
        "loaded": loaded is not None,
        "error": _load_errors.get(manifest["id"]),
        "installed_at": state.get("installed_at") if state else None,
        "path": str(path),
    }


_load_errors: dict[str, str] = {}


def _read_manifest(path: Path) -> dict[str, Any]:
    raw = json.loads((path / "ace-plugin.json").read_text(encoding="utf-8-sig"))
    return _clean_manifest(raw, path)


def _load(manifest: dict[str, Any], path: Path) -> LoadedPlugin:
    plugin_id = manifest["id"]
    entry = path / manifest["entry"]
    module_name = f"ace_plugin_{plugin_id.replace('-', '_').replace('.', '_')}"
    if module_name in sys.modules:
        del sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, entry)
    if not spec or not spec.loader:
        raise RuntimeError("Could not load the plugin entry file.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    register = getattr(module, "register", None)
    if not callable(register):
        sys.modules.pop(module_name, None)
        raise RuntimeError("Plugin entry has no register(host) function.")
    provider = register(PluginHost(plugin_id))
    if inspect.isawaitable(provider):
        raise RuntimeError("register(host) must be synchronous.")
    if provider is None:
        sys.modules.pop(module_name, None)
        raise RuntimeError("register(host) returned nothing.")
    kind = str(manifest.get("provider_kind") or "").strip()
    if not kind:
        kind = str(getattr(provider, "kind", "") or "").strip()
    if not kind:
        sys.modules.pop(module_name, None)
        raise RuntimeError("Plugin manifest needs provider_kind.")
    if kind in registry.kinds() and not any(
        item.provider_kind == kind and item.manifest["id"] == plugin_id
        for item in _loaded.values()
    ):
        # Another plugin or a built-in already owns this kind.
        sys.modules.pop(module_name, None)
        if kind in ("ollama", "openai_compat", "anthropic"):
            raise RuntimeError(f"Provider kind '{kind}' is reserved for a built-in provider.")
        raise RuntimeError(
            f"Provider kind '{kind}' is already used by another plugin. "
            "Remove or disable that plugin first."
        )
    registry.register(kind, provider, replace=True)
    return LoadedPlugin(
        manifest=manifest,
        path=path,
        provider_kind=kind,
        provider=provider,
        module_name=module_name,
    )


def _unload(plugin_id: str) -> None:
    loaded = _loaded.pop(plugin_id, None)
    if not loaded:
        return
    try:
        if registry.get(loaded.provider_kind) is loaded.provider:
            registry.unregister(loaded.provider_kind)
    except ProviderError:
        pass
    sys.modules.pop(loaded.module_name, None)
    _clear_connection_cache()


def load_enabled() -> list[str]:
    """Load every installed plugin whose stored state is enabled."""
    loaded_ids: list[str] = []
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    for path in sorted(PLUGIN_DIR.iterdir()):
        if not path.is_dir() or path.name.startswith("."):
            continue
        manifest_path = path / "ace-plugin.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = _read_manifest(path)
        except Exception as exc:
            _load_errors[path.name] = f"Invalid manifest: {exc}"
            continue
        plugin_id = manifest["id"]
        if plugin_id != path.name:
            _load_errors[path.name] = "Plugin folder name does not match its manifest id."
            continue
        state = db.get_plugin_state(plugin_id)
        if not state or not state.get("enabled"):
            continue
        try:
            _loaded[plugin_id] = _load(manifest, path)
            _load_errors.pop(plugin_id, None)
            loaded_ids.append(plugin_id)
        except Exception as exc:
            _load_errors[plugin_id] = f"{type(exc).__name__}: {exc}"
            db.set_plugin_state(plugin_id, False, manifest["version"])
    if loaded_ids:
        _clear_connection_cache()
    return loaded_ids


def list_plugins() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    for path in sorted(PLUGIN_DIR.iterdir()):
        if not path.is_dir() or path.name.startswith("."):
            continue
        manifest_path = path / "ace-plugin.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = _read_manifest(path)
            entry = _plugin_entry(path, manifest)
            entry["valid"] = True
        except Exception as exc:
            state = db.get_plugin_state(path.name)
            entry = {
                "id": path.name,
                "name": path.name,
                "version": "",
                "description": "",
                "author": "",
                "api_version": None,
                "provider_kind": None,
                "permissions": [],
                "presets": [],
                "enabled": bool(state.get("enabled")) if state else False,
                "loaded": False,
                "error": f"Invalid manifest: {exc}",
                "installed_at": state.get("installed_at") if state else None,
                "path": str(path),
                "valid": False,
            }
        items.append(entry)
    return {"plugins": items, "trust_warning": TRUST_WARNING, "plugin_dir": str(PLUGIN_DIR)}


def _installed_path(plugin_id: str) -> Path:
    if not _ID_RE.match(plugin_id or ""):
        raise ValueError("Invalid plugin id.")
    path = (PLUGIN_DIR / plugin_id).resolve()
    if PLUGIN_DIR.resolve() not in path.parents:
        raise ValueError("Invalid plugin id.")
    return path


def enable(plugin_id: str) -> dict[str, Any]:
    path = _installed_path(plugin_id)
    if not (path / "ace-plugin.json").is_file():
        raise ValueError("Plugin is not installed.")
    try:
        manifest = _read_manifest(path)
    except Exception as exc:
        raise ValueError(f"Plugin manifest is invalid: {exc}") from exc
    if manifest["id"] != plugin_id:
        raise ValueError("The plugin folder name does not match its manifest id.")
    if plugin_id in _loaded:
        db.set_plugin_state(plugin_id, True, manifest["version"])
        return _plugin_entry(path, manifest)
    try:
        _loaded[plugin_id] = _load(manifest, path)
        _load_errors.pop(plugin_id, None)
    except Exception as exc:
        db.set_plugin_state(plugin_id, False, manifest["version"])
        _load_errors[plugin_id] = f"{type(exc).__name__}: {exc}"
        raise ValueError(f"Could not enable plugin: {exc}") from exc
    db.set_plugin_state(plugin_id, True, manifest["version"])
    clear_plugin_caches()
    return _plugin_entry(path, manifest)


def disable(plugin_id: str) -> dict[str, Any]:
    path = _installed_path(plugin_id)
    manifest: dict[str, Any] = {"id": plugin_id, "name": plugin_id}
    if (path / "ace-plugin.json").is_file():
        try:
            manifest = _read_manifest(path)
        except Exception:
            pass
    _unload(plugin_id)
    db.set_plugin_state(plugin_id, False, str(manifest.get("version") or ""))
    clear_plugin_caches()
    if (path / "ace-plugin.json").is_file():
        return _plugin_entry(path, manifest)
    return {"id": plugin_id, "enabled": False, "loaded": False}


def remove(plugin_id: str) -> dict[str, Any]:
    path = _installed_path(plugin_id)
    _unload(plugin_id)
    if path.exists():
        shutil.rmtree(path)
    db.delete_plugin_state(plugin_id)
    _load_errors.pop(plugin_id, None)
    clear_plugin_caches()
    return {"ok": True, "removed": plugin_id}


def plugin_presets() -> list[dict[str, Any]]:
    presets: list[dict[str, Any]] = []
    for plugin_id, loaded in _loaded.items():
        for preset in loaded.manifest.get("presets") or []:
            clean = dict(preset)
            clean["plugin_id"] = plugin_id
            clean["plugin_name"] = loaded.manifest.get("name")
            presets.append(clean)
    return presets


def loaded_kinds() -> list[str]:
    return [item.provider_kind for item in _loaded.values()]
