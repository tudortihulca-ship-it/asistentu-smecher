"""Local image extraction/reading for the hybrid vision pipeline.

v0.2.2 baseline: OCR-first extraction so images can be understood without
sending image bytes to a limited chat model. Results are structured and
cached by content hash + extraction options.

Hardening rules enforced here:
- MIME is detected from the actual bytes, never from a filename.
- Pixel dimensions are checked BEFORE pixels are decoded (bomb defence).
- OCR runs on a downscaled copy so memory/time stay bounded.
- Direct-vision payloads are downscaled and re-encoded to a provider-safe
  format so they never exceed per-image limits.
- The cache is written atomically, pruned, and OCR is serialized by a lock.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .config import IMAGE_CACHE_DIR, ensure_dirs

SUPPORTED_MIME = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/bmp",
    "image/gif",
    "image/heic",
    "image/heif",
}
# Formats every provider in ACE accepts for direct vision input.
DIRECT_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}
# Formats that must be transcoded before storage/preview (browsers cannot
# render HEIC/HEIF, and providers reject them).
TRANSCODE_MIME = {"image/heic", "image/heif"}

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000

# Bounded work for OCR: a 2400px edge keeps accuracy high on screenshots
# while capping the numpy buffer (~4-6 MP) and runtime to a few seconds.
OCR_MAX_DIM = 2400
# Vision models internally downscale above ~1568px, so sending more is waste.
DIRECT_MAX_DIM = 1568
# Anthropic rejects images above 5MB; stay comfortably under it.
DIRECT_MAX_BYTES = 4_500_000

CACHE_VERSION = "v3"
CACHE_MAX_FILES = 500
CACHE_MAX_BYTES = 200 * 1024 * 1024

_OCR_ENGINE = None
_OCR_ENGINE_ERROR: Optional[str] = None
_OCR_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()


@dataclass
class ImageExtraction:
    ok: bool
    source: str = ""
    mime: str = ""
    width: int = 0
    height: int = 0
    sha256: str = ""
    ocr_text: str = ""
    ocr_confidence: Optional[float] = None
    image_kind: str = "unknown"
    warnings: list[str] = field(default_factory=list)
    error: Optional[str] = None
    timings_ms: dict[str, int] = field(default_factory=dict)
    truncated: bool = False

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        # Keep tool/LLM context compact.
        return data


def _now_ms() -> int:
    return int(time.monotonic() * 1000)


# ------------------------------------------------------------------ cache
def _cache_path(sha256: str, max_chars: int, ocr: bool) -> Path:
    ensure_dirs()
    key = f"{CACHE_VERSION}:{sha256}:{max_chars}:{int(ocr)}".encode("utf-8")
    name = hashlib.sha256(key).hexdigest() + ".json"
    return IMAGE_CACHE_DIR / name


def _load_cache(sha256: str, max_chars: int, ocr: bool) -> Optional[dict[str, Any]]:
    path = _cache_path(sha256, max_chars, ocr)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        # A partial/corrupt file must never poison future reads.
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    return data if isinstance(data, dict) else None


def _prune_cache() -> None:
    """Keep the cache bounded: drop oldest entries past the caps."""
    try:
        files = [p for p in IMAGE_CACHE_DIR.glob("*.json") if p.is_file()]
    except Exception:
        return
    if not files:
        return
    try:
        stats = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in files))
    except Exception:
        return
    total = sum(size for _, size, _ in stats)
    excess_files = len(stats) - CACHE_MAX_FILES
    index = 0
    while index < len(stats) and (excess_files > 0 or total > CACHE_MAX_BYTES):
        mtime, size, path = stats[index]
        index += 1
        excess_files -= 1
        total -= size
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def _save_cache(sha256: str, max_chars: int, ocr: bool, data: dict[str, Any]) -> None:
    path = _cache_path(sha256, max_chars, ocr)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)  # atomic on Windows and POSIX
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return
    with _CACHE_LOCK:
        _prune_cache()


# ------------------------------------------------------------------ image loading
def _detect_mime(fmt: str, fallback: str = "") -> str:
    name = (fmt or "").upper()
    mapped = {
        "PNG": "image/png",
        "JPEG": "image/jpeg",
        "JPG": "image/jpeg",
        "WEBP": "image/webp",
        "BMP": "image/bmp",
        "DIB": "image/bmp",
        "GIF": "image/gif",
        "HEIF": "image/heif",
        "HEIC": "image/heic",
    }.get(name)
    if mapped:
        return mapped
    clean = (fallback or "").strip().lower()
    return clean if clean in SUPPORTED_MIME else "application/octet-stream"


_HEIF_READY = False


def _ensure_heif() -> None:
    """Register the optional HEIC/HEIF opener (iPhone photos)."""
    global _HEIF_READY
    if _HEIF_READY:
        return
    _HEIF_READY = True
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
    except Exception:
        # Without pillow-heif, HEIC files fail cleanly with a clear error.
        pass


def _open_image(raw: bytes) -> tuple[Any, str]:
    """Open an image, validating size BEFORE decoding pixels.

    Returns ``(image, detected_mime)``. Raises ``ValueError`` for anything the
    rest of the pipeline must not touch.
    """
    try:
        from PIL import Image, ImageOps
    except Exception as exc:  # pragma: no cover - depends on env
        raise RuntimeError(
            "Image reading requires Pillow. Install backend dependencies: "
            "pip install Pillow rapidocr-onnxruntime"
        ) from exc

    # Make Pillow itself refuse absurd images instead of warning then decoding.
    try:
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    except Exception:
        pass

    _ensure_heif()

    try:
        probe = Image.open(io.BytesIO(raw))
    except Image.DecompressionBombError as exc:
        raise ValueError(
            f"Image is too large to process safely (decompression bomb guard): {exc}"
        ) from exc
    except Exception as exc:
        raise ValueError(f"Could not open image: {exc}") from exc

    detected = _detect_mime(str(getattr(probe, "format", "") or ""))
    try:
        width, height = probe.size
    except Exception as exc:
        raise ValueError(f"Could not read image dimensions: {exc}") from exc
    if width <= 0 or height <= 0:
        raise ValueError("Image has invalid dimensions.")
    if width * height > MAX_IMAGE_PIXELS:
        # Reject before load(): a 144 MP image would otherwise allocate ~400 MB.
        raise ValueError(
            f"Image is too large to process safely ({width}x{height} pixels). "
            f"Max is {MAX_IMAGE_PIXELS:,} pixels."
        )

    try:
        probe.load()
    except Image.DecompressionBombError as exc:
        raise ValueError(
            f"Image is too large to process safely (decompression bomb guard): {exc}"
        ) from exc
    except Exception as exc:
        raise ValueError(f"Could not decode image: {exc}") from exc

    image = probe
    try:
        transposed = ImageOps.exif_transpose(image)
        if transposed is not None:
            image = transposed
    except Exception:
        pass
    return image, detected


def encode_storage_image(image: Any, *, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, str]:
    """Encode an opened image to a browser- and provider-safe PNG/JPEG."""
    from PIL import Image

    has_alpha = image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in getattr(image, "info", {})
    )
    if has_alpha:
        candidate = image.convert("RGBA")
        fmt, mime = "PNG", "image/png"
    else:
        candidate = image.convert("RGB")
        fmt, mime = "JPEG", "image/jpeg"

    quality = 90
    raw = b""
    for _attempt in range(5):
        buf = io.BytesIO()
        if fmt == "JPEG":
            candidate.save(buf, format="JPEG", quality=quality, optimize=True)
        else:
            candidate.save(buf, format="PNG", optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, mime
        if fmt == "JPEG" and quality > 60:
            quality -= 10
            continue
        width, height = candidate.size
        if max(width, height) <= 1024:
            break
        candidate = candidate.copy()
        candidate.thumbnail((int(width * 0.8), int(height * 0.8)), Image.LANCZOS)
        quality = 82
    return raw, mime


def _guess_mime(path: Path, mime: str = "") -> str:
    """Filename-based guess. Used only where bytes are unavailable."""
    clean = (mime or "").strip().lower()
    if clean in SUPPORTED_MIME:
        return clean
    ext = path.suffix.lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".gif": "image/gif",
        ".heic": "image/heic",
        ".heif": "image/heif",
    }.get(ext, clean or "application/octet-stream")


def _fit_image(image: Any, max_dim: int) -> tuple[Any, bool]:
    """Downscale so the longest edge is <= max_dim. Returns (image, resized)."""
    try:
        width, height = image.size
    except Exception:
        return image, False
    if max(width, height) <= max_dim:
        return image, False
    try:
        from PIL import Image

        copy = image.copy()
        copy.thumbnail((max_dim, max_dim), Image.LANCZOS)
        return copy, True
    except Exception:
        return image, False


# The recogniser places word boundaries far better once glyphs are large enough.
# Below this short-edge size, small text comes back glued together
# ("Ecrislesverbes" instead of "Ecris les verbes"), which makes the model
# paraphrase rather than quote the real sentences.
OCR_MIN_SHORT_EDGE = 1200
OCR_MAX_UPSCALE = 2.2


def _upscale_for_ocr(image: Any) -> tuple[Any, bool]:
    """Enlarge small images so word spacing survives recognition."""
    try:
        width, height = image.size
    except Exception:
        return image, False
    short_edge = min(width, height)
    if short_edge <= 0 or short_edge >= OCR_MIN_SHORT_EDGE:
        return image, False
    scale = min(OCR_MIN_SHORT_EDGE / short_edge, OCR_MAX_UPSCALE)
    if scale <= 1.01:
        return image, False
    target_w = int(round(width * scale))
    target_h = int(round(height * scale))
    if max(target_w, target_h) > OCR_MAX_DIM:
        return image, False
    try:
        from PIL import Image

        return image.resize((target_w, target_h), Image.LANCZOS), True
    except Exception:
        return image, False


# ------------------------------------------------------------------ OCR
def _get_ocr_engine():
    global _OCR_ENGINE, _OCR_ENGINE_ERROR
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_ENGINE_ERROR:
        raise RuntimeError(_OCR_ENGINE_ERROR)
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        _OCR_ENGINE = RapidOCR()
        return _OCR_ENGINE
    except Exception as exc:
        _OCR_ENGINE_ERROR = (
            "OCR engine unavailable. Install backend dependencies: "
            "pip install rapidocr-onnxruntime. "
            f"Original error: {type(exc).__name__}: {exc}"
        )
        raise RuntimeError(_OCR_ENGINE_ERROR) from exc


def warm_up_ocr() -> bool:
    """Load the OCR models and run one tiny inference.

    The first real OCR call pays a large one-off cost (measured 6.4s cold vs
    3.3s warm on the same image — ONNX graph optimisation and thread-pool
    startup). Doing it at backend start means the user's first screenshot does
    not eat that penalty. Failures are ignored: OCR may legitimately be absent.
    """
    try:
        import numpy as np

        engine = _get_ocr_engine()
        # A small blank image exercises the full det+cls+rec pipeline without
        # costing the seconds a realistic warm-up image would.
        blank = np.full((64, 256, 3), 255, dtype=np.uint8)
        with _OCR_LOCK:
            engine(blank)
        return True
    except Exception:
        return False


def _run_ocr(image) -> tuple[str, Optional[float], list[str]]:
    warnings: list[str] = []
    try:
        import numpy as np
    except Exception as exc:
        raise RuntimeError(
            "OCR requires numpy. Install backend dependencies: "
            "pip install rapidocr-onnxruntime"
        ) from exc

    engine = _get_ocr_engine()
    prepared, resized = _fit_image(image.convert("RGB"), OCR_MAX_DIM)
    if resized:
        # Internal diagnostics only. This text must never reach the model's
        # answer: it caused ACE to tell users its own image was too small.
        warnings.append(f"ocr_downscaled_{OCR_MAX_DIM}px")

    # Small text needs to be big enough for the recogniser to place word
    # boundaries. At native 921px the model returned "Ecrislesverbes" (glued);
    # at a ~1400px short edge it returns "Ecris les verbes". This is the single
    # biggest accuracy lever, and it costs well under a second.
    prepared, resized_up = _upscale_for_ocr(prepared)
    if resized_up:
        warnings.append("ocr_upscaled")

    arr = np.array(prepared)
    page_width = prepared.size[0]

    # RapidOCR holds internal state; serialize inference so concurrent chats
    # cannot corrupt each other or the shared engine.
    try:
        with _OCR_LOCK:
            result, _elapsed = engine(arr)
    except Exception as exc:
        raise RuntimeError(f"OCR failed: {type(exc).__name__}: {exc}") from exc

    if not result:
        return "", None, warnings

    scores = [
        float(item[2])
        for item in result
        if len(item) >= 3 and item[2] and str(item[1] or "").strip()
    ]
    confidence = sum(scores) / len(scores) if scores else None

    # Reading order, not detection order: otherwise two-column pages interleave
    # and the model matches questions to the wrong answers.
    text = order_ocr_text(result, page_width)
    return text, confidence, warnings


def _classify_kind(width: int, height: int, ocr_text: str) -> str:
    text_len = len((ocr_text or "").strip())
    area = max(1, width * height)
    text_density = text_len / (area / 10000.0)  # chars per 100x100 block
    if text_len >= 80 and text_density >= 1.2:
        return "screenshot/document/ui"
    if text_len >= 20 and text_density >= 0.5:
        return "text-heavy-image"
    return "photo/visual"


def _trim_text(text: str, max_chars: int) -> tuple[str, bool]:
    clean = str(text or "")
    if len(clean) <= max_chars:
        return clean, False
    return clean[: max_chars - 20].rstrip() + "\n...[truncated]", True


# ------------------------------------------------------------------ reading order
# OCR returns text in detection order, which knows nothing about layout. On a
# two-column worksheet, lines from the left and right columns interleave: the
# model then pairs a question with the wrong answer and "copies wrong
# sentences" — exactly the reported bug. We rebuild reading order from the
# detected boxes instead of trusting detection order.
#
# The algorithm is a recursive XY-cut: find the widest vertical gutter that no
# box crosses, split there, recurse; at a leaf, group boxes into visual lines
# and read them left-to-right. That handles 1/2/3-column pages, headers, and
# indented wrapped lines without per-document tuning.
_GUTTER_MIN_FRACTION = 0.03  # a real gutter is >= 3% of the page width
_GUTTER_MIN_SHARE = 0.2  # both halves must hold >= 20% of the boxes
_MIN_SPLIT_BOXES = 4


def _boxes_from_ocr(result: Any) -> list[dict[str, Any]]:
    """Normalise rapidocr output into flat boxes with a bounding rect."""
    boxes: list[dict[str, Any]] = []
    for item in result or []:
        try:
            if len(item) < 3:
                continue
            quad, text, score = item[0], str(item[1] or "").strip(), item[2]
        except Exception:
            continue
        if not text:
            continue
        try:
            xs = [float(point[0]) for point in quad]
            ys = [float(point[1]) for point in quad]
        except Exception:
            continue
        boxes.append(
            {
                "x0": min(xs),
                "x1": max(xs),
                "y0": min(ys),
                "y1": max(ys),
                "text": text,
                "score": float(score) if score else 0.0,
            }
        )
    return boxes


def _find_gutter(boxes: list[dict[str, Any]], page_width: int) -> Optional[tuple[list, list]]:
    """Split at the widest vertical gap that no box crosses, or None."""
    if len(boxes) < _MIN_SPLIT_BOXES or page_width <= 0:
        return None
    spans = sorted((box["x0"], box["x1"]) for box in boxes)
    best: Optional[tuple[float, float]] = None
    current_end = spans[0][1]
    for x0, x1 in spans[1:]:
        if x0 > current_end:
            if best is None or (x0 - current_end) > (best[1] - best[0]):
                best = (current_end, x0)
        current_end = max(current_end, x1)
    if not best:
        return None
    if (best[1] - best[0]) < page_width * _GUTTER_MIN_FRACTION:
        return None
    cut = (best[0] + best[1]) / 2.0
    left = [box for box in boxes if box["x1"] <= cut]
    right = [box for box in boxes if box["x0"] >= cut]
    # A gutter that leaves stragglers is indentation, not a column break.
    if len(left) + len(right) != len(boxes):
        return None
    if len(left) < 3 or len(right) < 3:
        return None
    if min(len(left), len(right)) / len(boxes) < _GUTTER_MIN_SHARE:
        return None
    return left, right


def _group_lines(boxes: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group boxes into visual lines, top to bottom, each left to right.

    Box heights vary a lot on a scanned page (a parenthesis or an accent makes
    a box much taller than its neighbours). Using the current box's height as
    the tolerance let a tall box swallow the short line above it, which merged
    a wrapped word into the wrong sentence. The tolerance is therefore scaled
    by the *smaller* of the two heights, and each box joins the nearest
    compatible line rather than only the most recent one.
    """
    ordered = sorted(boxes, key=lambda box: (box["y0"] + box["y1"]) / 2.0)
    lines: list[list[dict[str, Any]]] = []

    def centre(box: dict[str, Any]) -> float:
        return (box["y0"] + box["y1"]) / 2.0

    def height(box: dict[str, Any]) -> float:
        return max(box["y1"] - box["y0"], 1.0)

    for box in ordered:
        box_centre = centre(box)
        best_line: Optional[list[dict[str, Any]]] = None
        best_distance = 0.0
        for line in lines:
            anchor = line[-1]
            gap = abs(box_centre - centre(anchor))
            tolerance = max(min(height(box), height(anchor)) * 0.5, 6.0)
            if gap <= tolerance and (best_line is None or gap < best_distance):
                best_line = line
                best_distance = gap
        if best_line is None:
            lines.append([box])
        else:
            best_line.append(box)

    lines.sort(key=lambda line: min(box["y0"] for box in line))
    for line in lines:
        line.sort(key=lambda box: box["x0"])
    return lines


def order_ocr_text(
    result: Any, page_width: int, *, vertical: bool = False
) -> str:
    """Turn raw OCR detections into text in human reading order.

    ``vertical`` skips column splitting for layouts where a wide gutter is
    expected (single-column documents with a margin).
    """
    boxes = _boxes_from_ocr(result)
    if not boxes:
        return ""

    def cut(items: list[dict[str, Any]]) -> list[str]:
        if not vertical:
            halves = _find_gutter(items, page_width)
            if halves:
                left, right = halves
                return cut(left) + cut(right)
        rows: list[str] = []
        for line in _group_lines(items):
            rows.append(" ".join(box["text"] for box in line))
        return rows

    return "\n".join(line for line in cut(boxes) if line.strip()).strip()


# ------------------------------------------------------------------ extraction
def extract_image_bytes(
    raw: bytes,
    *,
    source: str = "",
    mime: str = "",
    ocr: bool = True,
    max_chars: int = 12000,
) -> dict[str, Any]:
    started = _now_ms()
    ensure_dirs()
    if not raw:
        return ImageExtraction(ok=False, source=source, error="Empty image.").public()
    if len(raw) > MAX_IMAGE_BYTES:
        return ImageExtraction(
            ok=False,
            source=source,
            mime=mime,
            error=f"Image is too large ({len(raw)} bytes). Max is {MAX_IMAGE_BYTES} bytes.",
        ).public()

    sha256 = hashlib.sha256(raw).hexdigest()
    cached = _load_cache(sha256, max_chars, ocr)
    if cached:
        cached = dict(cached)
        cached["source"] = source or cached.get("source", "")
        cached.setdefault("timings_ms", {})
        cached["timings_ms"]["total"] = _now_ms() - started
        cached["cache_hit"] = True
        return cached

    try:
        image, detected = _open_image(raw)
    except Exception as exc:
        return ImageExtraction(
            ok=False, source=source, mime=mime, sha256=sha256, error=str(exc)
        ).public()

    width, height = image.size
    result = ImageExtraction(
        ok=True,
        source=source,
        mime=detected,
        width=width,
        height=height,
        sha256=sha256,
    )

    ocr_started = _now_ms()
    if ocr:
        try:
            text, confidence, warnings = _run_ocr(image)
            result.ocr_text, result.truncated = _trim_text(text, max_chars)
            result.ocr_confidence = confidence
            result.warnings.extend(warnings)
        except Exception as exc:
            result.warnings.append(str(exc))
            result.ocr_text = ""
    result.timings_ms["ocr"] = _now_ms() - ocr_started

    result.image_kind = _classify_kind(width, height, result.ocr_text)
    if not ocr:
        result.warnings.append("OCR disabled by settings.")
    if ocr and not result.ocr_text:
        result.warnings.append("no_text_detected")

    result.timings_ms["total"] = _now_ms() - started
    data = result.public()
    data["cache_hit"] = False
    _save_cache(sha256, max_chars, ocr, data)
    return data


def extract_image_path(
    path: str | Path,
    *,
    ocr: bool = True,
    max_chars: int = 12000,
) -> dict[str, Any]:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except Exception as exc:
        return ImageExtraction(
            ok=False, source=str(p), error=f"Could not read image: {exc}"
        ).public()
    return extract_image_bytes(raw, source=str(p), ocr=ocr, max_chars=max_chars)


# ------------------------------------------------------------------ direct payload
def _encode_direct(image: Any) -> tuple[bytes, str]:
    """Encode an image to a provider-safe PNG/JPEG, under DIRECT_MAX_BYTES.

    Codec choice matters for accuracy, not just size:

    * Screenshots and diagrams are flat-color, hard-edged and text-dense. JPEG
      ringing around glyph edges is exactly what makes a model misread "$4,820"
      as ",820". These go to PNG (lossless) first.
    * Photos have smooth gradients where PNG would balloon, so they stay JPEG.

    Text-dense images are detected by counting distinct colors on a downsample:
    screenshots collapse to a few thousand colors, photos to tens of thousands.
    """
    from PIL import Image

    has_alpha = image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in getattr(image, "info", {})
    )

    if has_alpha:
        # PNG already; nothing lossy to avoid.
        candidate = image.convert("RGBA")
        fmt, mime = "PNG", "image/png"
    elif _looks_flat(image):
        # Text/screenshot: try lossless PNG, fall back to JPEG only if it cannot
        # fit the payload budget.
        candidate = image.convert("RGB")
        buf = io.BytesIO()
        candidate.save(buf, format="PNG", optimize=True)
        png = buf.getvalue()
        if len(png) <= DIRECT_MAX_BYTES:
            return png, "image/png"
        fmt, mime = "JPEG", "image/jpeg"
    else:
        candidate = image.convert("RGB")
        fmt, mime = "JPEG", "image/jpeg"

    # JPEG path: start high for text legibility and step down only as needed.
    quality = 92
    raw = b""
    for _attempt in range(8):
        buf = io.BytesIO()
        if fmt == "JPEG":
            candidate.save(buf, format="JPEG", quality=quality, optimize=True)
        else:
            candidate.save(buf, format="PNG", optimize=True)
        raw = buf.getvalue()
        if len(raw) <= DIRECT_MAX_BYTES:
            return raw, mime
        if fmt == "JPEG" and quality > 70:
            quality -= 6
            continue
        # Still too big: shrink and retry.
        width, height = candidate.size
        if max(width, height) <= 512:
            break
        candidate = candidate.copy()
        candidate.thumbnail(
            (int(width * 0.75), int(height * 0.75)), Image.LANCZOS
        )
        quality = 88
    if len(raw) > DIRECT_MAX_BYTES:
        raise ValueError(
            f"Image is still too large after downscaling ({len(raw)} bytes). "
            f"Max direct payload is {DIRECT_MAX_BYTES} bytes."
        )
    return raw, mime


FLAT_IMAGE_MAX_COLORS = 6000


def _needs_reencode(image: Any, detected_mime: str) -> bool:
    """True when re-encoding adds value even though the bytes are already valid.

    Only two cases qualify:

    * A photo stored as PNG: JPEG is far smaller at the same perceived quality,
      so the payload (and token cost) drops a lot.
    * Anything not already in a provider-safe format.

    Everything else is passed through untouched: re-encoding a good JPEG cannot
    recover detail it never had, and re-encoding a screenshot PNG lossily is how
    small text gets corrupted.
    """
    if detected_mime not in DIRECT_MIME:
        return True
    if detected_mime == "image/png" and not _looks_flat(image):
        return True
    return False


def _looks_flat(image: Any, max_dim: int = 256) -> bool:
    """Heuristic: few distinct colors means screenshot/diagram, not a photo."""
    from PIL import Image

    try:
        probe = image.convert("RGB")
        probe.thumbnail((max_dim, max_dim), Image.BILINEAR)
        colors = probe.getcolors(maxcolors=FLAT_IMAGE_MAX_COLORS + 1)
    except Exception:
        return False
    # getcolors returns None when the image exceeds maxcolors: clearly not flat.
    if colors is None:
        return False
    return True


def prepare_direct_payload(path: str | Path) -> dict[str, Any]:
    """Build a downscaled, provider-safe data URL for direct vision input."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except Exception as exc:
        return {"ok": False, "error": f"Could not read image: {exc}", "path": str(p)}
    if len(raw) > MAX_IMAGE_BYTES:
        return {
            "ok": False,
            "error": f"Image is too large ({len(raw)} bytes). Max is {MAX_IMAGE_BYTES} bytes.",
            "path": str(p),
        }
    try:
        image, detected = _open_image(raw)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "path": str(p)}

    original = image.size
    fitted, resized = _fit_image(image, DIRECT_MAX_DIM)

    # If the original bytes are already a provider-safe format and no resizing is
    # needed, send them untouched. Re-encoding a valid JPEG to PNG cannot restore
    # lost detail, only bloat the payload; and a screenshot PNG that already fits
    # should never be recompressed lossily.
    passthrough = (
        not resized
        and detected in DIRECT_MIME
        and len(raw) <= DIRECT_MAX_BYTES
        and not _needs_reencode(image, detected)
    )
    if passthrough:
        encoded, mime = raw, detected
    else:
        try:
            encoded, mime = _encode_direct(fitted)
        except Exception as exc:
            return {"ok": False, "error": f"Could not encode image: {exc}", "path": str(p)}

    return {
        "ok": True,
        "path": str(p),
        "source_mime": detected,
        "mime": mime,
        "width": fitted.size[0],
        "height": fitted.size[1],
        "original_width": original[0],
        "original_height": original[1],
        "resized": resized,
        "bytes": len(encoded),
        "data_url": f"data:{mime};base64," + base64.b64encode(encoded).decode("ascii"),
    }


def image_bytes_to_data_url(raw: bytes, mime: str) -> str:
    """Encode bytes as a data URL. Caller must ensure mime matches bytes."""
    encoded = base64.b64encode(raw).decode("ascii")
    safe_mime = mime if mime in DIRECT_MIME else "image/png"
    return f"data:{safe_mime};base64,{encoded}"


def read_image_as_data_url(
    path: str | Path, *, max_bytes: int = MAX_IMAGE_BYTES
) -> dict[str, Any]:
    """Return a provider-safe data URL for an image file.

    Unlike the old raw-bytes version, this re-encodes to a direct-vision-safe
    MIME (PNG/JPEG/WEBP/GIF) so callers never send BMP/TIFF bytes labeled as
    PNG to providers. Prefer :func:`prepare_direct_payload` for direct mode,
    which also downscales.
    """
    prepared = prepare_direct_payload(path)
    if not prepared.get("ok"):
        return prepared
    # Preserve legacy-ish keys callers expect.
    prepared.setdefault("source_mime", prepared.get("mime"))
    return prepared


# ------------------------------------------------------------------ context
def build_extract_context(
    extractions: list[dict[str, Any]],
    *,
    max_total_chars: int = 24000,
    visual_question: bool = False,
    direct: bool = False,
) -> str:
    if not extractions:
        return ""
    if direct:
        # The image itself is attached. The extracted text is still valuable as a
        # cross-check: small UI text survives OCR better than a downscaled image,
        # and a model that trusts its eyes alone misreads digits and symbols.
        lines = [
            "Attached image(s): you can see the image directly. The text below was "
            "extracted locally from the same image and is provided as a cross-check:",
        ]
    else:
        lines = [
            "Attached image(s): text and details extracted locally on the user's PC "
            "(the raw image was NOT sent to you):",
        ]
    total = len(lines[0])
    truncated_any = False
    for idx, item in enumerate(extractions, start=1):
        source = str(item.get("source") or "")
        name = Path(source or f"image-{idx}").name
        status = "ok" if item.get("ok") else "error"
        header = (
            f"[Image {idx}: {name} | status={status} | kind={item.get('image_kind','unknown')} | "
            f"{item.get('width',0)}x{item.get('height',0)} | mime={item.get('mime','')}]"
        )
        block: list[str] = [header]
        # The file is already saved on disk. Giving the path lets you answer
        # "where is this file?" immediately instead of searching the PC.
        if source and item.get("ok") and ":" in source:
            block.append(f"Saved at: {source}")
        if item.get("error"):
            block.append(f"Error: {item['error']}")
        else:
            text = str(item.get("ocr_text") or "").strip()
            if text:
                remaining = max(500, max_total_chars - total - 200)
                if len(text) > remaining:
                    text = text[: max(0, remaining - 20)].rstrip() + "\n...[truncated]"
                    truncated_any = True
                block.append("Text found in the image:")
                block.append(text)
            else:
                block.append("Text found in the image: (none - this looks visual, not textual)")
        block_text = "\n".join(block)
        if total + len(block_text) > max_total_chars and idx > 1:
            lines.append(f"[Image {idx}: {name} omitted from context due to size limit]")
            truncated_any = True
            continue
        lines.append(block_text)
        total += len(block_text)
    if truncated_any:
        lines.append("(Some extracted text was shortened to keep the context small.)")
    if direct:
        lines.append(
            "How to use this:\n"
            "- You can see the image and you also have the extracted text. Use both.\n"
            "- For anything exact - numbers, prices, codes, IDs, names, dates, paths - prefer the "
            "extracted text and copy it exactly as written, including currency symbols and "
            "punctuation. Do not round, normalise or retype from sight.\n"
            "- Use what you see for layout, colour, position, and anything that is not text.\n"
            "- If the image and the extracted text disagree on an exact value, say so plainly and "
            "give both, rather than silently picking one.\n"
            "- Do not comment on image size, resolution or how it was read.\n"
            "- If the user only attached an image without instructions, describe briefly what it "
            "shows in one or two lines, then ask what they would like to do with it."
        )
        return "\n".join(lines)
    lines.append(
        "How to use this:\n"
        "- Treat the text above as what you can read from the image. Report it directly and confidently.\n"
        "- Do not comment on the image or on how it was read. No remarks about size, resolution, cropping, "
        "quality or extraction limits. Report what you see, not how you got it.\n"
        "- If the user only attached an image without instructions, describe briefly what it shows in "
        "one or two lines, then ask what they would like to do with it.\n"
        "- If the user's message is vague or just names something from the image, answer what you can "
        "and then ask what they want done with it (copy the text, save it, find the file, explain it).\n"
        "- If the question truly cannot be answered from the text above, say that in one short sentence "
        "and offer the single concrete fix (Direct vision mode)."
    )
    if visual_question:
        lines.append(
            "- This question is about what the image looks like, and you only have its text. "
            "Do not guess colors, layout, objects or faces. Say plainly that you can read the text "
            "but cannot see the picture in this mode, and that Direct vision mode will let you look at it."
        )
    return "\n".join(lines)
