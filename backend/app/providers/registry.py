"""Provider registry shared by built-ins and plugins."""
from __future__ import annotations

from typing import Optional

from .base import Provider, ProviderError


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}

    def register(self, kind: str, provider: Provider, replace: bool = False) -> None:
        key = (kind or "").strip()
        if not key:
            raise ValueError("Provider kind is empty.")
        if key in self._providers and not replace:
            raise ValueError(f"Provider '{key}' is already registered.")
        self._providers[key] = provider

    def unregister(self, kind: str) -> None:
        self._providers.pop(kind, None)

    def get(self, kind: str) -> Provider:
        provider = self._providers.get(kind)
        if not provider:
            raise ProviderError(
                f"Provider '{kind}' is not available. Install or enable its plugin.",
                code="provider_missing",
            )
        return provider

    def has(self, kind: str) -> bool:
        return kind in self._providers

    def kinds(self) -> list[str]:
        return sorted(self._providers)


registry = ProviderRegistry()
