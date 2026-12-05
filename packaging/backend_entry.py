"""Entry point for the bundled ace-backend.exe (PyInstaller)."""
import os

import uvicorn

from app.server import app


def _selftest() -> int:
    """Verify packaged runtime pieces (image libs, OCR models, DB).

    Run with ``ACE_SELFTEST=1``. Prints one line per check and exits with a
    non-zero code on failure so packaging can be verified without a UI.
    """
    import io
    import tempfile

    failures = 0

    def check(name: str, fn) -> None:
        nonlocal failures
        try:
            detail = fn()
            print(f"[selftest] OK   {name}: {detail}")
        except Exception as exc:  # pragma: no cover - diagnostic path
            failures += 1
            print(f"[selftest] FAIL {name}: {type(exc).__name__}: {exc}")

    def pillow() -> str:
        import PIL

        return PIL.__version__

    def heif() -> str:
        import pillow_heif

        pillow_heif.register_heif_opener()
        return pillow_heif.__version__

    def ocr() -> str:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        img = Image.new("RGB", (720, 200), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 34)
        except Exception:
            font = ImageFont.load_default()
        draw.text((20, 30), "Bundled OCR 12345", fill=(0, 0, 0), font=font)
        result, _ = engine(np.array(img))
        lines = [str(item[1]) for item in (result or []) if len(item) >= 2]
        text = " ".join(lines)
        if "12345" not in text:
            raise RuntimeError(f"OCR did not read the sample text: {text!r}")
        return text

    def image_pipeline() -> str:
        from app import image_reading

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (300, 120), (10, 120, 200)).save(buf, format="PNG")
        result = image_reading.extract_image_bytes(
            buf.getvalue(), source="selftest.png", ocr=False
        )
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "extraction failed")
        return f"{result['width']}x{result['height']} {result['mime']}"

    def database() -> str:
        from app import db

        db.init_db()
        session = db.create_session("selftest")
        db.delete_session(session["id"])
        return "ok"

    def grep_engine() -> str:
        # grep silently degrades to a much slower Python walk if the ripgrep
        # binary is missing from the bundle, so its presence is a build check,
        # not a nice-to-have. Probe a file that certainly exists rather than the
        # workspace, which is empty on a fresh install: an empty search returns
        # no matches, and "no matches" cannot prove which engine ran.
        import tempfile

        from app import tools

        rg = tools._rg_path()
        if not rg:
            raise RuntimeError("ripgrep binary not found next to the backend")
        with tempfile.TemporaryDirectory(prefix="ace-grep-") as probe_dir:
            probe = os.path.join(probe_dir, "probe.txt")
            with open(probe, "w", encoding="utf-8") as handle:
                handle.write("ripgrep probe target\n")
            found = tools._grep("ripgrep", root=probe_dir)
        if found.get("engine") != "ripgrep":
            raise RuntimeError(
                f"grep fell back to {found.get('engine')}: "
                f"{found.get('note') or found.get('error') or 'no detail'}"
            )
        if not found.get("matches"):
            raise RuntimeError("grep found no match in its own probe file")
        return f"{rg} ({found.get('engine')})"

    print(f"[selftest] data dir: {os.environ.get('ACE_DATA_DIR') or '(default)'}")
    check("pillow", pillow)
    check("pillow-heif", heif)
    check("ocr-engine", ocr)
    check("image-pipeline", image_pipeline)
    check("grep-engine", grep_engine)
    check("database", database)
    print(f"[selftest] {'PASSED' if not failures else f'{failures} FAILED'}")
    return 1 if failures else 0


def main() -> None:
    if os.environ.get("ACE_SELFTEST") == "1":
        raise SystemExit(_selftest())
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("ACE_PORT", "8765")),
        log_level="info",
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
