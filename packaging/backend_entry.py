"""Entry point for the bundled ace-backend.exe (PyInstaller)."""
import os

import uvicorn

from app.server import app


def main() -> None:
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
