from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class HubStore:
    """Lightweight SQLite store for chat history, daily snapshots, and dedup."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);

                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def add_message(self, chat_id: str, role: str, content: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (chat_id, role, content, now),
            )

    def recent_messages(self, chat_id: str, limit: int = 10) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content FROM (
                    SELECT id, role, content FROM messages
                    WHERE chat_id = ?
                    ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (chat_id, limit),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in rows]

    def clear_chat(self, chat_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))

    def set_kv(self, key: str, value: Any) -> None:
        now = datetime.now(timezone.utc).isoformat()
        raw = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, raw, now),
            )

    def get_kv(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        return json.loads(row["value"])

    def save_daily_premarket(self, date_str: str, snapshot: dict[str, Any], card_md: str) -> None:
        self.set_kv(
            f"daily_premarket:{date_str}",
            {"date": date_str, "snapshot": snapshot, "card_md": card_md},
        )
        self.set_kv("latest_snapshot", snapshot)

    def get_daily_premarket(self, date_str: str) -> dict[str, Any] | None:
        return self.get_kv(f"daily_premarket:{date_str}")

    def save_daily_aftermarket(self, date_str: str, snapshot: dict[str, Any], card_md: str) -> None:
        self.set_kv(
            f"daily_aftermarket:{date_str}",
            {"date": date_str, "snapshot": snapshot, "card_md": card_md},
        )
        self.set_kv("latest_aftermarket_snapshot", snapshot)

    def get_daily_aftermarket(self, date_str: str) -> dict[str, Any] | None:
        return self.get_kv(f"daily_aftermarket:{date_str}")
