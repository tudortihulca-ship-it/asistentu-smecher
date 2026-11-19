"""Built-in provider adapters."""
from .anthropic import AnthropicProvider
from .ollama_provider import OllamaProvider
from .openai_compat import OpenAICompatibleProvider
from .presets import PRESETS
from .registry import registry

_registered = False


def register_builtins() -> None:
    global _registered
    if _registered:
        return
    registry.register("ollama", OllamaProvider(), replace=True)
    registry.register("openai_compat", OpenAICompatibleProvider(), replace=True)
    registry.register("anthropic", AnthropicProvider(), replace=True)
    _registered = True


__all__ = [
    "PRESETS",
    "register_builtins",
    "registry",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "AnthropicProvider",
]
