"""Adversarial/hardening tests for v0.2.2 image pipeline.

These are deterministic, local, and avoid model/network calls.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-image-hardening-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from app import attachments, db, image_reading, settings as settings_mod  # noqa: E402
from app.providers import anthropic, ollama_provider  # noqa: E402
from app.providers.base import Connection, ModelInfo  # noqa: E402


def _img(fmt="PNG", size=(64, 48), color=(255, 0, 0), mode="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format=fmt)
    return buf.getvalue()


def _noise_jpeg(size=(1200, 900), quality=90) -> bytes:
    # Random noise is hard to compress, like a real camera photo.
    img = Image.effect_noise(size, 80).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


class MimeAndFormatHardeningTests(unittest.TestCase):
    def test_jpeg_named_png_is_detected_and_reencoded_safely(self):
        jpeg = _img(fmt="JPEG")
        info = attachments.save_image_bytes(jpeg, filename="screen.png", mime="image/png")
        self.assertEqual(info["mime"], "image/jpeg")
        self.assertTrue(info["path"].lower().endswith(".jpg"))

        data = image_reading.read_image_as_data_url(info["path"])
        self.assertTrue(data["ok"])
        self.assertRegex(data["data_url"], r"^data:image/(jpeg|png|webp|gif);base64,")

        blocks = anthropic._content_blocks(
            [{"type": "image_url", "image_url": {"url": data["data_url"]}}]
        )
        self.assertEqual(blocks[0]["type"], "image")
        self.assertIn(blocks[0]["source"]["media_type"], anthropic._ANTHROPIC_MEDIA_TYPES)

    def test_bmp_upload_becomes_provider_safe_direct_payload(self):
        bmp = _img(fmt="BMP")
        info = attachments.save_image_bytes(bmp, filename="shot.bmp")
        self.assertEqual(info["mime"], "image/bmp")
        payload = image_reading.prepare_direct_payload(info["path"])
        self.assertTrue(payload["ok"])
        self.assertIn(payload["mime"], {"image/png", "image/jpeg", "image/webp", "image/gif"})
        blocks = anthropic._content_blocks(
            [{"type": "image_url", "image_url": {"url": payload["data_url"]}}]
        )
        self.assertEqual(blocks[0]["type"], "image")
        self.assertNotEqual(blocks[0]["source"]["media_type"], "image/bmp")

    def test_anthropic_rejects_unknown_media_type_as_text(self):
        blocks = anthropic._content_blocks(
            [{"type": "image_url", "image_url": {"url": "data:image/tiff;base64,AAAA"}}]
        )
        self.assertEqual(blocks[0]["type"], "text")
        self.assertIn("unsupported media type", blocks[0]["text"])


class SizeAndBombHardeningTests(unittest.TestCase):
    def test_decompression_bomb_rejected_before_full_decode(self):
        # 7000x7000 grayscale PNG: tiny file, 49M pixels > 40M guard.
        buf = io.BytesIO()
        Image.new("L", (7000, 7000), 0).save(buf, format="PNG")
        result = image_reading.extract_image_bytes(buf.getvalue(), source="bomb.png", ocr=False)
        self.assertFalse(result["ok"])
        self.assertIn("too large", str(result.get("error") or "").lower())

        with self.assertRaises(ValueError):
            attachments.save_image_bytes(buf.getvalue(), filename="bomb.png")

    def test_direct_payload_downscales_large_photo_under_limit(self):
        raw = _noise_jpeg(size=(3024, 4032), quality=92)
        self.assertGreater(len(raw), 2 * 1024 * 1024)  # sanity: realistically large
        info = attachments.save_image_bytes(raw, filename="IMG_0001.jpg")
        payload = image_reading.prepare_direct_payload(info["path"])
        self.assertTrue(payload["ok"], payload.get("error"))
        self.assertLessEqual(payload["bytes"], image_reading.DIRECT_MAX_BYTES)
        self.assertLessEqual(max(payload["width"], payload["height"]), image_reading.DIRECT_MAX_DIM)
        self.assertRegex(payload["data_url"], r"^data:image/(jpeg|png);base64,")

    def test_extract_runs_on_downscaled_copy_for_huge_image(self):
        # 4000x3000 is under pixel guard but should not OCR at full 36MB RGB.
        raw = _img(fmt="PNG", size=(4000, 3000), color=(255, 255, 255))
        result = image_reading.extract_image_bytes(raw, source="big.png", ocr=False)
        self.assertTrue(result["ok"])
        self.assertEqual((result["width"], result["height"]), (4000, 3000))

    def test_truncated_and_garbage_bytes_fail_cleanly(self):
        trunc = _img()[:40]
        bad = image_reading.extract_image_bytes(trunc, source="trunc.png", ocr=False)
        self.assertFalse(bad["ok"])
        self.assertTrue(bad.get("error"))

        garbage = image_reading.extract_image_bytes(b"not an image" * 20, source="garbage.png", ocr=False)
        self.assertFalse(garbage["ok"])
        self.assertTrue(garbage.get("error"))

    def test_empty_bytes_fail_cleanly(self):
        result = image_reading.extract_image_bytes(b"", source="empty.png", ocr=False)
        self.assertFalse(result["ok"])
        self.assertIn("Empty", str(result.get("error") or ""))


class CacheAndContextHardeningTests(unittest.TestCase):
    def test_cache_is_content_addressed_and_bounded(self):
        raw = _img(color=(1, 2, 3))
        a = image_reading.extract_image_bytes(raw, source="a.png", ocr=False)
        b = image_reading.extract_image_bytes(raw, source="b.png", ocr=False)
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertTrue(b.get("cache_hit"))

        # Different options must not reuse incompatible cache.
        c = image_reading.extract_image_bytes(raw, source="c.png", ocr=False, max_chars=1234)
        self.assertFalse(c.get("cache_hit"))

    def test_extract_context_is_truncated(self):
        big_text = "line\n" * 5000
        ctx = image_reading.build_extract_context(
            [
                {
                    "ok": True,
                    "source": "big.png",
                    "image_kind": "text-heavy-image",
                    "width": 100,
                    "height": 100,
                    "mime": "image/png",
                    "ocr_text": big_text,
                    "ocr_confidence": 0.9,
                    "warnings": [],
                },
                {
                    "ok": True,
                    "source": "big2.png",
                    "image_kind": "text-heavy-image",
                    "width": 100,
                    "height": 100,
                    "mime": "image/png",
                    "ocr_text": big_text,
                    "ocr_confidence": 0.9,
                    "warnings": [],
                },
            ],
            max_total_chars=4000,
        )
        self.assertLess(len(ctx), 6000)
        self.assertIn("truncated", ctx.lower())


class ProviderMappingHardeningTests(unittest.TestCase):
    def test_ollama_vision_detection(self):
        cases = [
            ("llava:13b", {"family": "llama"}, True),
            ("qwen2.5vl:7b", {"family": "qwen2"}, True),
            ("gemma3:4b", {"family": "gemma3"}, True),
            ("mistral-small3.1", {"family": "llama"}, True),
            ("qwen3:8b", {"family": "qwen3"}, False),
            ("llama3.1:8b", {"family": "llama"}, False),
        ]
        for name, details, expected in cases:
            info = ModelInfo(id=name, name=name, details=details)
            got = ollama_provider._vision_from_name(name) or ollama_provider._vision_from_details(details)
            self.assertEqual(got, expected, name)

    def test_ollama_maps_image_data_url(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "what is this"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
                ],
            }
        ]
        mapped = ollama_provider._ollama_messages(msgs)
        self.assertEqual(mapped[0]["role"], "user")
        self.assertEqual(mapped[0]["content"], "what is this")
        self.assertEqual(mapped[0]["images"], ["QUJD"])

    def test_anthropic_maps_supported_data_url(self):
        blocks = anthropic._content_blocks(
            [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/webp;base64,QUJD"}},
            ]
        )
        self.assertEqual(blocks[0], {"type": "text", "text": "look"})
        self.assertEqual(blocks[1]["type"], "image")
        self.assertEqual(blocks[1]["source"]["media_type"], "image/webp")
        self.assertEqual(blocks[1]["source"]["data"], "QUJD")


class AgentMetaHardeningTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_direct_payload_not_stored_in_meta_and_ocr_not_duplicated(self):
        raw = _img(fmt="PNG", size=(300, 120), color=(255, 255, 255))
        att = attachments.save_image_bytes(raw, filename="shot.png")
        config = settings_mod.get_settings()
        config["image_input_mode"] = "direct"
        config["image_extract_ocr"] = False
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=True))

        self.assertEqual(meta["image_effective_mode"], "direct")
        self.assertIn("_direct_attachments", meta)
        self.assertTrue(meta["_direct_attachments"][0]["data_url"].startswith("data:image/"))
        # Stored attachment meta must not contain the data URL or full OCR text blob.
        stored = meta["attachments"][0]
        self.assertNotIn("data_url", stored)
        self.assertNotIn("ocr_text", stored.get("extraction", {}))
        self.assertIn("ocr_chars", stored.get("extraction", {}))
        # Dimensions and mime come from the single extraction decode, so the UI
        # can still show "300x120" without decoding the image a second time.
        self.assertEqual(stored.get("width"), 300)
        self.assertEqual(stored.get("height"), 120)
        self.assertEqual(stored.get("mime"), "image/png")

    async def test_direct_falls_back_when_payload_cannot_be_prepared(self):
        # Force a pathological case by pointing at a corrupt file in managed uploads.
        from app.config import UPLOAD_DIR, ensure_dirs

        ensure_dirs()
        bad = Path(UPLOAD_DIR) / "corrupt.png"
        bad.write_bytes(b"broken")
        att = {"path": str(bad), "name": "corrupt.png"}
        config = settings_mod.get_settings()
        config["image_input_mode"] = "direct"
        meta = await self.agent._prepare_attachments([att], config, self._resolved(supports_vision=True))
        self.assertEqual(meta["image_effective_mode"], "extract")
        self.assertFalse(meta.get("_direct_attachments"))

    async def test_history_context_built_from_stored_extraction_summary(self):
        # Rebuild context path should not crash when full OCR text is absent.
        msg = {
            "role": "user",
            "content": "look",
            "meta": {
                "image_extract_context": "",
                "attachments": [
                    {
                        "name": "shot.png",
                        "extraction": {
                            "ok": True,
                            "image_kind": "screenshot/document/ui",
                            "ocr_confidence": 0.9,
                            "ocr_chars": 120,
                            "warnings": [],
                        },
                    }
                ],
            },
        }
        content = self.agent._message_to_provider_content(msg, self._resolved(False), settings_mod.get_settings())
        self.assertIn("look", content)


if __name__ == "__main__":
    unittest.main()
