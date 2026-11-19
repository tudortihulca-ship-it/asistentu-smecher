"""API key storage.

Keys live in Windows Credential Manager through the ``keyring`` package.  They
are never written to SQLite, JSON, logs, traces, or returned to the renderer.
Tests can opt into an in-process memory store with ACE_SECRET_STORE=memory.
"""
from __future__ import annotations

import os
import threading
from typing import Optional, Protocol

SERVICE = "ACE"


class SecretError(RuntimeError):
    """Raised when the operating-system secret store is unavailable."""


class SecretStore(Protocol):
    def set(self, name: str, value: str) -> None: ...

    def get(self, name: str) -> Optional[str]: ...

    def delete(self, name: str) -> None: ...


class KeyringStore:
    def __init__(self) -> None:
        try:
            import keyring
        except Exception as exc:  # pragma: no cover - packaging failure path
            raise SecretError(f"Credential storage is unavailable: {exc}") from exc
        self._keyring = keyring

    def set(self, name: str, value: str) -> None:
        try:
            self._keyring.set_password(SERVICE, name, value)
        except Exception as exc:
            raise SecretError(f"Could not save the key in Windows Credential Manager: {exc}") from exc

    def get(self, name: str) -> Optional[str]:
        try:
            return self._keyring.get_password(SERVICE, name)
        except Exception as exc:
            raise SecretError(f"Could not read the key from Windows Credential Manager: {exc}") from exc

    def delete(self, name: str) -> None:
        try:
            self._keyring.delete_password(SERVICE, name)
        except Exception:
            # Deleting a missing entry is not an error for our callers.
            return


class MemoryStore:
    """Process-local store used by the test suite."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def set(self, name: str, value: str) -> None:
        self._values[name] = value

    def get(self, name: str) -> Optional[str]:
        return self._values.get(name)

    def delete(self, name: str) -> None:
        self._values.pop(name, None)


_lock = threading.Lock()
_store: Optional[SecretStore] = None


def store() -> SecretStore:
    global _store
    if _store is None:
        with _lock:
            if _store is None:
                if os.environ.get("ACE_SECRET_STORE", "").lower() == "memory":
                    _store = MemoryStore()
                else:
                    _store = KeyringStore()
    return _store


def reset_store(new_store: Optional[SecretStore] = None) -> None:
    """Replace the store (tests use this)."""
    global _store
    with _lock:
        _store = new_store


def connection_key_name(connection_id: str) -> str:
    return f"connection:{connection_id}"


def set_connection_key(connection_id: str, api_key: str) -> None:
    value = (api_key or "").strip()
    if not value:
        raise ValueError("API key is empty.")
    store().set(connection_key_name(connection_id), value)


def get_connection_key(connection_id: str) -> Optional[str]:
    value = store().get(connection_key_name(connection_id))
    return value.strip() if value else None


def delete_connection_key(connection_id: str) -> None:
    store().delete(connection_key_name(connection_id))


def has_connection_key(connection_id: str) -> bool:
    return bool(get_connection_key(connection_id))


def last4(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    clean = value.strip()
    if len(clean) <= 4:
        return "••••"
    return clean[-4:]
