"""Vision capability detection for OpenAI-compatible endpoints.

Real-world gateways (OpenRouter, custom relays, self-hosted proxies) often
return model lists with no capability metadata. Treating that silence as
"no vision" made ACE refuse to send images to models that can actually see
them, silently downgrading every image to OCR. These tests pin the fallback
chain that fixes it.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-vision-detection-")
os.environ.setdefault("ACE_DATA_DIR", _TEMP_DATA)
os.environ.setdefault("ACE_SECRET_STORE", "memory")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.providers.base import Connection  # noqa: E402
from app.providers.openai_compat import _model_info, _name_looks_vision_capable  # noqa: E402


def _conn(config: dict | None = None) -> Connection:
    return Connection(
        id="c1",
        kind="openai_compat",
        label="Relay",
        base_url="https://example.invalid/v1",
        config=config or {},
    )


class VisionDetectionTests(unittest.TestCase):
    def test_provider_metadata_wins(self):
        info = _model_info(
            _conn(),
            {"id": "m", "architecture": {"input_modalities": ["text", "image"]}},
        )
        self.assertTrue(info.supports_vision)

    def test_no_metadata_means_no_vision_by_default(self):
        info = _model_info(_conn(), {"id": "some-text-model"})
        self.assertFalse(info.supports_vision)

    def test_connection_override_enables_vision(self):
        info = _model_info(_conn({"supports_vision": True}), {"id": "some-text-model"})
        self.assertTrue(info.supports_vision)

    def test_connection_override_false_does_not_force_on(self):
        info = _model_info(_conn({"supports_vision": False}), {"id": "some-text-model"})
        self.assertFalse(info.supports_vision)

    def test_per_model_override_map(self):
        conn = _conn({"vision_models": {"deepseek-v4.1-flash-free": True}})
        self.assertTrue(_model_info(conn, {"id": "deepseek-v4.1-flash-free"}).supports_vision)
        self.assertFalse(_model_info(conn, {"id": "other-model"}).supports_vision)

    def test_deepseek_v4_is_detected_by_name(self):
        """The real case: a relay serving a vision model with no metadata."""
        info = _model_info(_conn(), {"id": "deepseek-v4.1-flash-free"})
        self.assertTrue(info.supports_vision)

    def test_name_heuristic_known_families(self):
        for name in (
            "gpt-4o-mini",
            "claude-3-5-sonnet",
            "gemini-2.0-flash",
            "llava:13b",
            "qwen2.5-vl-7b",
            "pixtral-12b",
            "glm-4v",
            "internvl2",
        ):
            self.assertTrue(_name_looks_vision_capable(name), name)

    def test_name_heuristic_rejects_text_models(self):
        for name in (
            "llama-3.1-70b",
            "deepseek-coder-v2",
            "mistral-7b-instruct",
            "qwen2.5-7b-instruct",
            "codestral",
            "text-embedding-3-large",
        ):
            self.assertFalse(_name_looks_vision_capable(name), name)

    def test_vision_model_with_metadata_still_true(self):
        conn = _conn({"vision_models": {"x": False}})
        info = _model_info(conn, {"id": "x", "architecture": {"input_modalities": ["image"]}})
        self.assertTrue(info.supports_vision)


class ProviderProbeTests(unittest.TestCase):
    def test_provider_exposes_probe_vision(self):
        from app.providers.openai_compat import OpenAICompatibleProvider

        provider = OpenAICompatibleProvider()
        self.assertTrue(callable(getattr(provider, "probe_vision", None)))

    def test_probe_signature_matches_protocol(self):
        import inspect

        from app.providers.base import Provider
        from app.providers.openai_compat import OpenAICompatibleProvider

        protocol_params = list(
            inspect.signature(Provider.probe_vision).parameters
        )
        impl_params = list(
            inspect.signature(OpenAICompatibleProvider.probe_vision).parameters
        )
        self.assertEqual(protocol_params, impl_params)


if __name__ == "__main__":
    unittest.main()
