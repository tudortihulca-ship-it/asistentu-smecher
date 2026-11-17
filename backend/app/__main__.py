"""Entry point: python -m app"""
import uvicorn

from . import config
from .server import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=config.PORT,
        log_level="info",
        access_log=False,
    )
