"""Build the Fallback LLM .aceplugin archive."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "fallback_llm"
DIST = ROOT / "dist"


def main() -> None:
    manifest = json.loads((SOURCE / "ace-plugin.json").read_text(encoding="utf-8"))
    DIST.mkdir(parents=True, exist_ok=True)
    target = DIST / f"FallbackLLM-{manifest['version']}.aceplugin"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(SOURCE.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            archive.write(path, path.relative_to(SOURCE).as_posix())
    print(target)


if __name__ == "__main__":
    main()
