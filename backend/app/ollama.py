"""Minimal Ollama client: status, start, and streaming chat."""
import asyncio
import json
import os
import shutil
import subprocess
from typing import Any, AsyncIterator, Optional

import httpx

from .config import OLLAMA_BASE

# Local models are single-GPU: concurrent generations can mix up or stall.
# Serialize chat calls so each request gets a clean, correct response.
_chat_lock = asyncio.Lock()


async def status() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{OLLAMA_BASE}/api/tags")
            response.raise_for_status()
            data = response.json()
        version: Optional[str] = None
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                version_response = await client.get(f"{OLLAMA_BASE}/api/version")
                if version_response.status_code == 200:
                    version = version_response.json().get("version")
        except Exception:
            version = None
        models = []
        for item in data.get("models", []):
            details = item.get("details") or {}
            models.append(
                {
                    "name": item.get("name"),
                    "size": item.get("size"),
                    "modified_at": item.get("modified_at"),
                    "family": details.get("family"),
                    "families": details.get("families") or [],
                    "parameter_size": details.get("parameter_size"),
                    "quantization": details.get("quantization_level"),
                }
            )
        models.sort(key=lambda model: (model.get("name") or "").lower())
        return {"online": True, "models": models, "version": version}
    except Exception as exc:
        return {"online": False, "models": [], "version": None, "error": str(exc)}


async def start_server() -> dict[str, Any]:
    current = await status()
    if current.get("online"):
        return {"ok": True, "already_running": True, "status": current}
    executable = shutil.which("ollama")
    if not executable:
        return {
            "ok": False,
            "error": "Ollama is not installed. Download it from https://ollama.com and try again.",
        }
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        subprocess.Popen(
            [executable, "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    except Exception as exc:
        return {"ok": False, "error": f"Could not start Ollama: {exc}"}
    for _ in range(24):
        await asyncio.sleep(0.5)
        current = await status()
        if current.get("online"):
            return {"ok": True, "already_running": False, "status": current}
    return {
        "ok": False,
        "error": "Ollama was launched but did not respond within 12 seconds. Try starting it manually.",
    }


async def chat_stream(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float = 0.4,
) -> AsyncIterator[dict[str, Any]]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {"temperature": temperature},
    }
    if tools:
        payload["tools"] = tools
    timeout = httpx.Timeout(connect=5.0, read=None, write=30.0, pool=5.0)
    async with _chat_lock:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{OLLAMA_BASE}/api/chat", json=payload) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise RuntimeError(f"Ollama returned HTTP {response.status_code}: {body[:700]}")
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
