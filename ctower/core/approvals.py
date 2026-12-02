"""Approval queue with risk tiers and maker-checker.

AI agents (agent:*) may only FILE requests, and only while AI is enabled (kill switch not used).
Effects (registered handlers) run only once the required number of distinct human approvals is
reached AND, for cross-entity actions (policy `required_entities`), the approvers jointly cover
every listed entity. Tier 3 actions are blocked outright. The requester (or a sys_admin) may
withdraw an open request (e.g. a superseded AI recommendation).
"""
from __future__ import annotations

from typing import Any, Callable

from ctower.core import audit, db, llm_gateway, policy, users

OPEN_STATUSES = ("pending", "awaiting_second_approval")
FINAL_STATUSES = ("executed", "rejected", "execution_failed", "canary_failed", "canary_passed", "withdrawn")
TIER3_REASON = "Tier 3: prohibited for AI/this system; perform manually in source system"
AI_DISABLED_REASON = "AI disabled (kill switch)"
BOTH_ENTITIES = "Both"
WITHDRAW_ROLES = {"sys_admin"}

_JSON_FIELDS = ["payload", "ai_recommendation", "evidence", "links", "result"]

Handler = Callable[[dict], Any]
_HANDLERS: dict[str, Handler] = {}
_REJECT_HANDLERS: dict[str, Handler] = {}


class ProhibitedActionError(Exception):
    """Raised when a Tier-3 (prohibited) action is requested."""


class ApprovalError(Exception):
    """A governance rule was violated (message is user-facing)."""


class AIDisabledError(llm_gateway.AIDisabledError, ApprovalError):
    """An AI agent tried to file a request while the AI kill switch is on (AI disabled).

    Subclass of llm_gateway.AIDisabledError (modules already fall back to manual mode on it) and of
    ApprovalError (UI shows the message like any other governance refusal).
    """


# ---------------------------------------------------------------- handler registry
def register_handler(action_type: str, fn: Handler) -> None:
    """fn(request: dict) -> dict result. Runs once the request is fully approved."""
    _HANDLERS[action_type] = fn


def register_reject_handler(action_type: str, fn: Handler) -> None:
    """fn(request: dict) -> Any. Runs when the request is rejected."""
    _REJECT_HANDLERS[action_type] = fn


def get_handler(action_type: str) -> Handler | None:
    return _HANDLERS.get(action_type)


# ---------------------------------------------------------------- helpers
def _min_reason() -> int:
    return policy.min_reason_length()


def _check_reason(reason: str | None, what: str = "A reason") -> str:
    r = (reason or "").strip()
    n = _min_reason()
    if len(r) < n:
        raise ApprovalError(f"{what} of at least {n} characters is required (got {len(r)}).")
    return r


def _required_entities_for(action_type: str) -> list[str]:
    try:
        return policy.required_entities(action_type)
    except KeyError:
        return []


def _load(conn, request_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM approval_requests WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        return None
    d = db.row_to_dict(row, _JSON_FIELDS)
    d["is_canary"] = bool(d["is_canary"])
    d["decisions"] = [dict(r) for r in conn.execute(
        "SELECT * FROM approval_decisions WHERE request_id = ? ORDER BY id ASC", (request_id,)).fetchall()]
    d["required_entities"] = _required_entities_for(d["action_type"])
    d["missing_entities"] = _missing(d["required_entities"], d["decisions"])
    return d


def _approve_count(decisions: list[dict]) -> int:
    return len({d["user_id"] for d in decisions
                if d["decision"] == "approve" and users.is_human(d["user_id"])})


def _entity_of(user_id: str | None) -> str | None:
    u = users.DEMO_USERS.get(user_id or "")
    return u.get("entity") if u else None


def _covers(user_id: str | None, entity: str) -> bool:
    e = _entity_of(user_id)
    return e is not None and (e == entity or e == BOTH_ENTITIES)


def _missing(required: list[str], decisions: list[dict]) -> list[str]:
    approvers = {d["user_id"] for d in decisions
                 if d["decision"] == "approve" and users.is_human(d["user_id"])}
    return [e for e in required if not any(_covers(u, e) for u in approvers)]


def missing_entities(request: dict) -> list[str]:
    """Entities (policy `required_entities`) not yet covered by a human approval on `request`
    (the maker's filing counts). Users with entity "Both" cover every entity. [] = nothing missing."""
    return _missing(_required_entities_for(request["action_type"]), request.get("decisions") or [])


def _complete(action_type: str, decisions: list[dict]) -> bool:
    """True when the sign-off count AND the cross-entity rule are both satisfied."""
    required = policy.required_signoffs(action_type) or 0
    return (_approve_count(decisions) >= required
            and not _missing(_required_entities_for(action_type), decisions))


def _set_status(request_id: str, status: str, result: Any = None, set_result: bool = False) -> None:
    with db.connect() as conn:
        if set_result:
            conn.execute("UPDATE approval_requests SET status = ?, result_json = ?, updated_ts = ? WHERE id = ?",
                         (status, db.dumps(result), db.now_iso(), request_id))
        else:
            conn.execute("UPDATE approval_requests SET status = ?, updated_ts = ? WHERE id = ?",
                         (status, db.now_iso(), request_id))


def _actor_role(actor: str) -> str:
    return users.role_of(actor) or "system"


# ---------------------------------------------------------------- queries
def get_request(request_id: str) -> dict | None:
    with db.connect() as conn:
        return _load(conn, request_id)


def _can_decide(req: dict, user_id: str) -> str | None:
    """None if user_id may decide req now, else a user-facing reason why not."""
    if req["status"] not in OPEN_STATUSES:
        return f"Request {req['id']} is not open (status: {req['status']})."
    if users.is_agent(user_id):
        return "AI agents cannot approve or reject requests; only humans can decide."
    if not users.is_human(user_id):
        return f"Unknown user '{user_id}'."
    role = users.role_of(user_id)
    try:
        allowed = policy.get_action(req["action_type"])["approver_roles"]
    except KeyError:
        return f"Action '{req['action_type']}' is no longer defined in policy."
    if role not in allowed:
        return (f"Role '{role}' is not allowed to decide '{req['action_type']}' "
                f"(allowed: {', '.join(allowed) or 'none'}).")
    if user_id == req["requested_by"]:
        return "The requester cannot approve or reject their own request (maker-checker)."
    if any(d["user_id"] == user_id for d in req.get("decisions", [])):
        return "You have already recorded a decision on this request; a second sign-off must come from a different person."
    return None


def _approval_useful(req: dict, user_id: str) -> bool:
    """Would an approval by user_id move the request towards completion?

    False only for cross-entity requests where the user does not cover a missing entity and the
    sign-off count is (or would be) reached anyway, so only the missing entity can complete it.
    """
    missing = missing_entities(req)
    if not missing:
        return True
    if any(_covers(user_id, e) for e in missing):
        return True
    required = policy.required_signoffs(req["action_type"]) or 0
    return _approve_count(req.get("decisions") or []) + 1 < required


def can_decide(request: dict, user_id: str) -> str | None:
    """UI helper: None if user_id may decide `request` now (the rules decide() enforces), else the
    user-facing reason why not."""
    return _can_decide(request, user_id)


def is_eligible(request: dict, user_id: str) -> bool:
    """Queue helper behind list_requests(eligible_for=...) / pending_count_for(): the user may decide
    the request AND their sign-off can still matter. A cross-entity request that only the missing
    entity can complete is listed for that entity's approvers only (others may still reject it)."""
    return _can_decide(request, user_id) is None and _approval_useful(request, user_id)


def list_requests(status: str | list[str] | None = None, module: str | None = None,
                  eligible_for: str | None = None, include_canaries: bool = True) -> list[dict]:
    """Requests newest first. eligible_for=user_id → only open requests that user may decide now
    and whose sign-off can still matter (see is_eligible)."""
    sql = "SELECT id FROM approval_requests WHERE 1=1"
    args: list[Any] = []
    if status is not None:
        statuses = [status] if isinstance(status, str) else list(status)
        if not statuses:
            return []
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        args += statuses
    if module is not None:
        sql += " AND module = ?"
        args.append(module)
    if not include_canaries:
        sql += " AND is_canary = 0"
    if eligible_for is not None:
        sql += f" AND status IN ({','.join('?' * len(OPEN_STATUSES))})"
        args += list(OPEN_STATUSES)
    sql += " ORDER BY created_ts DESC, rowid DESC"
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute(sql, args).fetchall()]
        reqs = [_load(conn, i) for i in ids]
    if eligible_for is not None:
        reqs = [r for r in reqs if is_eligible(r, eligible_for)]
    return reqs


def pending_count_for(user_id: str) -> int:
    return len(list_requests(eligible_for=user_id))


def redact_for_viewer(request: dict | None, user_id: str | None) -> dict | None:
    """Hide canary markers unless the viewer's role may see canaries (auditor / sys_admin)."""
    if request is None:
        return None
    if users.role_of(user_id) in policy.canary_visible_roles():
        return request
    r = dict(request)
    r.pop("is_canary", None)
    r.pop("canary_note", None)
    return r


# ---------------------------------------------------------------- execution
def _finalize_approved(request_id: str, triggered_by: str) -> dict:
    req = get_request(request_id)
    if req["is_canary"]:
        _set_status(request_id, "canary_failed")
        audit.append(triggered_by, _actor_role(triggered_by), req["module"], "canary_failed",
                     "approval_request", request_id,
                     {"action_type": req["action_type"], "approved_by": [d["user_id"] for d in req["decisions"]
                                                                          if d["decision"] == "approve"],
                      "note": "Known-bad request was approved; handler NOT executed."})
        return get_request(request_id)
    handler = _HANDLERS.get(req["action_type"])
    try:
        result = handler(req) if handler else {"note": "no handler registered"}
        if result is None:
            result = {}
    except Exception as exc:  # noqa: BLE001 - any handler failure is recorded, not raised
        err = {"error": f"{type(exc).__name__}: {exc}"}
        _set_status(request_id, "execution_failed", err, set_result=True)
        audit.append("system", "system", req["module"], "execution_failed", "approval_request", request_id,
                     {"action_type": req["action_type"], "triggered_by": triggered_by, **err})
        return get_request(request_id)
    _set_status(request_id, "executed", result, set_result=True)
    audit.append("system", "system", req["module"], "approval_executed", "approval_request", request_id,
                 {"action_type": req["action_type"], "triggered_by": triggered_by, "result": result})
    return get_request(request_id)


# ---------------------------------------------------------------- create
def create_request(*, module: str, action_type: str, title: str, summary: str, payload: Any,
                   requested_by: str, requested_by_role: str, ai_recommendation: Any = None,
                   evidence: Any = None, links: list[dict] | None = None,
                   requester_reason: str | None = None, is_canary: bool = False,
                   canary_note: str | None = None) -> dict:
    try:
        action = policy.get_action(action_type)
    except KeyError:
        raise ValueError(f"Unknown action type: {action_type}") from None

    if action["tier"] >= 3:
        audit.append(requested_by, requested_by_role or _actor_role(requested_by), module, "action_blocked",
                     "action", action_type,
                     {"action_type": action_type, "requester": requested_by, "title": title,
                      "reason": TIER3_REASON, "links": list(links or [])})
        raise ProhibitedActionError(f"'{action_type}' is {TIER3_REASON}.")

    if users.is_agent(requested_by):
        from ctower.core import system  # lazy: system imports approvals
        if not system.is_ai_enabled():
            audit.append(requested_by, users.AI_ROLE, module, "action_blocked", "action", action_type,
                         {"action_type": action_type, "requester": requested_by, "title": title,
                          "reason": AI_DISABLED_REASON, "links": list(links or [])})
            raise AIDisabledError(f"AI is disabled by the kill switch: '{requested_by}' may not file "
                                  f"'{action_type}'. Use manual mode (a human files the request).")

    if not (title or "").strip():
        raise ValueError("title is required")

    human = not users.is_agent(requested_by)
    if human:
        if not users.is_human(requested_by):
            raise ApprovalError(f"Unknown user '{requested_by}'.")
        actual_role = users.role_of(requested_by)
        if requested_by_role and requested_by_role != actual_role:
            raise ApprovalError(f"User '{requested_by}' has role '{actual_role}', not '{requested_by_role}'.")
        requested_by_role = actual_role
        reason = _check_reason(requester_reason, "A requester reason")
        if requested_by_role not in action["approver_roles"]:
            raise ApprovalError(f"Role '{requested_by_role}' may not file '{action_type}' "
                                f"(allowed: {', '.join(action['approver_roles']) or 'none'}).")
    else:
        requested_by_role = users.AI_ROLE
        reason = None

    rid = db.new_id("APR")
    now = db.now_iso()
    status = "awaiting_second_approval" if (human and action["tier"] >= 2) else "pending"
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO approval_requests(id, created_ts, updated_ts, module, action_type, tier, title, summary,"
            " payload_json, ai_recommendation_json, evidence_json, links_json, requested_by, requested_by_role,"
            " status, is_canary, canary_note, result_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, now, now, module, action_type, action["tier"], title, summary, db.dumps(payload),
             db.dumps(ai_recommendation) if ai_recommendation is not None else None,
             db.dumps(evidence) if evidence is not None else None,
             db.dumps(list(links or [])), requested_by, requested_by_role, status,
             1 if is_canary else 0, canary_note, None))
        if human:
            conn.execute("INSERT INTO approval_decisions(request_id, ts, user_id, role, decision, reason)"
                         " VALUES (?,?,?,?,?,?)", (rid, now, requested_by, requested_by_role, "approve", reason))

    audit.append(requested_by, requested_by_role, module, "approval_requested", "approval_request", rid,
                 {"action_type": action_type, "tier": action["tier"], "title": title,
                  "requested_by": requested_by, "human_filed": human, "reason": reason,
                  "links": list(links or [])})
    if human:
        audit.append(requested_by, requested_by_role, module, "approval_decision", "approval_request", rid,
                     {"decision": "approve", "reason": reason, "maker": True, "approvals": 1,
                      "required": policy.required_signoffs(action_type)})

    decisions = [{"user_id": requested_by, "decision": "approve"}] if human else []
    if _complete(action_type, decisions):
        return _finalize_approved(rid, requested_by)
    if human and status == "pending":
        # Tier-1 human filing that does not yet satisfy a cross-entity rule: waits for the other entity.
        _set_status(rid, "awaiting_second_approval")
    return get_request(rid)


# ---------------------------------------------------------------- decide
def decide(request_id: str, user_id: str, decision: str, reason: str) -> dict:
    if decision not in ("approve", "reject"):
        raise ApprovalError("Decision must be 'approve' or 'reject'.")
    reason = _check_reason(reason)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        req = _load(conn, request_id)
        if req is None:
            raise ApprovalError(f"Approval request {request_id} not found.")
        why_not = _can_decide(req, user_id)
        if why_not:
            raise ApprovalError(why_not)
        role = users.role_of(user_id)
        now = db.now_iso()
        conn.execute("INSERT INTO approval_decisions(request_id, ts, user_id, role, decision, reason)"
                     " VALUES (?,?,?,?,?,?)", (request_id, now, user_id, role, decision, reason))
        decisions = req["decisions"] + [{"user_id": user_id, "decision": decision}]
        approvals = _approve_count(decisions)
        required = policy.required_signoffs(req["action_type"]) or 0
        missing = _missing(req["required_entities"], decisions)
        if decision == "reject":
            new_status = "canary_passed" if req["is_canary"] else "rejected"
        elif approvals >= required and not missing:
            new_status = None  # finalised below (handler runs outside this transaction)
        else:
            # not enough sign-offs yet, or a cross-entity request still lacks an approver from a
            # required entity (stays open even after `required` approvals)
            new_status = "awaiting_second_approval"
        if new_status:
            conn.execute("UPDATE approval_requests SET status = ?, updated_ts = ? WHERE id = ?",
                         (new_status, now, request_id))

    module = req["module"]
    dec_payload = {"decision": decision, "reason": reason, "approvals": approvals, "required": required}
    if req["required_entities"]:
        dec_payload.update(required_entities=req["required_entities"], missing_entities=missing)
    audit.append(user_id, role, module, "approval_decision", "approval_request", request_id, dec_payload)

    if decision == "reject":
        if req["is_canary"]:
            audit.append(user_id, role, module, "canary_passed", "approval_request", request_id,
                         {"action_type": req["action_type"], "rejected_by": user_id, "reason": reason})
            return get_request(request_id)
        handler = _REJECT_HANDLERS.get(req["action_type"])
        handler_result = None
        if handler:
            try:
                handler_result = handler(get_request(request_id))
            except Exception as exc:  # noqa: BLE001
                handler_result = {"error": f"{type(exc).__name__}: {exc}"}
        if handler_result is not None:
            _set_status(request_id, "rejected", handler_result, set_result=True)
        audit.append(user_id, role, module, "approval_rejected", "approval_request", request_id,
                     {"action_type": req["action_type"], "rejected_by": user_id, "reason": reason,
                      "reject_handler_result": handler_result})
        return get_request(request_id)

    if new_status is None:
        return _finalize_approved(request_id, user_id)
    return get_request(request_id)


# ---------------------------------------------------------------- withdraw
def withdraw(request_id: str, actor: str, reason: str) -> dict:
    """Withdraw an open request (e.g. an AI recommendation superseded by a newer one).

    Only the original requester (the AI agent or the human filer) or a sys_admin may withdraw.
    Status becomes `withdrawn` (final); no handler runs; audited as `approval_withdrawn`.
    Raises ApprovalError on any violation.
    """
    reason = _check_reason(reason)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        req = _load(conn, request_id)
        if req is None:
            raise ApprovalError(f"Approval request {request_id} not found.")
        if req["status"] not in OPEN_STATUSES:
            raise ApprovalError(f"Request {request_id} is not open (status: {req['status']}); cannot withdraw.")
        role = _actor_role(actor)
        is_requester = actor == req["requested_by"]
        if not is_requester and not (users.is_human(actor) and role in WITHDRAW_ROLES):
            raise ApprovalError("Only the original requester or a sys_admin may withdraw a request.")
        result = {"withdrawn_by": actor, "reason": reason, "previous_status": req["status"]}
        conn.execute("UPDATE approval_requests SET status = ?, result_json = ?, updated_ts = ? WHERE id = ?",
                     ("withdrawn", db.dumps(result), db.now_iso(), request_id))
    audit.append(actor, role, req["module"], "approval_withdrawn", "approval_request", request_id,
                 {"action_type": req["action_type"], "withdrawn_by": actor, "reason": reason,
                  "previous_status": req["status"], "by_requester": is_requester})
    return get_request(request_id)
