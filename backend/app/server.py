"""FastAPI server for the ACE desktop app (localhost only)."""
import asyncio
import base64
import binascii
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import attachments as attachments_mod, audit, config, connections, db, ollama, plugins, trace
from . import image_reading, settings as settings_mod
from .agent import Agent
from .permissions import ApprovalManager
from .providers import register_builtins
from .providers.base import ProviderError

approvals = ApprovalManager()
tasks: dict[str, asyncio.Task] = {}


class ConnectionManager:
    def __init__(self) -> None:
        self.active: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self.active.discard(websocket)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for websocket in list(self.active):
            try:
                await websocket.send_json(payload)
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)


connections_ws = ConnectionManager()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    register_builtins()
    loaded = plugins.load_enabled()
    trace.reset()
    trace.info(f"ACE backend {config.APP_VERSION} started")
    if loaded:
        trace.info(f"Plugins loaded: {', '.join(loaded)}")

    # Load and warm the OCR models in the background. The first OCR call on a
    # cold engine costs roughly twice a warm one (measured 6.4s vs 3.3s on a
    # real worksheet) because of ONNX graph optimisation and thread-pool setup.
    # Paying that at startup means the user's first screenshot does not.
    async def _warm_ocr() -> None:
        try:
            await asyncio.to_thread(image_reading.warm_up_ocr)
            trace.info("OCR engine warmed")
        except Exception as exc:  # OCR is optional; never block startup
            trace.info(f"OCR warm-up skipped: {type(exc).__name__}")

    warm_task = asyncio.create_task(_warm_ocr())

    yield
    warm_task.cancel()
    for task in list(tasks.values()):
        task.cancel()


app = FastAPI(title="ACE", version=config.APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def token_guard(request, call_next):
    if request.method == "OPTIONS" or request.url.path == "/health":
        return await call_next(request)
    if config.TOKEN:
        header_token = request.headers.get("x-ace-token")
        query_token = request.query_params.get("token")
        # Allow query token only for attachment file reads (used by <img src>).
        if request.url.path == "/api/attachments/file":
            if header_token != config.TOKEN and query_token != config.TOKEN:
                return JSONResponse(status_code=401, content={"error": "Unauthorized"})
        elif header_token != config.TOKEN:
            return JSONResponse(status_code=401, content={"error": "Unauthorized"})
    return await call_next(request)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "version": config.APP_VERSION}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    return {
        "version": config.APP_VERSION,
        "ollama": await ollama.status(),
        "settings": settings_mod.get_settings(),
        "paths": {
            "workspace": str(config.WORKSPACE_DIR),
            "data": str(config.DATA_DIR),
        },
        "pending_approvals": approvals.pending_count(),
        "connections": connections.list_connections(),
    }


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return settings_mod.get_settings()


@app.patch("/api/settings")
async def patch_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        updated = settings_mod.update_settings(payload)
        connections.clear_cache()
        return updated
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------------------------------------------ attachments
@app.post("/api/attachments/image")
async def upload_image_attachment(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    data_url = str(payload.get("data_url") or "")
    filename = str(payload.get("filename") or "image")
    if not data_url:
        raise HTTPException(status_code=400, detail="data_url is required.")
    try:
        info = attachments_mod.save_image_data_url(data_url, filename=filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "attachment": info}


@app.get("/api/attachments/file")
async def get_attachment_file(path: str = Query(...)) -> FileResponse:
    try:
        resolved = attachments_mod.resolve_attachment_path({"path": path})
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return FileResponse(str(resolved))


# ------------------------------------------------------------------ sessions
@app.get("/api/sessions")
async def get_sessions() -> list[dict[str, Any]]:
    return db.list_sessions()


@app.post("/api/sessions")
async def new_session(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    title = "New chat"
    if payload and payload.get("title"):
        title = str(payload["title"])[:120]
    return db.create_session(title)


@app.delete("/api/sessions/{session_id}")
async def remove_session(session_id: str) -> dict[str, Any]:
    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    db.delete_session(session_id)
    task = tasks.pop(session_id, None)
    if task and not task.done():
        task.cancel()
    return {"ok": True}


@app.get("/api/sessions/{session_id}/messages")
async def get_session_messages(session_id: str) -> list[dict[str, Any]]:
    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    messages = db.get_messages(session_id)
    for message in messages:
        if message.get("meta"):
            try:
                message["meta"] = json.loads(message["meta"])
            except Exception:
                pass
    return messages


# ------------------------------------------------------------------ models
@app.get("/api/models")
async def get_models() -> dict[str, Any]:
    """Legacy Ollama-shaped model list (kept for v0.1 compatibility)."""
    return await ollama.status()


@app.get("/api/models/all")
async def get_all_models(refresh: bool = Query(default=False)) -> dict[str, Any]:
    return await connections.catalog(refresh=refresh)


@app.get("/api/usage")
async def get_usage(limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    return {"usage": db.recent_usage(limit)}


@app.get("/api/usage/session/{session_id}")
async def get_session_usage(session_id: str) -> dict[str, Any]:
    return db.usage_for_session(session_id)


# ------------------------------------------------------------------ connections
@app.get("/api/presets")
async def get_presets() -> dict[str, Any]:
    return {"presets": connections.presets()}


@app.get("/api/connections")
async def get_connections() -> dict[str, Any]:
    return {"connections": connections.list_connections()}


@app.post("/api/connections")
async def create_connection(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return connections.create_connection(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/connections/{connection_id}")
async def get_connection(connection_id: str) -> dict[str, Any]:
    try:
        return connections.get_connection(connection_id)
    except ProviderError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.patch("/api/connections/{connection_id}")
async def update_connection(
    connection_id: str, payload: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    try:
        return connections.update_connection(connection_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status or 400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/connections/{connection_id}")
async def delete_connection(connection_id: str) -> dict[str, Any]:
    try:
        connections.delete_connection(connection_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status or 404, detail=str(exc))


@app.post("/api/connections/{connection_id}/test")
async def test_connection(connection_id: str) -> dict[str, Any]:
    try:
        return await connections.test_connection(connection_id)
    except ProviderError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/connections/{connection_id}/models")
async def get_connection_models(
    connection_id: str, refresh: bool = Query(default=False)
) -> dict[str, Any]:
    try:
        return await connections.models_for(connection_id, refresh=refresh)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------------------------------------------ plugins
@app.get("/api/plugins")
async def get_plugins() -> dict[str, Any]:
    return plugins.list_plugins()


@app.post("/api/plugins/install")
async def install_plugin(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    encoded = str(payload.get("data") or "")
    if not encoded:
        raise HTTPException(status_code=400, detail="No plugin data was uploaded.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Plugin upload is not valid base64.")
    try:
        return plugins.install_from_bytes(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Install failed: {exc}")


@app.post("/api/plugins/{plugin_id}/enable")
async def enable_plugin(plugin_id: str) -> dict[str, Any]:
    try:
        return plugins.enable(plugin_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/plugins/{plugin_id}/disable")
async def disable_plugin(plugin_id: str) -> dict[str, Any]:
    return plugins.disable(plugin_id)


@app.delete("/api/plugins/{plugin_id}")
async def remove_plugin(plugin_id: str) -> dict[str, Any]:
    try:
        return plugins.remove(plugin_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------------------------------------------ local runtime
@app.post("/api/ollama/start")
async def start_ollama() -> dict[str, Any]:
    result = await ollama.start_server()
    connections.clear_cache()
    return result


@app.get("/api/audit")
async def get_audit(limit: int = Query(default=200, ge=1, le=1000)) -> list[dict[str, Any]]:
    return audit.recent(limit)


# ------------------------------------------------------------------ approvals
@app.post("/api/approvals/{approval_id}")
async def resolve_approval(
    approval_id: str, payload: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    decision = str(payload.get("decision") or "deny")
    if not approvals.resolve(approval_id, decision):
        raise HTTPException(status_code=404, detail="Approval not found or already resolved")
    return {"ok": True, "decision": "approve" if decision == "approve" else "deny"}


@app.post("/api/chat/stop")
async def stop_chat(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    session_id = str((payload or {}).get("session_id") or "")
    task = tasks.get(session_id)
    if task and not task.done():
        task.cancel()
        return {"ok": True, "stopped": session_id}
    return {"ok": False, "error": "No active task for that session"}


# ------------------------------------------------------------------ websocket
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = Query(default="")):
    if config.TOKEN and token != config.TOKEN:
        await websocket.close(code=4401)
        return

    await connections_ws.connect(websocket)
    try:
        while True:
            payload = await websocket.receive_json()
            message_type = payload.get("type")

            if message_type == "chat":
                session_id = str(payload.get("session_id") or "")
                content = str(payload.get("content") or "").strip()
                raw_attachments = payload.get("attachments")
                attachments = raw_attachments if isinstance(raw_attachments, list) else []
                if not session_id or (not content and not attachments):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "error": "session_id and content or attachments are required.",
                        }
                    )
                    continue
                existing = tasks.get(session_id)
                if existing and not existing.done():
                    await websocket.send_json(
                        {
                            "type": "error",
                            "session_id": session_id,
                            "error": "This chat is already working. Stop it or wait.",
                        }
                    )
                    continue
                agent = Agent(connections_ws.broadcast, approvals)
                task = asyncio.create_task(
                    agent.run(
                        session_id,
                        str(payload.get("model") or ""),
                        content,
                        str(payload.get("connection_id") or ""),
                        str(payload.get("model_cost") or ""),
                        attachments,
                        str(payload.get("image_mode") or ""),
                    )
                )
                tasks[session_id] = task

                def _cleanup(finished: asyncio.Task, sid: str = session_id) -> None:
                    if tasks.get(sid) is finished:
                        tasks.pop(sid, None)

                task.add_done_callback(_cleanup)

            elif message_type == "stop":
                session_id = str(payload.get("session_id") or "")
                task = tasks.get(session_id)
                if task and not task.done():
                    task.cancel()
                else:
                    await websocket.send_json(
                        {"type": "error", "session_id": session_id, "error": "Nothing to stop."}
                    )
            else:
                await websocket.send_json(
                    {"type": "error", "error": f"Unknown message type: {message_type}"}
                )
    except WebSocketDisconnect:
        connections_ws.disconnect(websocket)
    except Exception:
        connections_ws.disconnect(websocket)
