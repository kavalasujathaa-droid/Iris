"""Lightweight SQLite persistence for IRIS (WAL mode, zero extra deps)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    due_at REAL,
    kind TEXT NOT NULL DEFAULT 'reminder',
    notes TEXT NOT NULL DEFAULT '',
    completed INTEGER NOT NULL DEFAULT 0,
    triggered INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'note',
    completed INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    read INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS permissions (
    name TEXT PRIMARY KEY,
    granted INTEGER NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS plugins (
    id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    approved INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
"""


class IrisDatabase:
    """Thread-safe SQLite store for IRIS history, tasks, permissions, and logs."""

    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --------------------------------------------------------- conversations
    def create_conversation(self, title: str = "New Conversation") -> dict[str, Any]:
        cid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (cid, title.strip() or "New Conversation", now, now),
            )
            self._conn.commit()
        return {"id": cid, "title": title, "created_at": now, "updated_at": now, "message_count": 0}

    def list_conversations(self, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        with self._lock:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = self._conn.execute(
                    """
                    SELECT c.id, c.title, c.created_at, c.updated_at,
                           COUNT(m.id) AS message_count
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    WHERE c.title LIKE ? OR m.content LIKE ?
                    GROUP BY c.id
                    ORDER BY c.updated_at DESC
                    LIMIT ?
                    """,
                    (like, like, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT c.id, c.title, c.created_at, c.updated_at,
                           COUNT(m.id) AS message_count
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    GROUP BY c.id
                    ORDER BY c.updated_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
            if not row:
                return None
            msgs = self._conn.execute(
                "SELECT id, role, content, meta_json, created_at FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
                (conv_id,),
            ).fetchall()
        out = dict(row)
        out["messages"] = [
            {
                "id": m["id"],
                "role": m["role"],
                "content": m["content"],
                "meta": json.loads(m["meta_json"] or "{}"),
                "created_at": m["created_at"],
            }
            for m in msgs
        ]
        return out

    def rename_conversation(self, conv_id: str, title: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title.strip()[:120] or "Conversation", time.time(), conv_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_conversation(self, conv_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def add_message(self, conv_id: str, role: str, content: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        mid = uuid.uuid4().hex[:12]
        now = time.time()
        meta_json = json.dumps(meta or {})
        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            if not exists:
                self._conn.execute(
                    "INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (conv_id, content.strip()[:48] or "Conversation", now, now),
                )
            self._conn.execute(
                "INSERT INTO messages(id, conversation_id, role, content, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (mid, conv_id, role, content, meta_json, now),
            )
            # Auto-title new conversations from the first user message
            if role == "user":
                count = self._conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,)
                ).fetchone()[0]
                if count <= 2:
                    snippet = " ".join(content.strip().split())[:52]
                    if snippet:
                        self._conn.execute(
                            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                            (snippet, now, conv_id),
                        )
            self._conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
            self._conn.commit()
        return {"id": mid, "conversation_id": conv_id, "role": role, "content": content, "meta": meta or {}, "created_at": now}

    def recent_messages(self, conv_id: str, limit: int = 20) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT role, content FROM (
                    SELECT role, content, created_at FROM messages
                    WHERE conversation_id = ?
                    ORDER BY created_at DESC LIMIT ?
                ) ORDER BY created_at ASC
                """,
                (conv_id, limit),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    # ------------------------------------------------------------- reminders
    def add_reminder(self, title: str, due_at: float | None = None, kind: str = "reminder", notes: str = "") -> dict[str, Any]:
        rid = uuid.uuid4().hex[:10]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO reminders(id, title, due_at, kind, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (rid, title.strip()[:160], due_at, kind, notes.strip()[:500], now),
            )
            self._conn.commit()
        return {"id": rid, "title": title, "due_at": due_at, "kind": kind, "notes": notes, "completed": False, "triggered": False, "created_at": now}

    def list_reminders(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders ORDER BY completed ASC, COALESCE(due_at, 9e18) ASC, created_at DESC"
            ).fetchall()
        return [
            {
                **dict(r),
                "completed": bool(r["completed"]),
                "triggered": bool(r["triggered"]),
            }
            for r in rows
        ]

    def update_reminder(self, rid: str, *, completed: bool | None = None, triggered: bool | None = None) -> bool:
        parts, vals = [], []
        if completed is not None:
            parts.append("completed = ?")
            vals.append(1 if completed else 0)
        if triggered is not None:
            parts.append("triggered = ?")
            vals.append(1 if triggered else 0)
        if not parts:
            return False
        vals.append(rid)
        with self._lock:
            cur = self._conn.execute(f"UPDATE reminders SET {', '.join(parts)} WHERE id = ?", vals)
            self._conn.commit()
            return cur.rowcount > 0

    def delete_reminder(self, rid: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM reminders WHERE id = ?", (rid,))
            self._conn.commit()
            return cur.rowcount > 0

    def due_reminders(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE completed = 0 AND triggered = 0 AND due_at IS NOT NULL AND due_at <= ?",
                (ts,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------------- notes
    def add_note(self, title: str, content: str = "", kind: str = "note") -> dict[str, Any]:
        nid = uuid.uuid4().hex[:10]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes(id, title, content, kind, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (nid, title.strip()[:160], content, kind, now, now),
            )
            self._conn.commit()
        return {"id": nid, "title": title, "content": content, "kind": kind, "completed": False, "created_at": now, "updated_at": now}

    def list_notes(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if kind:
                rows = self._conn.execute("SELECT * FROM notes WHERE kind = ? ORDER BY completed ASC, updated_at DESC", (kind,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM notes ORDER BY completed ASC, updated_at DESC").fetchall()
        return [{**dict(r), "completed": bool(r["completed"])} for r in rows]

    def update_note(self, nid: str, *, title: str | None = None, content: str | None = None, completed: bool | None = None) -> bool:
        parts, vals = ["updated_at = ?"], [time.time()]
        if title is not None:
            parts.append("title = ?")
            vals.append(title[:160])
        if content is not None:
            parts.append("content = ?")
            vals.append(content)
        if completed is not None:
            parts.append("completed = ?")
            vals.append(1 if completed else 0)
        vals.append(nid)
        with self._lock:
            cur = self._conn.execute(f"UPDATE notes SET {', '.join(parts)} WHERE id = ?", vals)
            self._conn.commit()
            return cur.rowcount > 0

    def delete_note(self, nid: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM notes WHERE id = ?", (nid,))
            self._conn.commit()
            return cur.rowcount > 0

    # --------------------------------------------------------- notifications
    def add_notification(self, title: str, body: str, level: str = "info") -> dict[str, Any]:
        nid = uuid.uuid4().hex[:10]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO notifications(id, title, body, level, created_at) VALUES (?, ?, ?, ?, ?)",
                (nid, title[:120], body[:500], level, now),
            )
            self._conn.execute(
                "DELETE FROM notifications WHERE id NOT IN (SELECT id FROM notifications ORDER BY created_at DESC LIMIT 200)"
            )
            self._conn.commit()
        return {"id": nid, "title": title, "body": body, "level": level, "read": False, "created_at": now}

    def list_notifications(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM notifications ORDER BY created_at DESC LIMIT 100").fetchall()
        return [{**dict(r), "read": bool(r["read"])} for r in rows]

    def mark_notifications_read(self) -> None:
        with self._lock:
            self._conn.execute("UPDATE notifications SET read = 1")
            self._conn.commit()

    def clear_notifications(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM notifications")
            self._conn.commit()

    # ------------------------------------------------------------- audit log
    def log_audit(self, category: str, action: str, status: str, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_log(category, action, status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (category[:40], action[:80], status[:24], detail[:400], time.time()),
            )
            self._conn.execute(
                "DELETE FROM audit_log WHERE id NOT IN (SELECT id FROM audit_log ORDER BY id DESC LIMIT 300)"
            )
            self._conn.commit()

    def list_audit(self, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, category, action, status, detail, created_at FROM audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(300, limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------- permissions
    def get_permissions(self) -> dict[str, bool]:
        with self._lock:
            rows = self._conn.execute("SELECT name, granted FROM permissions").fetchall()
        return {r["name"]: bool(r["granted"]) for r in rows}

    def set_permission(self, name: str, granted: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO permissions(name, granted, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET granted = excluded.granted, updated_at = excluded.updated_at",
                (name, 1 if granted else 0, time.time()),
            )
            self._conn.commit()

    # --------------------------------------------------------------- plugins
    def get_plugin_state(self, plugin_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM plugins WHERE id = ?", (plugin_id,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "enabled": bool(row["enabled"]),
            "approved": bool(row["approved"]),
            "config": json.loads(row["config_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def set_plugin_state(self, plugin_id: str, *, enabled: bool, approved: bool, config: dict[str, Any] | None = None) -> None:
        cfg_json = json.dumps(config or {})
        with self._lock:
            self._conn.execute(
                "INSERT INTO plugins(id, enabled, approved, config_json, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET enabled = excluded.enabled, approved = excluded.approved, "
                "config_json = excluded.config_json, updated_at = excluded.updated_at",
                (plugin_id, 1 if enabled else 0, 1 if approved else 0, cfg_json, time.time()),
            )
            self._conn.commit()
