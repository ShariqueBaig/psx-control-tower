"""System state and the AI kill switch.

Disabling AI is instant (sys_admin / risk_officer). Re-enabling is a Tier-2 `system.enable_ai` request.
"""
from __future__ import annotations

from typing import Any

from ctower.core import approvals, audit, db, policy, users

AI_KEY = "ai_enabled"
KILL_SWITCH_ROLES = {"sys_admin", "risk_officer"}
MODULE = "system"


def get_state(key: str, default: Any = None) -> Any:
    with db.connect() as conn:
        r = conn.execute("SELECT value_json FROM system_state WHERE key = ?", (key,)).fetchone()
    return default if r is None else db.loads(r["value_json"])


def get_state_record(key: str) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM system_state WHERE key = ?", (key,)).fetchone()
    return db.row_to_dict(r, ["value"]) if r else None


def set_state(key: str, value: Any, updated_by: str) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO system_state(key, value_json, updated_ts, updated_by) VALUES (?,?,?,?)"
                     " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,"
                     " updated_ts = excluded.updated_ts, updated_by = excluded.updated_by",
                     (key, db.dumps(value), db.now_iso(), updated_by))


def is_ai_enabled() -> bool:
    return bool(get_state(AI_KEY, True))


def disable_ai(user_id: str, reason: str) -> dict:
    """Kill switch: instant, no second approval. Raises PermissionError / ValueError on violations."""
    role = users.role_of(user_id)
    if not users.is_human(user_id) or role not in KILL_SWITCH_ROLES:
        raise PermissionError(f"Only {' / '.join(sorted(KILL_SWITCH_ROLES))} may use the kill switch "
                              f"(user '{user_id}' has role '{role}').")
    r = (reason or "").strip()
    if len(r) < policy.min_reason_length():
        raise ValueError(f"A reason of at least {policy.min_reason_length()} characters is required.")
    was = is_ai_enabled()
    set_state(AI_KEY, False, user_id)
    audit.append(user_id, role, MODULE, "kill_switch_toggled", "system", AI_KEY,
                 {"ai_enabled": False, "previous": was, "reason": r})
    return {"ai_enabled": False, "updated_by": user_id}


def request_enable_ai(user_id: str, reason: str) -> dict:
    """File a Tier-2 `system.enable_ai` request (filer = maker; a second human must approve)."""
    if is_ai_enabled():
        raise ValueError("AI is already enabled.")
    return approvals.create_request(
        module=MODULE, action_type="system.enable_ai", title="Re-enable AI agents",
        summary="Turn the AI kill switch back off so AI agents may analyse and draft again.",
        payload={"ai_enabled": True}, requested_by=user_id,
        requested_by_role=users.role_of(user_id) or "", requester_reason=reason,
        links=[{"type": "system", "id": AI_KEY, "rel": "changes"}])


def _enable_handler(request: dict) -> dict:
    set_state(AI_KEY, True, f"approval:{request['id']}")
    approvers = [d["user_id"] for d in request.get("decisions", []) if d["decision"] == "approve"]
    audit.append("system", "system", MODULE, "kill_switch_toggled", "system", AI_KEY,
                 {"ai_enabled": True, "approval_request_id": request["id"], "approved_by": approvers})
    return {"ai_enabled": True}


approvals.register_handler("system.enable_ai", _enable_handler)
