"""SQLite 資料庫（對應作業 4 領域模型）。

資料表：users、sessions、bindings（ExternalBinding）、meetings（含逐字稿、摘要）、tasks、deliveries（DeliveryRecord）、line_sources
伺服器重啟後資料都還在；處理到一半的會議會標記為失敗，可以按「重新處理」接著做。
"""
import json
import sqlite3
import time
import uuid
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    calendar_token TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
-- ExternalBinding：channel = 'line' 或 'calendar'
CREATE TABLE IF NOT EXISTS bindings (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    provider TEXT NOT NULL,          -- line: 'line'；calendar: 'google' 或 'ics'
    target TEXT NOT NULL DEFAULT '', -- LINE 的 user/group ID；Google 的 calendarId
    label TEXT NOT NULL DEFAULT '',
    refresh_token TEXT NOT NULL DEFAULT '',
    access_token TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL DEFAULT 0,
    bound_at REAL NOT NULL,
    PRIMARY KEY (user_id, channel)
);
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    title_auto INTEGER NOT NULL DEFAULT 0,  -- 1 = 使用者沒填標題，摘要完成後用 AI 產生的主題
    meeting_date TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    audio_path TEXT NOT NULL DEFAULT '',
    hint TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'WAITING',  -- WAITING / RECOGNIZING / SUMMARIZING / COMPLETED / FAILED
    stage TEXT NOT NULL DEFAULT '等待中',
    progress REAL NOT NULL DEFAULT 0,
    error TEXT,
    segments_json TEXT NOT NULL DEFAULT '[]',
    transcript TEXT NOT NULL DEFAULT '',
    summary_json TEXT,
    created_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    due_date TEXT,                         -- YYYY-MM-DD；逐字稿沒提到就是 NULL
    status TEXT NOT NULL DEFAULT 'todo',   -- todo / doing / done
    source TEXT NOT NULL DEFAULT 'ai',     -- ai / manual
    calendar_event_id TEXT NOT NULL DEFAULT '',
    calendar_synced_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
-- DeliveryRecord：kind = 'line' 或 'calendar'
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING / SENDING / SUCCESS / FAILED
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    detail TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    seen INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS line_sources (
    source_id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    last_text TEXT NOT NULL DEFAULT '',
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meetings_user ON meetings(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, status, due_date);
CREATE INDEX IF NOT EXISTS idx_deliveries_meeting ON deliveries(meeting_id, created_at);
"""

_conn: sqlite3.Connection | None = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA foreign_keys = ON")
        _conn.execute("PRAGMA journal_mode = WAL")
        _conn.executescript(SCHEMA)
    return _conn


def close() -> None:
    global _conn
    if _conn is not None:
        _conn.close()
        _conn = None


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def now() -> float:
    return time.time()


def one(sql: str, *args: Any) -> dict | None:
    row = conn().execute(sql, args).fetchone()
    return dict(row) if row else None


def all_(sql: str, *args: Any) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def run(sql: str, *args: Any) -> int:
    return conn().execute(sql, args).rowcount


def insert(table: str, row: dict) -> None:
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn().execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))


def update(table: str, key: str, key_value: Any, fields: dict) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn().execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", (*fields.values(), key_value))


def loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
