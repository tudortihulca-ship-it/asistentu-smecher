"""SQLite storage: sessions, messages, audit log, settings, future memories."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

from .config import DATA_DIR, DB_PATH, OLLAMA_BASE

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    meta TEXT,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT,
    tool TEXT NOT NULL,
    args TEXT,
    decision TEXT,
    result TEXT,
    error TEXT,
    duration_ms INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts DESC);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    tags TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    base_url TEXT,
    default_model TEXT,
    config TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plugin_state (
    plugin_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    version TEXT,
    installed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT,
    connection_id TEXT,
    connection_label TEXT,
    provider TEXT,
    model TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens INTEGER DEFAULT 0,
    estimated_cost REAL,
    duration_ms INTEGER DEFAULT 0,
    status TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_session ON model_usage(session_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON model_usage(ts DESC);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connection() as conn:
        conn.executescript(SCHEMA)
        count = conn.execute("SELECT COUNT(*) AS n FROM connections").fetchone()["n"]
        if count == 0:
            ts = now_iso()
            conn.execute(
                "INSERT INTO connections "
                "(id, kind, label, base_url, default_model, config, enabled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "ollama-local",
                    "ollama",
                    "Ollama (local)",
                    OLLAMA_BASE,
                    "",
                    "{}",
                    1,
                    ts,
                    ts,
                ),
            )


def _row(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    return dict(row) if row else None


# ---------------------------------------------------------------- sessions
def create_session(title: str = "New chat") -> dict[str, Any]:
    sid = new_id()
    ts = now_iso()
    with connection() as conn:
        conn.execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (sid, title, ts, ts),
        )
    return {"id": sid, "title": title, "created_at": ts, "updated_at": ts, "message_count": 0}


def list_sessions() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count
            FROM sessions s
            ORDER BY s.updated_at DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_session(session_id: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return _row(row)


def update_session_title(session_id: str, title: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title[:120] or "New chat", now_iso(), session_id),
        )


def delete_session(session_id: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


# ---------------------------------------------------------------- messages
def add_message(
    session_id: str,
    role: str,
    content: str,
    meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    mid = new_id()
    ts = now_iso()
    with connection() as conn:
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content, created_at, meta) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                mid,
                session_id,
                role,
                content,
                ts,
                json.dumps(meta, ensure_ascii=False) if meta else None,
            ),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (ts, session_id))
    return {
        "id": mid,
        "session_id": session_id,
        "role": role,
        "content": content,
        "created_at": ts,
    }


def get_messages(session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM messages
                WHERE session_id = ?
                ORDER BY created_at DESC
                LIMIT ?
            ) ORDER BY created_at ASC
            """,
            (session_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- audit
def add_audit(
    session_id: Optional[str],
    tool: str,
    args: Any,
    decision: str,
    result: Any = None,
    error: Optional[str] = None,
    duration_ms: int = 0,
) -> int:
    ts = now_iso()
    result_text = None
    if result is not None:
        try:
            result_text = json.dumps(result, ensure_ascii=False)
        except Exception:
            result_text = str(result)
        if len(result_text) > 8000:
            result_text = result_text[:8000] + "... [truncated]"
    with connection() as conn:
        cur = conn.execute(
            "INSERT INTO audit (ts, session_id, tool, args, decision, result, error, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts,
                session_id,
                tool,
                json.dumps(args, ensure_ascii=False, default=str),
                decision,
                result_text,
                error,
                duration_ms,
            ),
        )
        return int(cur.lastrowid)


def list_audit(limit: int = 200) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    with connection() as conn:
        rows = conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- settings
def get_setting(key: str) -> Any:
    with connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except json.JSONDecodeError:
        return None


def set_setting(key: str, value: Any) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )


# ---------------------------------------------------------------- connections
def list_connection_rows() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("SELECT * FROM connections ORDER BY created_at ASC").fetchall()
    return [dict(row) for row in rows]


def get_connection_row(connection_id: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
    return _row(row)


def create_connection(
    kind: str,
    label: str,
    base_url: str = "",
    default_model: str = "",
    config: Optional[dict[str, Any]] = None,
    enabled: bool = True,
) -> dict[str, Any]:
    cid = new_id()
    ts = now_iso()
    with connection() as conn:
        conn.execute(
            "INSERT INTO connections "
            "(id, kind, label, base_url, default_model, config, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cid,
                kind,
                label,
                base_url,
                default_model,
                json.dumps(config or {}, ensure_ascii=False),
                1 if enabled else 0,
                ts,
                ts,
            ),
        )
    return get_connection_row(cid) or {}


def update_connection(connection_id: str, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
    current = get_connection_row(connection_id)
    if not current:
        return None
    fields: list[str] = []
    values: list[Any] = []
    for key in ("kind", "label", "base_url", "default_model"):
        if key in patch:
            fields.append(f"{key} = ?")
            values.append(str(patch[key] or ""))
    if "config" in patch:
        config = patch["config"] if isinstance(patch["config"], dict) else {}
        fields.append("config = ?")
        values.append(json.dumps(config, ensure_ascii=False))
    if "enabled" in patch:
        fields.append("enabled = ?")
        values.append(1 if patch["enabled"] else 0)
    if not fields:
        return current
    fields.append("updated_at = ?")
    values.append(now_iso())
    values.append(connection_id)
    with connection() as conn:
        conn.execute(
            f"UPDATE connections SET {', '.join(fields)} WHERE id = ?", tuple(values)
        )
    return get_connection_row(connection_id)


def delete_connection(connection_id: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))


# ---------------------------------------------------------------- plugins
def list_plugin_states() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("SELECT * FROM plugin_state ORDER BY plugin_id").fetchall()
    return [dict(row) for row in rows]


def get_plugin_state(plugin_id: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)
        ).fetchone()
    return _row(row)


def set_plugin_state(plugin_id: str, enabled: bool, version: str = "") -> None:
    ts = now_iso()
    with connection() as conn:
        conn.execute(
            "INSERT INTO plugin_state (plugin_id, enabled, version, installed_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(plugin_id) DO UPDATE SET enabled = excluded.enabled, "
            "version = excluded.version",
            (plugin_id, 1 if enabled else 0, version, ts),
        )


def delete_plugin_state(plugin_id: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM plugin_state WHERE plugin_id = ?", (plugin_id,))


# ---------------------------------------------------------------- usage
def add_usage(
    session_id: Optional[str],
    connection_id: Optional[str],
    connection_label: Optional[str],
    provider: Optional[str],
    model: Optional[str],
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    estimated_cost: Optional[float] = None,
    duration_ms: int = 0,
    status: str = "ok",
    error: Optional[str] = None,
) -> int:
    with connection() as conn:
        cur = conn.execute(
            "INSERT INTO model_usage "
            "(ts, session_id, connection_id, connection_label, provider, model, "
            "prompt_tokens, completion_tokens, total_tokens, estimated_cost, "
            "duration_ms, status, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now_iso(),
                session_id,
                connection_id,
                connection_label,
                provider,
                model,
                max(0, int(prompt_tokens or 0)),
                max(0, int(completion_tokens or 0)),
                max(0, int(total_tokens or 0)),
                estimated_cost,
                max(0, int(duration_ms or 0)),
                status,
                error,
            ),
        )
        return int(cur.lastrowid)


def usage_for_session(session_id: str) -> dict[str, Any]:
    with connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
            "COALESCE(SUM(completion_tokens),0) AS completion_tokens, "
            "COALESCE(SUM(total_tokens),0) AS total_tokens, "
            "COALESCE(SUM(estimated_cost),0) AS estimated_cost "
            "FROM model_usage WHERE session_id = ? AND status = 'ok'",
            (session_id,),
        ).fetchone()
    return dict(row) if row else {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "estimated_cost": 0,
    }


def recent_usage(limit: int = 200) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM model_usage ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]
