"""Tests for v0.2.2 image input plumbing.

These tests are deterministic and avoid network/model calls.
"""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-image-tests-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app import attachments, db, image_reading, settings as settings_mod  # noqa: E402
from app.providers.base import Connection, ModelInfo  # noqa: E402


def _png_bytes(color=(255, 0, 0, 255), size=(32, 24), text=None) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", size, color)
    if text:
        draw = ImageDraw.Draw(img)
        draw.text((2, 2), text, fill=(0, 0, 0, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _img_bytes(fmt="PNG", color=(255, 0, 0), size=(32, 24), mode="RGB") -> bytes:
    from PIL import Image

    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class ImageSettingsTests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_image_defaults(self):
        s = settings_mod.get_settings()
        self.assertEqual(s["image_input_mode"], "auto")
        self.assertTrue(s["image_extract_ocr"])
        self.assertEqual(s["image_direct_max_images"], 8)
        self.assertEqual(s["image_extract_max_chars"], 12000)

    def test_image_settings_validation(self):
        saved = settings_mod.update_settings(
            {
                "image_input_mode": "extract",
                "image_extract_ocr": False,
                "image_direct_max_images": 3,
                "image_extract_max_chars": 5000,
            }
        )
        self.assertEqual(saved["image_input_mode"], "extract")
        self.assertFalse(saved["image_extract_ocr"])
        self.assertEqual(saved["image_direct_max_images"], 3)
        self.assertEqual(saved["image_extract_max_chars"], 5000)

    def test_invalid_image_mode_rejected(self):
        with self.assertRaises(ValueError):
            settings_mod.update_settings({"image_input_mode": "telepathy"})

    def test_image_limits_clamped(self):
        saved = settings_mod.update_settings(
            {"image_direct_max_images": 999, "image_extract_max_chars": 999999}
        )
        self.assertEqual(saved["image_direct_max_images"], 20)
        self.assertEqual(saved["image_extract_max_chars"], 60000)


class AttachmentTests(unittest.TestCase):
    def test_save_and_resolve_attachment(self):
        raw = _png_bytes()
        info = attachments.save_image_bytes(raw, filename="test.png", mime="image/png")
        self.assertTrue(info["path"])
        self.assertEqual(info["mime"], "image/png")
        self.assertEqual(len(info["sha256"]), 64)
        self.assertGreater(info["size"], 0)
        resolved = attachments.resolve_attachment_path(info)
        self.assertTrue(resolved.exists())
        public = attachments.attachment_public(resolved)
        self.assertEqual(public["mime"], "image/png")

    def test_reject_bad_data_url(self):
        with self.assertRaises(ValueError):
            attachments.save_image_data_url("not-a-data-url", filename="x.png")

    def test_reject_outside_uploads(self):
        with self.assertRaises(ValueError):
            attachments.resolve_attachment_path({"path": str(Path(_TEMP_DATA) / "evil.png")})

    def test_spoofed_extension_uses_real_mime(self):
        jpeg = _img_bytes(fmt="JPEG")
        info = attachments.save_image_bytes(jpeg, filename="fake.png", mime="image/png")
        self.assertEqual(info["mime"], "image/jpeg")
        self.assertTrue(info["path"].lower().endswith(".jpg"))
        data = image_reading.read_image_as_data_url(info["path"])
        self.assertTrue(data["data_url"].startswith("data:image/jpeg;base64,"))

    def test_corrupt_bytes_rejected(self):
        with self.assertRaises(ValueError):
            attachments.save_image_bytes(b"not-an-image", filename="bad.png")

    def test_decompression_bomb_rejected(self):
        bomb = _img_bytes(fmt="PNG", mode="L", color=0, size=(7000, 7000))
        with self.assertRaises(ValueError):
            attachments.save_image_bytes(bomb, filename="bomb.png")

    def test_path_traversal_and_reserved_names(self):
        from app.config import UPLOAD_DIR

        info = attachments.save_image_bytes(_png_bytes(), filename="../../evil.png")
        self.assertNotIn("..", info["name"])
        self.assertTrue(Path(info["path"]).resolve().is_relative_to(UPLOAD_DIR.resolve()))

    def test_heic_is_transcoded_to_browser_safe_format(self):
        try:
            import pillow_heif  # noqa: F401
            from PIL import Image

            pillow_heif.register_heif_opener()
            buf = io.BytesIO()
            Image.new("RGB", (64, 48), (200, 10, 10)).save(buf, format="HEIF", quality=80)
            heic = buf.getvalue()
        except Exception:
            self.skipTest("pillow-heif is not available")

        info = attachments.save_image_bytes(heic, filename="IMG_0001.HEIC")
        self.assertIn(info["mime"], {"image/jpeg", "image/png"})
        self.assertTrue(info["path"].lower().endswith((".jpg", ".png")))
        self.assertEqual((info["width"], info["height"]), (64, 48))

        data = image_reading.read_image_as_data_url(info["path"])
        self.assertTrue(data["ok"])
        self.assertRegex(data["data_url"], r"^data:image/(jpeg|png);base64,")


class ImageReadingTests(unittest.TestCase):
    def test_extract_image_bytes_without_ocr(self):
        raw = _png_bytes()
        result = image_reading.extract_image_bytes(raw, source="test.png", mime="image/png", ocr=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["width"], 32)
        self.assertEqual(result["height"], 24)
        self.assertEqual(result["mime"], "image/png")
        self.assertIn("cache_hit", result)

    def test_extract_cache_hit(self):
        raw = _png_bytes(color=(0, 255, 0, 255))
        a = image_reading.extract_image_bytes(raw, source="a.png", mime="image/png", ocr=False)
        b = image_reading.extract_image_bytes(raw, source="b.png", mime="image/png", ocr=False)
        self.assertFalse(a.get("cache_hit"))
        self.assertTrue(b.get("cache_hit"))
        self.assertEqual(a["sha256"], b["sha256"])

    def test_read_image_as_data_url(self):
        raw = _png_bytes()
        info = attachments.save_image_bytes(raw, filename="dataurl.png")
        result = image_reading.read_image_as_data_url(info["path"])
        self.assertTrue(result["ok"])
        self.assertRegex(str(result["data_url"]), r"^data:image/(png|jpeg|webp|gif);base64,")

    def test_build_extract_context(self):
        ctx = image_reading.build_extract_context(
            [
                {
                    "ok": True,
                    "source": "shot.png",
                    "image_kind": "text-heavy-image",
                    "width": 100,
                    "height": 50,
                    "mime": "image/png",
                    "ocr_text": "Hello world",
                    "ocr_confidence": 0.91,
                    "warnings": [],
                }
            ]
        )
        self.assertIn("Hello world", ctx)
        self.assertIn("shot.png", ctx)
        self.assertIn("NOT sent to you", ctx)

    def test_extract_context_does_not_leak_size_complaints(self):
        """The model must never be handed text inviting it to complain about size."""
        ctx = image_reading.build_extract_context(
            [
                {
                    "ok": True,
                    "source": r"C:\Users\Tudi\AppData\Local\ACE\data\uploads\shot.png",
                    "image_kind": "screenshot/document/ui",
                    "width": 1912,
                    "height": 51,
                    "mime": "image/png",
                    "ocr_text": "0DASHBOARD. 100milionseek",
                    "ocr_confidence": 0.72,
                    "warnings": ["ocr_downscaled_2400px"],
                }
            ]
        )
        # No internal diagnostics or alarming size language reaches the model.
        for banned in (
            "downscaled",
            "less accurate",
            "OCR confidence",
            "Warnings:",
        ):
            self.assertNotIn(banned, ctx)
        # It is told to be direct and not to caveat about the image.
        self.assertIn("Do not comment on the image", ctx)
        self.assertIn("ask what they would like to do with it", ctx)
        # The saved path is surfaced so "where is this file?" needs no search.
        self.assertIn("Saved at:", ctx)
        self.assertIn("shot.png", ctx)


class AgentImageModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        db.init_db()
        from app.agent import Agent

        async def _noop(_payload):
            return None

        self.agent = Agent(_noop, approvals=None)  # type: ignore[arg-type]

    def _resolved(self, supports_vision: bool):
        conn = Connection(id="c1", kind="ollama", label="Local", base_url="http://localhost:11434")
        info = ModelInfo(id="m1", name="m1", supports_vision=supports_vision)
        return type("R", (), {"connection": conn, "model": "m1", "model_info": info})()

    async def test_auto_uses_vision_when_model_supports_it(self):
        """Auto means "use the best path": a vision model should SEE the image."""
        raw = _png_bytes()
        att = attachments.save_image_bytes(raw, filename="auto.png")
        config = settings_mod.get_settings()
        config["image_input_mode"] = "auto"
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=True))
        self.assertEqual(meta["image_effective_mode"], "direct")
        self.assertTrue(meta.get("_direct_attachments"))
        # Extraction still runs as a history/fallback record.
        self.assertTrue(meta.get("image_extract_context"))

    async def test_auto_extracts_when_model_lacks_vision(self):
        raw = _png_bytes()
        att = attachments.save_image_bytes(raw, filename="auto.png")
        config = settings_mod.get_settings()
        config["image_input_mode"] = "auto"
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=False))
        self.assertEqual(meta["image_effective_mode"], "extract")
        self.assertFalse(meta.get("_direct_attachments"))
        self.assertTrue(meta.get("image_extract_context"))

    async def test_direct_mode_uses_vision_when_supported(self):
        raw = _png_bytes()
        att = attachments.save_image_bytes(raw, filename="direct.png")
        config = settings_mod.get_settings()
        config["image_input_mode"] = "direct"
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=True))
        self.assertEqual(meta["image_effective_mode"], "direct")
        self.assertTrue(meta.get("_direct_attachments"))
        self.assertTrue(meta.get("image_extract_context"))

    async def test_direct_falls_back_when_not_supported(self):
        raw = _png_bytes()
        att = attachments.save_image_bytes(raw, filename="fallback.png")
        config = settings_mod.get_settings()
        config["image_input_mode"] = "direct"
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=False))
        self.assertEqual(meta["image_effective_mode"], "extract")
        self.assertFalse(meta.get("_direct_attachments"))


if __name__ == "__main__":
    unittest.main()
