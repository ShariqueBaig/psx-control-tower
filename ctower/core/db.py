"""SQLite storage for the Control Tower.

The DB lives outside OneDrive by default (OneDrive file locking breaks SQLite).
Override with env var CTOWER_DB (tests point it at a temp file).
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[2]

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    module TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_type TEXT,
    entity_id TEXT,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_entity ON audit_log(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS approval_requests(
    id TEXT PRIMARY KEY,
    created_ts TEXT NOT NULL,
    updated_ts TEXT NOT NULL,
    module TEXT NOT NULL,
    action_type TEXT NOT NULL,
    tier INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    payload_json TEXT,
    ai_recommendation_json TEXT,
    evidence_json TEXT,
    links_json TEXT,
    requested_by TEXT NOT NULL,
    requested_by_role TEXT NOT NULL,
    status TEXT NOT NULL,
    is_canary INTEGER NOT NULL DEFAULT 0,
    canary_note TEXT,
    result_json TEXT
);

CREATE TABLE IF NOT EXISTS approval_decisions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL REFERENCES approval_requests(id),
    ts TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_values(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    value_json TEXT NOT NULL,
    status TEXT NOT NULL,            -- active | proposed | superseded | rejected
    description TEXT,
    proposed_by TEXT,
    approval_request_id TEXT,
    source_ref TEXT,
    created_ts TEXT NOT NULL,
    activated_ts TEXT
);

CREATE TABLE IF NOT EXISTS cases(
    id TEXT PRIMARY KEY,
    module TEXT NOT NULL,            -- surveillance | kyc | regulatory
    case_type TEXT NOT NULL,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT,
    data_json TEXT,
    links_json TEXT,
    created_ts TEXT NOT NULL,
    updated_ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls(
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    module TEXT NOT NULL,
    purpose TEXT NOT NULL,
    actor TEXT NOT NULL,
    mode TEXT NOT NULL,              -- live | mock | fallback_mock | blocked
    model TEXT,
    redacted_input TEXT,
    output TEXT,
    redactions INTEGER DEFAULT 0,
    latency_ms INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS system_state(
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_ts TEXT NOT NULL,
    updated_by TEXT
);
"""


def get_db_path() -> Path:
    env = os.environ.get("CTOWER_DB")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".ctower")
    return Path(base) / "ctower" / "ctower.db"


def connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def reset_db() -> None:
    """Empty the database and recreate the schema. Demo/test use only.

    Tables are dropped in place rather than deleting the file: on Windows a file that any
    connection (this app, a second browser session, a DB viewer) still holds cannot be deleted,
    which made "Reset demo" fail live with WinError 32."""
    get_db_path().parent.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        names = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        for name in names:
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
        if conn.execute("SELECT name FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone():
            conn.execute("DELETE FROM sqlite_sequence")
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()
    init_db()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def dumps(obj: Any) -> str:
    """Canonical JSON (stable key order) — used for hashing and storage."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def loads(s: str | None) -> Any:
    if s is None or s == "":
        return None
    return json.loads(s)


def row_to_dict(row: sqlite3.Row | None, json_fields: Iterable[str] = ()) -> dict | None:
    """Convert a Row to dict. Columns named '<x>_json' listed in json_fields are parsed into key '<x>'."""
    if row is None:
        return None
    d = dict(row)
    for f in json_fields:
        col = f"{f}_json"
        if col in d:
            d[f] = loads(d.pop(col))
    return d
