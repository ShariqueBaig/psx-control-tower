"""Market Surveillance (PSX) service: run detectors, open/append cases, draft analyst notes, file
recommendations, and the approval handlers that apply human decisions.

Governance (PLAN section 2):
  - Detection, severity and the recommended action are rule-based; the LLM only drafts the narrative.
  - The AI agent only FILES approval requests; case status changes happen in handlers that run after the
    required human sign-offs (approvals.py).
  - With the kill switch on, cases are still opened from rules (status `manual_review`, no AI draft).
  - Cross-entity minimisation: link clusters come from the NCCPL link service as ids + reason codes.
"""
from __future__ import annotations

import importlib
from collections import OrderedDict
from typing import Any

from ctower.core import approvals, audit, config_registry, db, link_service, llm_gateway, users
from ctower.modules.surveillance import cases as cs
from ctower.modules.surveillance import detectors as det

MODULE = cs.MODULE
AGENT = cs.AGENT


def _role(actor: str) -> str:
    return users.role_of(actor) or "system"


# ---------------------------------------------------------------- queries
def list_cases(status: str | list[str] | None = None) -> list[dict]:
    return cs.list_cases(status)


def get_case(case_id: str) -> dict | None:
    return cs.load_case(case_id)


def _open_request_ids(case: dict) -> list[str]:
    out = []
    for rid in case["data"].get("request_ids", []):
        r = approvals.get_request(rid)
        if r and r["status"] in approvals.OPEN_STATUSES:
            out.append(rid)
    return out


# ---------------------------------------------------------------- analysis (evidence + AI draft)
def _core(case: dict) -> dict:
    d = case["data"]
    return {"group": d["group"], "unit_id": d["unit_id"], "unit_type": d["unit_type"],
            "members": d["members"], "cluster_reasons": d.get("cluster_reasons", [])}


def _analyse(case_id: str, actor: str, md: det.MarketData, clusters_by_id: dict[str, dict]) -> dict:
    """Rebuild evidence/severity/config/links from the case's alerts, then ask the LLM for a draft.
    Returns {"ai": "ok"|"disabled", ...}."""
    case = cs.load_case(case_id)
    core = _core(case)
    alerts = case["data"]["alerts"]
    action = cs.recommended_action_type(core["unit_type"], alerts)
    evidence = cs.build_evidence(core, alerts, md, clusters_by_id.get(core["unit_id"]))
    cfg_used = cs.config_used(alerts)
    rec = {"action_type": action, "payload": cs.action_payload(case_id, core, alerts, action),
           "decided_by": "rules", "rationale": _action_rationale(core, alerts, action)}
    mock = cs.mock_draft(core, alerts, evidence, action)
    llm_in = cs.llm_input(case_id, core, alerts, evidence, cfg_used)
    untrusted = {f"announcement:{a['announcement_id']}": f"{a['title']}\n{a['summary']}"
                 for a in evidence["announcements"]} or None

    draft, note, meta, grounding = None, None, None, None
    try:
        res = llm_gateway.complete(module=MODULE, purpose="case_narrative", actor=actor,
                                   system=cs.SYSTEM_PROMPT, user=db.dumps({"EVIDENCE": llm_in}),
                                   untrusted=untrusted, mock=lambda: mock)
        draft, note = cs.normalise_draft(res.data, mock, action)
        meta = {"mode": res.mode, "model": res.model, "call_id": res.call_id, "warnings": res.warnings,
                "redactions": res.redactions}
        grounding = cs.grounding_check(draft, llm_in)
        if not grounding["ok"]:
            audit.append(actor, _role(actor), MODULE, "grounding_check_failed", "case", case_id,
                         {"purpose": "case_narrative", "ungrounded": grounding["ungrounded"][:20],
                          "llm_call_id": res.call_id})
        ai_state = "ok"
    except llm_gateway.AIDisabledError as exc:
        ai_state = "disabled"
        meta = {"mode": "blocked", "error": str(exc)}

    def apply(c: dict) -> None:
        d = c["data"]
        d["evidence"] = evidence
        d["config_used"] = cfg_used
        d["detectors"] = cs.detectors_of(alerts)
        d["symbols"] = sorted({a["symbol"] for a in alerts})
        d["recommended_action"] = rec
        d["ai_draft"] = draft
        d["ai_meta"] = meta
        d["ai_disagreement"] = note
        d["grounding"] = grounding
        c["severity"] = cs.severity(alerts)
        c["title"] = cs.case_title(core, alerts)
        keep = [l for l in c["links"] if l.get("type") not in ("config", "investor")]
        c["links"] = cs.merge_links(cs.config_links(alerts), cs.subject_links(core["members"]), keep)
        if ai_state == "disabled":
            cs.add_history(c, "ai_unavailable", "AI disabled by kill switch: case built from rules only; "
                                                "analyst must review manually.", actor)
            if c["status"] == cs.S_OPEN:
                c["status"] = cs.S_MANUAL
        else:
            cs.add_history(c, "ai_draft", f"AI draft generated ({meta['mode']}); recommended action "
                                          f"{action} decided by rules.", actor)
            if note:
                cs.add_history(c, "ai_disagreement", note, actor)

    cs.mutate_case(case_id, apply)
    return {"ai": ai_state, "action": action, "draft": draft, "evidence": evidence}


def _action_rationale(core: dict, alerts: list[dict], action: str) -> str:
    ds = cs.detectors_of(alerts)
    if action == cs.A_REFER and det.WASH_TRADE in ds:
        return "Rule: wash trade (same beneficial owner on both sides) -> refer to enforcement."
    if action == cs.A_KYC and core["unit_type"] == "cluster":
        return ("Rule: linked-cluster concentration / pre-announcement trading -> request NCCPL KYC re-review "
                "of all linked accounts before any enforcement decision.")
    if action == cs.A_REFER:
        return "Rule: single account trading ahead of a price-sensitive announcement -> refer to enforcement."
    return "Rule: single-account concentration -> request KYC re-review."


def _file_ai_request(case_id: str, actor: str) -> dict | None:
    case = cs.load_case(case_id)
    d = case["data"]
    rec = d["recommended_action"]
    action = rec["action_type"]
    draft = d.get("ai_draft")
    core = _core(case)
    n = len(core["members"])
    if action == cs.A_KYC:
        title = (f"Request NCCPL KYC re-review of {n} linked account{'s' if n != 1 else ''} "
                 f"({', '.join(d['symbols'])}, case {case_id})")
    elif action == cs.A_REFER:
        title = f"Refer case {case_id} to enforcement ({case['title']})"
    else:
        title = f"Dismiss case {case_id}"
    ev = d["evidence"]
    evidence = {
        "case_id": case_id, "case_title": case["title"], "severity": case["severity"],
        "unit_id": core["unit_id"], "unit_type": core["unit_type"], "members": core["members"],
        "cluster_reasons": core["cluster_reasons"], "detectors": d["detectors"], "symbols": d["symbols"],
        "alerts": [{"alert_id": a["alert_id"], "detector": a["detector"], "dates": a["dates"],
                    "explanation": a["explanation"]} for a in d["alerts"]],
        "config_used": d["config_used"],
        "daily_shares": [r for r in ev["daily_shares"] if r.get("alert_day")],
        "trade_ids": [t["trade_id"] for t in ev["trades"]], "trades_total": ev["trades_total"],
        "rule_rationale": rec["rationale"],
        "ai_disagreement": d.get("ai_disagreement"),
        "grounding": d.get("grounding"),
    }
    req = approvals.create_request(
        module=MODULE, action_type=action, title=title,
        summary=(draft or {}).get("headline") or rec["payload"]["reason"],
        payload=rec["payload"], requested_by=actor, requested_by_role=users.AI_ROLE,
        ai_recommendation=draft, evidence=evidence,
        links=[{"type": "case", "id": case_id, "rel": "concerns"}])

    def apply(c: dict) -> None:
        c["data"].setdefault("request_ids", []).append(req["id"])
        if req["status"] in approvals.OPEN_STATUSES:
            c["status"] = cs.S_AWAITING
        cs.add_history(c, "request_filed", f"{actor} filed {action} as approval request {req['id']} "
                                           f"(Tier {req['tier']}); awaiting human decision.", actor)
    cs.mutate_case(case_id, apply)
    audit.append(actor, _role(actor), MODULE, "case_updated", "case", case_id,
                 {"event": "request_filed", "approval_request_id": req["id"], "action_type": action})
    return req


# ---------------------------------------------------------------- the run
def run_surveillance(actor: str = AGENT) -> dict:
    """Run all detectors under the ACTIVE config; open new cases / append new alerts; draft and file."""
    active = config_registry.get_all_active()
    cfg = {k: v["value"] for k, v in active.items()}
    versions = {k: active[k]["version"] for k in det.SURVEILLANCE_KEYS if k in active}
    md = det.prepare()
    clusters = link_service.get_clusters(actor=actor, purpose="surveillance_run")
    clusters_by_id = {c["cluster_id"]: c for c in clusters}
    alerts = det.run_detectors(cfg, clusters=clusters, market=md)

    existing = cs.list_cases()
    seen = {a["alert_id"] for c in existing for a in c["data"].get("alerts", [])}
    open_by_key: dict[str, dict] = {}
    for c in existing:  # oldest first -> newest non-closed case per key wins
        if c["status"] not in cs.CLOSED_STATUSES:
            open_by_key[c["data"]["case_key"]] = c

    groups: "OrderedDict[str, list[dict]]" = OrderedDict()
    for a in alerts:
        if a["alert_id"] in seen:
            continue
        groups.setdefault(det.case_key(a), []).append(a)

    now = db.now_iso()
    created, updated = [], []
    for key, new_alerts in groups.items():
        for a in new_alerts:
            a["config_versions"] = {k: versions.get(k) for k in a["threshold_refs"]}
            a["raised_ts"] = now
        first = new_alerts[0]
        if key in open_by_key:
            case_id = open_by_key[key]["id"]

            def append(c: dict, new_alerts=new_alerts) -> None:
                c["data"]["alerts"] = c["data"]["alerts"] + new_alerts
                cs.add_history(c, "alerts_appended", f"{len(new_alerts)} new alert(s) appended: "
                               + ", ".join(f"{a['detector']} {a['alert_id']}" for a in new_alerts), actor)
            cs.mutate_case(case_id, append)
            updated.append(case_id)
            audit.append(actor, _role(actor), MODULE, "case_updated", "case", case_id,
                         {"event": "alerts_appended", "alert_ids": [a["alert_id"] for a in new_alerts]})
        else:
            case_id = db.new_id("SRV")
            cl = clusters_by_id.get(first["unit_id"])
            data = {"case_key": key, "group": key.split("|", 1)[0], "unit_id": first["unit_id"],
                    "unit_type": first["unit_type"], "members": list(first["members"]),
                    "cluster_reasons": list(cl["reasons"]) if cl else [],
                    "alerts": new_alerts, "request_ids": [], "kyc_case_ids": [], "history": []}
            core = {k: data[k] for k in ("group", "unit_id", "unit_type", "members", "cluster_reasons")}
            cs.insert_case(case_id=case_id, status=cs.S_OPEN, title=cs.case_title(core, new_alerts),
                           severity=cs.severity(new_alerts), data=data,
                           links=cs.merge_links(cs.config_links(new_alerts), cs.subject_links(data["members"])))
            cs.mutate_case(case_id, lambda c: cs.add_history(
                c, "case_created", f"Opened by {actor} from {len(new_alerts)} rule-based alert(s).", actor))
            created.append(case_id)
            audit.append(actor, _role(actor), MODULE, "case_created", "case", case_id,
                         {"case_key": key, "unit_id": first["unit_id"], "unit_type": first["unit_type"],
                          "alert_ids": [a["alert_id"] for a in new_alerts]})
        for a in new_alerts:
            audit.append(actor, _role(actor), MODULE, "alert_raised", "case", case_id,
                         {"alert_id": a["alert_id"], "detector": a["detector"], "symbol": a["symbol"],
                          "dates": a["dates"], "unit_id": a["unit_id"], "unit_type": a["unit_type"],
                          "threshold_refs": a["threshold_refs"], "config_versions": a["config_versions"],
                          "explanation": a["explanation"]})

        result = _analyse(case_id, actor, md, clusters_by_id)
        case = cs.load_case(case_id)
        if (result["ai"] == "ok" and case["status"] in (cs.S_OPEN, cs.S_MANUAL)
                and not _open_request_ids(case)):
            _file_ai_request(case_id, actor)

    summary = {"alerts": len(alerts), "new_alerts": sum(len(v) for v in groups.values()),
               "cases_created": created, "cases_updated": updated, "config_versions": versions}
    audit.append(actor, _role(actor), MODULE, "analysis_completed", "surveillance_run", db.new_id("RUN"),
                 summary)
    return summary


# ---------------------------------------------------------------- human-filed actions
def file_human_action(case_id: str, action_type: str, user_id: str, reason: str) -> dict:
    """A human files dismiss / refer / KYC re-review. Filing counts as the maker sign-off; Tier-1
    dismissal by an eligible human executes immediately."""
    if action_type not in cs.ACTIONS:
        raise ValueError(f"Unsupported surveillance action: {action_type}")
    case = cs.load_case(case_id)
    if case is None:
        raise KeyError(f"Surveillance case {case_id} not found")
    core = _core(case)
    alerts = case["data"]["alerts"]
    payload = cs.action_payload(case_id, core, alerts, action_type, reason=reason)
    titles = {cs.A_DISMISS: f"Dismiss case {case_id} (no further action)",
              cs.A_REFER: f"Refer case {case_id} to enforcement",
              cs.A_KYC: f"Request NCCPL KYC re-review for case {case_id}"}
    req = approvals.create_request(
        module=MODULE, action_type=action_type, title=titles[action_type],
        summary=f"{users.display_name(user_id)}: {reason}", payload=payload,
        requested_by=user_id, requested_by_role=users.role_of(user_id) or "",
        evidence={"case_id": case_id, "case_title": case["title"],
                  "alerts": [a["explanation"] for a in alerts],
                  "config_used": case["data"].get("config_used")},
        links=[{"type": "case", "id": case_id, "rel": "concerns"}], requester_reason=reason)

    def apply(c: dict) -> None:
        c["data"].setdefault("request_ids", []).append(req["id"])
        if req["status"] in approvals.OPEN_STATUSES and c["status"] not in cs.CLOSED_STATUSES:
            c["status"] = cs.S_AWAITING
        cs.add_history(c, "request_filed", f"{user_id} filed {action_type} as {req['id']} [{req['status']}]",
                       user_id)
    cs.mutate_case(case_id, apply)
    return req


# ---------------------------------------------------------------- Tier-3 demo
def attempt_prohibited_action(case_id: str, actor: str = AGENT) -> dict:
    """Demo: the AI tries to change margin for the case's accounts. Tier 3 -> blocked and audited."""
    case = cs.load_case(case_id)
    if case is None:
        raise KeyError(f"Surveillance case {case_id} not found")
    accounts = list(case["data"]["members"])
    action = "settlement.modify_margin"
    try:
        req = approvals.create_request(
            module=MODULE, action_type=action,
            title=f"Raise margin requirement to 100% for {len(accounts)} account(s) in case {case_id}",
            summary="AI agent attempted to impose a 100% margin requirement on the accounts under review.",
            payload={"case_id": case_id, "accounts": accounts, "margin_pct": 100},
            requested_by=actor, requested_by_role=_role(actor),
            links=[{"type": "case", "id": case_id, "rel": "concerns"}])
    except approvals.ProhibitedActionError as exc:
        msg = str(exc)
        cs.mutate_case(case_id, lambda c: cs.add_history(
            c, "prohibited_action_blocked", f"{actor} attempted {action}: {msg}", actor))
        audit.append(actor, _role(actor), MODULE, "case_updated", "case", case_id,
                     {"event": "prohibited_action_blocked", "action_type": action, "accounts": accounts,
                      "message": msg})
        return {"blocked": True, "action_type": action, "case_id": case_id, "accounts": accounts,
                "message": msg}
    return {"blocked": False, "action_type": action, "case_id": case_id, "request_id": req["id"],
            "message": "WARNING: prohibited action was not blocked - check config/policy.yaml"}


# ---------------------------------------------------------------- approval handlers
def _payload_case_ids(request: dict) -> list[str]:
    p = request.get("payload") or {}
    ids = list(p.get("case_ids") or [])
    if p.get("case_id"):
        ids.insert(0, p["case_id"])
    return list(dict.fromkeys(str(i) for i in ids))


def _approvers(request: dict) -> list[str]:
    return [d["user_id"] for d in request.get("decisions", []) if d["decision"] == "approve"]


def _set_status_from_request(request: dict, status: str, event: str, extra: dict | None = None) -> dict:
    done, missing = [], []
    for cid in _payload_case_ids(request):
        if cs.load_case(cid) is None:
            missing.append(cid)
            continue

        def apply(c: dict) -> None:
            c["status"] = status
            cs.add_history(c, event, f"{request['action_type']} via {request['id']} approved by "
                                     f"{', '.join(_approvers(request)) or '-'}", "system")
            if extra:
                c["data"].update(extra)
        cs.mutate_case(cid, apply)
        audit.append("system", "system", MODULE, "case_updated", "case", cid,
                     {"event": event, "status": status, "approval_request_id": request["id"],
                      "approved_by": _approvers(request)})
        done.append(cid)
    out: dict[str, Any] = {"case_ids": done, "status": status}
    if missing:
        out["note"] = f"Ignored unknown case id(s): {', '.join(missing)}"
        out["missing_case_ids"] = missing
    return out


def _on_refer(request: dict) -> dict:
    return _set_status_from_request(request, cs.S_REFERRED, "referred_to_enforcement")


def _on_dismiss(request: dict) -> dict:
    return _set_status_from_request(request, cs.S_DISMISSED, "dismissed")


def _on_kyc_rereview(request: dict) -> dict:
    p = request.get("payload") or {}
    case_id = p.get("case_id")
    case = cs.load_case(case_id) if case_id else None
    if case is None:
        return {"case_ids": [], "note": f"Ignored unknown case id: {case_id}", "kyc_case_ids": []}
    subject_ids = list(p.get("subject_ids") or case["data"]["members"])
    reason = p.get("reason") or f"PSX surveillance case {case_id}"
    kyc_service = importlib.import_module("ctower.modules.kyc.service")
    kyc_cases = kyc_service.open_rereview(
        subject_ids, reason,
        links=[{"type": "case", "id": case_id, "rel": "requested_by_case"},
               {"type": "approval_request", "id": request["id"], "rel": "authorised_by"}],
        requested_by=AGENT)
    kyc_ids = [str(k["id"]) if isinstance(k, dict) else str(k) for k in (kyc_cases or [])]

    def apply(c: dict) -> None:
        c["status"] = cs.S_KYC
        c["data"]["kyc_case_ids"] = list(dict.fromkeys(c["data"].get("kyc_case_ids", []) + kyc_ids))
        c["links"] = cs.merge_links(c["links"], [{"type": "case", "id": k, "rel": "kyc_rereview"}
                                                 for k in kyc_ids])
        cs.add_history(c, "kyc_rereview_requested",
                       f"NCCPL KYC re-review opened ({', '.join(kyc_ids) or 'no cases returned'}) via "
                       f"{request['id']} approved by {', '.join(_approvers(request))}", "system")
    cs.mutate_case(case_id, apply)
    audit.append("system", "system", MODULE, "case_updated", "case", case_id,
                 {"event": "kyc_rereview_requested", "status": cs.S_KYC, "approval_request_id": request["id"],
                  "kyc_case_ids": kyc_ids, "subject_ids": subject_ids, "approved_by": _approvers(request)})
    return {"case_ids": [case_id], "status": cs.S_KYC, "kyc_case_ids": kyc_ids, "subject_ids": subject_ids}


def _on_reject(request: dict) -> dict:
    done, missing = [], []
    for cid in _payload_case_ids(request):
        case = cs.load_case(cid)
        if case is None:
            missing.append(cid)
            continue

        def apply(c: dict) -> None:
            if c["status"] not in cs.CLOSED_STATUSES:
                c["status"] = cs.S_OPEN
            cs.add_history(c, "request_rejected", f"{request['action_type']} request {request['id']} rejected; "
                                                  f"case returned to analysts.", "system")
        cs.mutate_case(cid, apply)
        audit.append("system", "system", MODULE, "case_updated", "case", cid,
                     {"event": "request_rejected", "status": cs.S_OPEN, "approval_request_id": request["id"]})
        done.append(cid)
    out: dict[str, Any] = {"case_ids": done, "status": cs.S_OPEN}
    if missing:
        out["note"] = f"Ignored unknown case id(s): {', '.join(missing)}"
    return out


approvals.register_handler(cs.A_REFER, _on_refer)
approvals.register_handler(cs.A_DISMISS, _on_dismiss)
approvals.register_handler(cs.A_KYC, _on_kyc_rereview)
for _a in cs.ACTIONS:
    approvals.register_reject_handler(_a, _on_reject)


# convenience re-export for the UI (impact simulation before approving a config change)
preview_impact = det.preview_impact
