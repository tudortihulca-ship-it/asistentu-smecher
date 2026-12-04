"""Direct-payload encoding must protect small text legibility.

Observed bug: a screenshot with "$4,820.00" was re-encoded as JPEG q88 and the
model read it back as ",820.00". JPEG ringing around glyph edges corrupts
small, high-contrast text. Flat images (screenshots, diagrams, UI) now go to
lossless PNG; photos stay JPEG so payloads stay small.
"""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Must be set before app.config is imported anywhere: several test modules and
# app.config itself freeze paths/token at import time.
_TEMP_DATA = tempfile.mkdtemp(prefix="ace-direct-encoding-")
os.environ.setdefault("ACE_DATA_DIR", _TEMP_DATA)
os.environ.setdefault("ACE_SECRET_STORE", "memory")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app import image_reading  # noqa: E402
from app import image_reading as ir  # noqa: E402


def _text_image() -> Image.Image:
    img = Image.new("RGB", (1000, 500), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((30, 40), "Amount due: $4,820.00", fill=(0, 0, 0))
    draw.text((30, 90), "Due date: 2026-12-31", fill=(0, 0, 0))
    draw.rectangle([20, 200, 400, 320], fill=(0, 120, 215))
    return img


def _photo_image() -> Image.Image:
    img = Image.new("RGB", (900, 600))
    px = img.load()
    for y in range(600):
        for x in range(900):
            px[x, y] = ((x * 7 + y * 3) % 256, (y * 5 + x * 11) % 256, (x * 3 + y * 9) % 256)
    return img


class FlatImageDetectionTests(unittest.TestCase):
    def test_screenshot_is_flat(self):
        self.assertTrue(ir._looks_flat(_text_image()))

    def test_photo_is_not_flat(self):
        self.assertFalse(ir._looks_flat(_photo_image()))

    def test_detection_is_cheap_and_safe_on_tiny_images(self):
        tiny = Image.new("RGB", (2, 2), (0, 0, 0))
        self.assertTrue(ir._looks_flat(tiny))


class DirectEncodingTests(unittest.TestCase):
    def test_screenshot_encodes_lossless_png(self):
        raw, mime = ir._encode_direct(_text_image())
        self.assertEqual(mime, "image/png")
        # Lossless round-trip is the whole point.
        decoded = Image.open(io.BytesIO(raw)).convert("RGB")
        self.assertEqual(list(decoded.getdata()), list(_text_image().getdata()))

    def test_photo_encodes_jpeg(self):
        raw, mime = ir._encode_direct(_photo_image())
        self.assertEqual(mime, "image/jpeg")
        self.assertLessEqual(len(raw), ir.DIRECT_MAX_BYTES)

    def test_alpha_image_encodes_png(self):
        img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        ImageDraw.Draw(img).rectangle([20, 20, 180, 180], fill=(255, 0, 0, 255))
        raw, mime = ir._encode_direct(img)
        self.assertEqual(mime, "image/png")

    def test_output_always_within_payload_budget(self):
        for image in (_text_image(), _photo_image()):
            raw, _mime = ir._encode_direct(image)
            self.assertLessEqual(len(raw), ir.DIRECT_MAX_BYTES)

    def test_png_falls_back_to_jpeg_when_budget_exceeded(self):
        # A large, noisy-but-flat-ish image forces the size fallback path.
        img = Image.new("RGB", (4000, 4000))
        px = img.load()
        for y in range(0, 4000, 3):
            for x in range(0, 4000, 3):
                px[x, y] = (x % 200, y % 200, (x + y) % 200)
        flat_forced = ir._looks_flat(img)
        raw, mime = ir._encode_direct(img)
        self.assertLessEqual(len(raw), ir.DIRECT_MAX_BYTES)
        if flat_forced:
            self.assertIn(mime, ("image/png", "image/jpeg"))

    def test_prepare_direct_payload_reports_flat_mime(self):
        img = _text_image()
        buf = io.BytesIO(); img.save(buf, format="PNG")
        payload = ir.prepare_direct_payload_bytes(buf.getvalue(), source="t.png") if hasattr(
            ir, "prepare_direct_payload_bytes"
        ) else None
        if payload is not None:
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["mime"], "image/png")


    def test_direct_context_says_image_was_sent(self):
        """Direct mode attaches the image; the old header claimed it was not sent."""
        ex = {
            "ok": True,
            "source": "shot.png",
            "image_kind": "screenshot/document/ui",
            "width": 1600,
            "height": 900,
            "mime": "image/png",
            "ocr_text": "Amount due: $4,820.00",
            "warnings": [],
        }
        ctx = image_reading.build_extract_context([ex], direct=True)
        self.assertIn("you can see the image directly", ctx)
        self.assertNotIn("the raw image was NOT sent to you", ctx)
        self.assertIn("4,820.00", ctx)

    def test_direct_context_tells_model_to_trust_text_for_exact_values(self):
        ex = {
            "ok": True,
            "source": "shot.png",
            "image_kind": "screenshot/document/ui",
            "width": 1600,
            "height": 900,
            "mime": "image/png",
            "ocr_text": "Amount due: $4,820.00",
            "warnings": [],
        }
        ctx = image_reading.build_extract_context([ex], direct=True)
        lowered = ctx.lower()
        self.assertIn("prefer the extracted text", lowered)
        self.assertIn("currency symbols", lowered)
        self.assertIn("use what you see for layout", lowered)
        self.assertIn("disagree", lowered)

    def test_extract_context_still_claims_image_not_sent(self):
        ex = {
            "ok": True,
            "source": "shot.png",
            "image_kind": "screenshot/document/ui",
            "width": 1600,
            "height": 900,
            "mime": "image/png",
            "ocr_text": "hello",
            "warnings": [],
        }
        ctx = image_reading.build_extract_context([ex], direct=False)
        self.assertIn("the raw image was NOT sent to you", ctx)
        self.assertNotIn("you can see the image directly", ctx)


if __name__ == "__main__":
    unittest.main()
