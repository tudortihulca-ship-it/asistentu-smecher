"""Reading order must follow the page layout, not OCR detection order.

Reported bug: a two-column French worksheet came back with sentences matched to
the wrong exercise numbers, so the model "copied wrong sentences". OCR returns
detections in the order the detector happened to emit them; on a two-column page
that interleaves the columns, and the model then pairs a question with the
answer printed beside it instead of the one beneath it.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TEMP_DATA = tempfile.mkdtemp(prefix="ace-reading-order-")
os.environ["ACE_DATA_DIR"] = _TEMP_DATA
os.environ["ACE_WORKSPACE_DIR"] = str(Path(_TEMP_DATA) / "workspace")
os.environ["ACE_SECRET_STORE"] = "memory"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import image_reading  # noqa: E402


def _box(x0, y0, x1, y1, text, score=0.95):
    """rapidocr-shaped detection: [quad, text, score]."""
    quad = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    return [quad, text, score]


class ReadingOrderTests(unittest.TestCase):
    def test_two_column_page_reads_left_column_first(self):
        # Left column: Exercice 3 with three questions. Right: Exercice 6.
        detections = [
            # Emitted in a deliberately scrambled order, as the detector does.
            _box(500, 30, 700, 50, "Exercice 6"),
            _box(30, 30, 200, 50, "Exercice 3"),
            _box(500, 60, 780, 80, "1. Il finis l'exercice aux maths."),
            _box(30, 60, 400, 80, "1. Vous (finir) les lecons."),
            _box(500, 90, 780, 110, "2. Vous choisissons le plumier."),
            _box(30, 90, 400, 110, "2. Maman (blanchir) le linge."),
            _box(500, 120, 780, 140, "3. Elle blanchissent le linge."),
            _box(30, 120, 400, 140, "3. (grandir) assez vite."),
        ]
        text = image_reading.order_ocr_text(detections, page_width=900)
        lines = [line for line in text.splitlines() if line.strip()]

        self.assertEqual(lines[0], "Exercice 3")
        self.assertIn("1. Vous (finir) les lecons.", lines[1])
        self.assertIn("2. Maman (blanchir) le linge.", lines[2])
        # The right column must come after the whole left column.
        right_start = next(i for i, line in enumerate(lines) if "Exercice 6" in line)
        self.assertGreater(right_start, 3)
        # Crucially, no left-column question may be glued to a right-column answer.
        for line in lines:
            self.assertFalse(
                "les lecons" in line and "finis l'exercice" in line,
                f"columns were interleaved: {line!r}",
            )

    def test_single_column_page_keeps_natural_order(self):
        detections = [
            _box(30, 200, 400, 220, "third line"),
            _box(30, 30, 400, 50, "first line"),
            _box(30, 100, 400, 120, "second line"),
        ]
        text = image_reading.order_ocr_text(detections, page_width=900)
        self.assertEqual(
            text.splitlines(), ["first line", "second line", "third line"]
        )

    def test_wrapped_word_stays_between_its_own_lines(self):
        # Real geometry from the reported worksheet. A wrapped word's box is
        # short, while the lines around it are tall, so a tolerance scaled by
        # the *taller* box merges it into the wrong sentence. It must stay its
        # own line, positioned between the line it continues and the next one.
        detections = [
            _box(100, 659, 700, 690, "6. La neige (blanchir) la terre et les toits des"),
            _box(130, 694, 250, 717, "maisons."),
            _box(100, 708, 700, 747, "7. Je (grandir) chaque annee de quelques"),
        ]
        text = image_reading.order_ocr_text(detections, page_width=900)
        lines = [line for line in text.splitlines() if line.strip()]

        self.assertEqual(len(lines), 3, lines)
        self.assertIn("toits des", lines[0])
        self.assertEqual(lines[1], "maisons.")
        self.assertIn("chaque annee", lines[2])
        # And it must never be absorbed into the following sentence.
        self.assertNotIn("maisons", lines[2])
        self.assertNotIn("maisons", lines[0])

    def test_empty_and_malformed_input_is_safe(self):
        self.assertEqual(image_reading.order_ocr_text([], 900), "")
        self.assertEqual(image_reading.order_ocr_text(None, 900), "")
        self.assertEqual(image_reading.order_ocr_text([["bad"], [None]], 900), "")

    def test_left_to_right_within_a_line(self):
        detections = [
            _box(400, 50, 500, 70, "second"),
            _box(30, 50, 200, 70, "first"),
        ]
        text = image_reading.order_ocr_text(detections, page_width=900)
        self.assertEqual(text, "first second")


class OcrUpscaleTests(unittest.TestCase):
    def test_small_image_is_upscaled(self):
        from PIL import Image

        img = Image.new("RGB", (900, 700), "white")
        out, changed = image_reading._upscale_for_ocr(img)
        self.assertTrue(changed)
        self.assertGreaterEqual(min(out.size), image_reading.OCR_MIN_SHORT_EDGE)

    def test_large_image_is_left_alone(self):
        from PIL import Image

        img = Image.new("RGB", (2400, 1600), "white")
        out, changed = image_reading._upscale_for_ocr(img)
        self.assertFalse(changed)
        self.assertEqual(out.size, img.size)

    def test_upscale_never_exceeds_the_ocr_cap(self):
        from PIL import Image

        # A tall narrow image would blow past the cap if scaled blindly.
        img = Image.new("RGB", (300, 2390), "white")
        out, changed = image_reading._upscale_for_ocr(img)
        if changed:
            self.assertLessEqual(max(out.size), image_reading.OCR_MAX_DIM)


if __name__ == "__main__":
    unittest.main()
