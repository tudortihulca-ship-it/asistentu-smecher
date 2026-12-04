"""Per-message image mode: explicit Direct must never be silently downgraded.

Behaviour requested by the user: if they explicitly choose to send an image to a
model, and that model cannot see, ACE must stop and say so — not quietly switch
to OCR and answer anyway.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-image-override-")
os.environ.setdefault("ACE_DATA_DIR", _TEMP_DATA)
os.environ.setdefault("ACE_SECRET_STORE", "memory")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import attachments, image_reading, settings as settings_mod  # noqa: E402
from app.agent import Agent  # noqa: E402
from app.permissions import ApprovalManager  # noqa: E402


def _png_bytes() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (20, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _resolved(supports_vision: bool):
    conn = type("C", (), {"id": "c1", "kind": "openai_compat", "label": "T"})()

    info = type(
        "Info",
        (),
        {"id": "m1", "supports_vision": supports_vision, "supports_tools": True},
    )()
    return type("R", (), {"connection": conn, "model": "m1", "model_info": info})()


class ImageOverrideTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []

        async def emit(payload):
            self.events.append(payload)

        self.agent = Agent(emit, ApprovalManager())
        self.att = attachments.save_image_bytes(_png_bytes(), filename="shot.png")

    def _config(self, saved_mode: str):
        config = dict(settings_mod.get_settings())
        config["image_input_mode"] = saved_mode
        return config

    async def test_override_direct_beats_saved_extract(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("extract"),
            _resolved(supports_vision=True),
            override_mode="direct",
        )
        self.assertEqual(meta["image_effective_mode"], "direct")
        self.assertTrue(meta.get("_direct_attachments"))

    async def test_override_extract_beats_saved_direct(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("direct"),
            _resolved(supports_vision=True),
            override_mode="extract",
        )
        self.assertEqual(meta["image_effective_mode"], "extract")
        self.assertFalse(meta.get("_direct_attachments"))

    async def test_override_auto_resolves_by_capability(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("extract"),
            _resolved(supports_vision=True),
            override_mode="auto",
        )
        self.assertEqual(meta["image_effective_mode"], "direct")

    async def test_explicit_direct_on_blind_model_refuses_and_explains(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("auto"),
            _resolved(supports_vision=False),
            override_mode="direct",
        )
        # Nothing prepared: the user asked for something ACE would not do.
        self.assertEqual(meta, {})
        errors = [e for e in self.events if e.get("type") == "error"]
        self.assertEqual(len(errors), 1, f"expected one error, got {self.events}")
        self.assertEqual(errors[0]["code"], "vision_unsupported")
        # The message must be actionable, not a bare failure.
        self.assertIn("vision", errors[0]["hint"].lower())
        self.assertIn("image was not sent", errors[0]["error"].lower())

    async def test_saved_direct_on_blind_model_downgrades_with_notice(self):
        """A stored setting may degrade, but it must say so."""
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("direct"),
            _resolved(supports_vision=False),
            override_mode="",
        )
        self.assertEqual(meta["image_effective_mode"], "extract")
        self.assertTrue(meta.get("image_downgraded"))
        self.assertIn("not marked as vision-capable", meta["image_downgrade_reason"])
        # The downgrade still produces a usable answer.
        self.assertTrue(meta.get("image_extract_context"))

    async def test_no_downgrade_notice_when_direct_actually_used(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("direct"),
            _resolved(supports_vision=True),
            override_mode=None or "",
        )
        self.assertEqual(meta["image_effective_mode"], "direct")
        self.assertFalse(meta.get("image_downgraded"))

    async def test_bogus_override_is_ignored(self):
        meta = await self.agent._prepare_attachments(
            [self.att],
            self._config("extract"),
            _resolved(supports_vision=True),
            override_mode="banana",
        )
        self.assertEqual(meta["image_effective_mode"], "extract")


if __name__ == "__main__":
    unittest.main()
