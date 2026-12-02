"""Versioned, governed configuration registry.

Thresholds live here (not in code). v1 is seeded from config/seed_config.yaml; every later change is
a Tier-2 `config.change_bundle` approval request. Rows: active | proposed | superseded | rejected.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ctower.core import approvals, audit, db

SEED_PATH: Path = db.PROJECT_ROOT / "config" / "seed_config.yaml"
ACTION = "config.change_bundle"
MODULE = "regulatory"


def _row(r) -> dict:
    d = db.row_to_dict(r, ["value"])
    return d


def seed_from_yaml(path: str | Path | None = None) -> list[str]:
    """Insert v1 (active) for every key not yet in the registry. Idempotent. Returns keys seeded."""
    p = Path(path) if path else SEED_PATH
    with open(p, "r", encoding="utf-8") as fh:
        seed = yaml.safe_load(fh) or {}
    seeded: list[str] = []
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = {r["key"] for r in conn.execute("SELECT DISTINCT key FROM config_values").fetchall()}
        for key, spec in seed.items():
            if key in existing:
                continue
            spec = spec if isinstance(spec, dict) else {"value": spec}
            conn.execute(
                "INSERT INTO config_values(key, version, value_json, status, description, proposed_by,"
                " approval_request_id, source_ref, created_ts, activated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, 1, db.dumps(spec.get("value")), "active", spec.get("description"), "system", None,
                 spec.get("source_ref"), now, now))
            seeded.append(key)
    for key in seeded:
        spec = seed[key] if isinstance(seed[key], dict) else {"value": seed[key]}
        audit.append("system", "system", MODULE, "config_seeded", "config", key,
                     {"key": key, "version": 1, "value": spec.get("value"), "source_ref": spec.get("source_ref")})
    return seeded


def _active_row(conn, key: str):
    return conn.execute("SELECT * FROM config_values WHERE key = ? AND status = 'active'"
                        " ORDER BY version DESC LIMIT 1", (key,)).fetchone()


def get(key: str) -> Any:
    """Active value of key. KeyError if unknown."""
    with db.connect() as conn:
        r = _active_row(conn, key)
    if r is None:
        raise KeyError(f"Unknown config key: {key}")
    return db.loads(r["value_json"])


def get_all_active() -> dict[str, dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM config_values WHERE status = 'active' ORDER BY key").fetchall()
    return {r["key"]: {"value": db.loads(r["value_json"]), "version": r["version"],
                       "description": r["description"], "source_ref": r["source_ref"]} for r in rows}


def active_versions() -> dict[str, int]:
    return {k: v["version"] for k, v in get_all_active().items()}


def history(key: str | None = None) -> list[dict]:
    """All rows (value parsed into 'value'), ordered by key then version."""
    sql = "SELECT * FROM config_values"
    args: list[Any] = []
    if key is not None:
        sql += " WHERE key = ?"
        args.append(key)
    sql += " ORDER BY key, version"
    with db.connect() as conn:
        return [_row(r) for r in conn.execute(sql, args).fetchall()]


def get_version(key: str, version: int) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM config_values WHERE key = ? AND version = ?", (key, int(version))).fetchone()
    return _row(r) if r else None


def propose_changes(changes: list[dict], *, requested_by: str, requested_by_role: str,
                    source_ref: str | None = None, links: list[dict] | None = None,
                    ai_recommendation: Any = None, evidence: Any = None,
                    requester_reason: str | None = None) -> dict:
    """Create proposed rows + ONE Tier-2 `config.change_bundle` approval request. Returns the request."""
    if not changes:
        raise ValueError("No changes proposed.")
    now = db.now_iso()
    items: list[dict] = []
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ch in changes:
            key = ch.get("key")
            active = _active_row(conn, key) if key else None
            if active is None:
                raise ValueError(f"Unknown config key: {key}")
            old_value = db.loads(active["value_json"])
            new_value = ch.get("new_value")
            if db.dumps(old_value) == db.dumps(new_value):
                continue  # no-op change
            version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM config_values WHERE key = ?",
                                   (key,)).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO config_values(key, version, value_json, status, description, proposed_by,"
                " approval_request_id, source_ref, created_ts, activated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, version, db.dumps(new_value), "proposed", active["description"], requested_by, None,
                 source_ref or active["source_ref"], now, None))
            items.append({"key": key, "old_value": old_value, "new_value": new_value,
                          "config_row_id": cur.lastrowid, "version": version,
                          "justification": ch.get("justification", "")})
    if not items:
        raise ValueError("All proposed changes equal the current active values (nothing to change).")

    all_links = [{"type": "config", "id": f"{it['key']}@v{it['version']}", "rel": "proposes"} for it in items]
    all_links += list(links or [])
    summary = "; ".join(f"{it['key']}: {it['old_value']} -> {it['new_value']}" for it in items)
    try:
        req = approvals.create_request(
            module=MODULE, action_type=ACTION,
            title=f"Config change bundle ({len(items)} change{'s' if len(items) != 1 else ''})"
                  + (f" from {source_ref}" if source_ref else ""),
            summary=summary, payload={"changes": items, "source_ref": source_ref},
            requested_by=requested_by, requested_by_role=requested_by_role,
            ai_recommendation=ai_recommendation, evidence=evidence, links=all_links,
            requester_reason=requester_reason)
    except Exception:
        with db.connect() as conn:
            conn.execute(f"DELETE FROM config_values WHERE id IN ({','.join('?' * len(items))})",
                         [it["config_row_id"] for it in items])
        raise
    with db.connect() as conn:
        conn.execute(f"UPDATE config_values SET approval_request_id = ? WHERE id IN ({','.join('?' * len(items))})"
                     " AND approval_request_id IS NULL",
                     [req["id"]] + [it["config_row_id"] for it in items])
    for it in items:
        audit.append(requested_by, req["requested_by_role"], MODULE, "config_proposed", "config", it["key"],
                     {"key": it["key"], "version": it["version"], "old_value": it["old_value"],
                      "new_value": it["new_value"], "justification": it["justification"],
                      "approval_request_id": req["id"]})
    return approvals.get_request(req["id"]) or req


def _activate(request: dict) -> dict:
    changes = (request.get("payload") or {}).get("changes", [])
    now = db.now_iso()
    activated = []
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ch in changes:
            row = conn.execute("SELECT * FROM config_values WHERE id = ?", (ch["config_row_id"],)).fetchone()
            if row is None or row["status"] != "proposed":
                raise ValueError(f"Config row {ch['config_row_id']} ({ch['key']}) is not in 'proposed' state.")
            conn.execute("UPDATE config_values SET status = 'superseded' WHERE key = ? AND status = 'active'",
                         (ch["key"],))
            conn.execute("UPDATE config_values SET status = 'active', activated_ts = ?, approval_request_id = ?"
                         " WHERE id = ?", (now, request["id"], ch["config_row_id"]))
            activated.append({"key": ch["key"], "version": ch["version"], "old_value": ch["old_value"],
                              "new_value": ch["new_value"]})
    for a in activated:
        audit.append("system", "system", MODULE, "config_activated", "config", a["key"],
                     {**a, "approval_request_id": request["id"]})
    return {"activated": activated}


def _reject(request: dict) -> dict:
    changes = (request.get("payload") or {}).get("changes", [])
    ids = [ch["config_row_id"] for ch in changes]
    if ids:
        with db.connect() as conn:
            conn.execute(f"UPDATE config_values SET status = 'rejected' WHERE status = 'proposed' AND id IN"
                         f" ({','.join('?' * len(ids))})", ids)
    for ch in changes:
        audit.append("system", "system", MODULE, "config_rejected", "config", ch["key"],
                     {"key": ch["key"], "version": ch["version"], "new_value": ch["new_value"],
                      "approval_request_id": request["id"]})
    return {"rejected": [{"key": ch["key"], "version": ch["version"]} for ch in changes]}


approvals.register_handler(ACTION, _activate)
approvals.register_reject_handler(ACTION, _reject)
