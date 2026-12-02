"""Tamper-evident, hash-chained audit log.

Each row's hash = SHA-256 over (prev_hash + canonical row content). Editing or deleting
any row breaks every later hash, which verify_chain() detects.
"""
from __future__ import annotations

import hashlib
from typing import Any

from ctower.core import db

GENESIS = "0" * 64


def compute_hash(prev_hash: str, ts: str, actor: str, actor_role: str, module: str,
                 event_type: str, entity_type: str | None, entity_id: str | None,
                 payload_json: str) -> str:
    material = db.dumps([prev_hash, ts, actor, actor_role, module, event_type,
                         entity_type, entity_id, payload_json])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def append(actor: str, actor_role: str, module: str, event_type: str,
           entity_type: str | None = None, entity_id: str | None = None,
           payload: Any = None) -> dict:
    ts = db.now_iso()
    payload_json = db.dumps(payload if payload is not None else {})
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")  # serialise writers so the chain never forks
        last = conn.execute("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = last["hash"] if last else GENESIS
        h = compute_hash(prev_hash, ts, actor, actor_role, module, event_type,
                         entity_type, entity_id, payload_json)
        cur = conn.execute(
            "INSERT INTO audit_log(ts, actor, actor_role, module, event_type, entity_type, entity_id,"
            " payload_json, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ts, actor, actor_role, module, event_type, entity_type, entity_id, payload_json, prev_hash, h),
        )
        seq = cur.lastrowid
    return {"seq": seq, "ts": ts, "actor": actor, "actor_role": actor_role, "module": module,
            "event_type": event_type, "entity_type": entity_type, "entity_id": entity_id,
            "payload": payload if payload is not None else {}, "prev_hash": prev_hash, "hash": h}


def verify_chain() -> dict:
    prev = GENESIS
    checked = 0
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY seq ASC").fetchall()
    for r in rows:
        checked += 1
        if r["prev_hash"] != prev:
            return {"ok": False, "checked": checked, "first_bad_seq": r["seq"],
                    "reason": "prev_hash does not match previous row (row deleted or reordered)"}
        expected = compute_hash(r["prev_hash"], r["ts"], r["actor"], r["actor_role"], r["module"],
                                r["event_type"], r["entity_type"], r["entity_id"], r["payload_json"])
        if expected != r["hash"]:
            return {"ok": False, "checked": checked, "first_bad_seq": r["seq"],
                    "reason": "row content does not match its hash (row edited)"}
        prev = r["hash"]
    return {"ok": True, "checked": checked, "first_bad_seq": None, "reason": None}


def _rows_to_events(rows) -> list[dict]:
    return [db.row_to_dict(r, ["payload"]) for r in rows]


def list_events(module: str | None = None, entity_type: str | None = None,
                entity_id: str | None = None, event_type: str | None = None,
                limit: int = 500) -> list[dict]:
    sql = "SELECT * FROM audit_log WHERE 1=1"
    args: list[Any] = []
    for col, val in (("module", module), ("entity_type", entity_type),
                     ("entity_id", entity_id), ("event_type", event_type)):
        if val is not None:
            sql += f" AND {col} = ?"
            args.append(val)
    sql += " ORDER BY seq DESC LIMIT ?"
    args.append(limit)
    with db.connect() as conn:
        return _rows_to_events(conn.execute(sql, args).fetchall())


def events_for_entities(refs: list[tuple[str, str]]) -> list[dict]:
    """All events touching any (entity_type, entity_id) in refs, oldest first."""
    if not refs:
        return []
    clauses = " OR ".join(["(entity_type = ? AND entity_id = ?)"] * len(refs))
    args: list[Any] = [x for ref in refs for x in ref]
    with db.connect() as conn:
        rows = conn.execute(f"SELECT * FROM audit_log WHERE {clauses} ORDER BY seq ASC", args).fetchall()
    return _rows_to_events(rows)
