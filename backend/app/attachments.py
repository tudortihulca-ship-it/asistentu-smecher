"""Managed image attachments for chat messages.

Attachments are stored under DATA_DIR/uploads so previews and extraction
have a stable local path. Raw image bytes are never stored in SQLite.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from pathlib import Path
from typing import Any

from .config import UPLOAD_DIR, ensure_dirs
from .image_reading import (
    MAX_IMAGE_BYTES,
    SUPPORTED_MIME,
    TRANSCODE_MIME,
    _open_image,
    encode_storage_image,
)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
}


def _safe_name(name: str) -> str:
    clean = _SAFE_NAME.sub("-", (name or "image").strip()).strip("-.")
    # Avoid Windows reserved device names.
    base = clean[:80] or "image"
    stem = Path(base).stem.upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}:
        base = f"file-{base}"
    return base


def save_image_bytes(raw: bytes, *, filename: str = "image", mime: str = "") -> dict[str, Any]:
    ensure_dirs()
    if not raw:
        raise ValueError("Empty image upload.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image is too large ({len(raw)} bytes). Max is {MAX_IMAGE_BYTES} bytes.")

    # Validate and detect the real format from bytes. Never trust the filename
    # or caller-declared MIME: a spoofed JPEG named .png will 400 Anthropic.
    image, detected_mime = _open_image(raw)
    if detected_mime not in SUPPORTED_MIME:
        raise ValueError(f"Unsupported image type: {detected_mime or 'unknown'}")

    # HEIC/HEIF (iPhone) cannot render in Chromium and is rejected by every
    # vision provider, so transcode once at upload time.
    stored_raw = raw
    if detected_mime in TRANSCODE_MIME:
        try:
            stored_raw, detected_mime = encode_storage_image(image)
        except Exception as exc:
            raise ValueError(
                "Could not convert this HEIC/HEIF image. Install pillow-heif, "
                f"or export it as JPEG/PNG first. ({type(exc).__name__}: {exc})"
            ) from exc

    sha256_full = hashlib.sha256(raw).hexdigest()
    sha256 = sha256_full[:16]
    ext = _EXT_BY_MIME.get(detected_mime, ".img")
    safe = _safe_name(Path(filename).stem)
    path = UPLOAD_DIR / f"{sha256}-{safe}{ext}"
    if not path.exists():
        path.write_bytes(stored_raw)

    return {
        "id": path.stem,
        "name": _safe_name(filename),
        "path": str(path),
        "mime": detected_mime,
        "size": len(stored_raw),
        "width": image.size[0],
        "height": image.size[1],
        "sha256": sha256_full,
    }


def save_image_data_url(data_url: str, *, filename: str = "image") -> dict[str, Any]:
    value = (data_url or "").strip()
    if not value.startswith("data:") or "," not in value:
        raise ValueError("Invalid image data URL.")
    header, encoded = value.split(",", 1)
    mime = ""
    if ";" in header:
        mime = header[5:].split(";", 1)[0].strip().lower()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 image data.") from exc
    return save_image_bytes(raw, filename=filename, mime=mime)


def resolve_attachment_path(attachment: dict[str, Any]) -> Path:
    raw_path = str(attachment.get("path") or "").strip()
    if not raw_path:
        raise ValueError("Attachment path is missing.")
    path = Path(raw_path).resolve()
    ensure_dirs()
    uploads = UPLOAD_DIR.resolve()
    try:
        path.relative_to(uploads)
    except ValueError as exc:
        raise ValueError("Attachment path is outside the managed uploads folder.") from exc
    if not path.exists() or not path.is_file():
        raise ValueError("Attachment file was not found.")
    return path


def attachment_public(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    image, mime = _open_image(raw)
    return {
        "id": path.stem,
        "name": path.name,
        "path": str(path),
        "mime": mime,
        "size": len(raw),
        "width": image.size[0],
        "height": image.size[1],
    }