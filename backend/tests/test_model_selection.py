"""Deterministic tests for model tiers, Auto selection and cost filtering.

Run from the repository root:

    .venv\\Scripts\\python.exe -m unittest discover -s backend\\tests -t backend

These tests never touch the real database, the network or Windows Credential
Manager: they use a throwaway data directory and an in-memory secret store.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-tests-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app import connections, db, secrets, settings as settings_mod  # noqa: E402
from app.providers.base import Connection, ModelInfo, ProviderError  # noqa: E402

LOCAL = Connection(
    id="local", kind="ollama", label="Ollama (local)", base_url="http://127.0.0.1:11434"
)
CLOUD = Connection(
    id="cloud",
    kind="openai_compat",
    label="Cloud",
    base_url="https://api.example.com/v1",
    config={"suggested_models": ["recommended-model"]},
)
FREE_TIER = Connection(
    id="freetier",
    kind="openai_compat",
    label="Free tier",
    base_url="https://free.example.com/v1",
    config={"free_tier": True},
)


def model(name: str, *, free: bool = False, tools: bool = True, size: int = 0, pricing=None):
    details = {"size": size} if size else {}
    return ModelInfo(
        id=name,
        name=name,
        supports_tools=tools,
        free=free,
        pricing=pricing,
        details=details,
    )


class TierTests(unittest.TestCase):
    def test_local_models_are_free(self):
        self.assertEqual(connections._model_tier(LOCAL, model("qwen")), "free")

    def test_provider_reported_free_is_free(self):
        self.assertEqual(connections._model_tier(CLOUD, model("a", free=True)), "free")

    def test_priced_model_is_paid(self):
        pricing = {"input": 0.5, "output": 1.5}
        self.assertEqual(
            connections._model_tier(CLOUD, model("a", pricing=pricing)), "paid"
        )

    def test_free_tier_without_price_is_free(self):
        self.assertEqual(connections._model_tier(FREE_TIER, model("a")), "free")

    def test_free_tier_with_published_price_is_paid(self):
        pricing = {"input": 0.2, "output": 0.6}
        self.assertEqual(
            connections._model_tier(FREE_TIER, model("a", pricing=pricing)), "paid"
        )


class AutoSelectionTests(unittest.TestCase):
    def test_prefers_provider_suggestion(self):
        models = [model("other"), model("recommended-model"), model("third")]
        chosen = connections._choose_auto_model(CLOUD, models, "any")
        self.assertEqual(chosen.id, "recommended-model")

    def test_prefers_tool_capable_model(self):
        models = [model("plain", tools=False), model("tooly", tools=True)]
        chosen = connections._choose_auto_model(CLOUD, models, "any")
        self.assertEqual(chosen.id, "tooly")

    def test_local_picks_smallest_model(self):
        models = [
            model("big", size=8_000_000_000),
            model("small", size=1_000_000_000),
        ]
        chosen = connections._choose_auto_model(LOCAL, models, "any")
        self.assertEqual(chosen.id, "small")

    def test_free_filter_only_returns_free_models(self):
        pricing = {"input": 1.0, "output": 2.0}
        models = [model("paid-one", pricing=pricing), model("free-one", free=True)]
        chosen = connections._choose_auto_model(CLOUD, models, "free")
        self.assertEqual(chosen.id, "free-one")

    def test_paid_filter_only_returns_paid_models(self):
        pricing = {"input": 1.0, "output": 2.0}
        models = [model("free-one", free=True), model("paid-one", pricing=pricing)]
        chosen = connections._choose_auto_model(CLOUD, models, "paid")
        self.assertEqual(chosen.id, "paid-one")

    def test_free_without_free_models_explains_the_fix(self):
        pricing = {"input": 1.0, "output": 2.0}
        with self.assertRaises(ProviderError) as caught:
            connections._choose_auto_model(CLOUD, [model("paid", pricing=pricing)], "free")
        self.assertIn("Paid or Any", str(caught.exception))
        self.assertEqual(caught.exception.code, "no_model")

    def test_paid_without_paid_models_explains_the_fix(self):
        with self.assertRaises(ProviderError) as caught:
            connections._choose_auto_model(LOCAL, [model("local")], "paid")
        self.assertIn("Free or Any", str(caught.exception))

    def test_empty_model_list_is_reported(self):
        with self.assertRaises(ProviderError) as caught:
            connections._choose_auto_model(CLOUD, [], "any")
        self.assertEqual(caught.exception.code, "no_models")


class ResolveModelTests(unittest.TestCase):
    def setUp(self):
        self._real_fetch = connections._fetch_models
        self._real_get = connections._get_conn
        self._real_key = secrets.get_connection_key
        self._real_provider = connections.registry.get
        db.init_db()
        settings_mod.update_settings({"default_model_cost": "any"})
        secrets.get_connection_key = lambda _cid: None  # type: ignore[assignment]
        connections.registry.get = lambda _kind: object()  # type: ignore[assignment]

    def tearDown(self):
        connections._fetch_models = self._real_fetch  # type: ignore[assignment]
        connections._get_conn = self._real_get  # type: ignore[assignment]
        secrets.get_connection_key = self._real_key  # type: ignore[assignment]
        connections.registry.get = self._real_provider  # type: ignore[assignment]

    def _stub(self, conn: Connection, models: list[ModelInfo]):
        connections._get_conn = lambda _cid: conn  # type: ignore[assignment]

        async def fake_fetch(_connection, refresh=False):
            return models

        connections._fetch_models = fake_fetch  # type: ignore[assignment]

    def test_explicit_model_wins_over_cost(self):
        pricing = {"input": 1.0, "output": 2.0}
        self._stub(CLOUD, [model("free-one", free=True), model("paid-one", pricing=pricing)])
        resolved = _run(connections.resolve_model("cloud", "paid-one", cost="free"))
        self.assertEqual(resolved.model, "paid-one")

    def test_cost_free_ignores_saved_connection_default(self):
        cloud = Connection(
            id="cloud",
            kind="openai_compat",
            label="Cloud",
            base_url="https://api.example.com/v1",
            default_model="paid-default",
            config={},
        )
        pricing = {"input": 1.0, "output": 2.0}
        self._stub(
            cloud,
            [model("paid-default", pricing=pricing), model("free-one", free=True)],
        )
        resolved = _run(connections.resolve_model("cloud", "", cost="free"))
        self.assertEqual(resolved.model, "free-one")

    def test_saved_default_is_used_without_a_cost(self):
        cloud = Connection(
            id="cloud",
            kind="openai_compat",
            label="Cloud",
            base_url="https://api.example.com/v1",
            default_model="paid-default",
            config={},
        )
        pricing = {"input": 1.0, "output": 2.0}
        self._stub(cloud, [model("paid-default", pricing=pricing), model("free-one", free=True)])
        resolved = _run(connections.resolve_model("cloud", ""))
        self.assertEqual(resolved.model, "paid-default")

    def test_settings_cost_is_the_fallback(self):
        settings_mod.update_settings({"default_model_cost": "free"})
        pricing = {"input": 1.0, "output": 2.0}
        self._stub(CLOUD, [model("paid-one", pricing=pricing), model("free-one", free=True)])
        resolved = _run(connections.resolve_model("cloud", ""))
        self.assertEqual(resolved.model, "free-one")

    def test_invalid_cost_falls_back_to_any(self):
        self._stub(CLOUD, [model("only")])
        resolved = _run(connections.resolve_model("cloud", "", cost="bogus"))
        self.assertEqual(resolved.model, "only")


class SettingsValidationTests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_default_cost_is_any(self):
        self.assertEqual(settings_mod.get_settings()["default_model_cost"], "any")

    def test_invalid_cost_is_rejected(self):
        with self.assertRaises(ValueError):
            settings_mod.update_settings({"default_model_cost": "cheap"})

    def test_each_valid_cost_is_accepted(self):
        for value in settings_mod.MODEL_COSTS:
            saved = settings_mod.update_settings({"default_model_cost": value})
            self.assertEqual(saved["default_model_cost"], value)

    def test_corrupt_stored_cost_is_repaired(self):
        db.set_setting("app", {"default_model_cost": "nonsense"})
        self.assertEqual(settings_mod.get_settings()["default_model_cost"], "any")


def _run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
