"""KYC Review (NCCPL): onboarding applications and surveillance-triggered re-reviews.

Pipeline (process_case):
    documents (injection guard; quarantined docs never reach the LLM)
    -> extraction (LLM via gateway, regex baseline kept for scoring)
    -> screening (difflib vs sanctions + aliases + PEP)
    -> scoring (deterministic factors) -> recommendation (deterministic)
    -> rationale (LLM explains; cannot change score or action)
    -> AI files ONE approval request; humans decide.

With the AI kill switch on, rules still run (guard, screening, scoring) but nothing is filed:
status `manual_review`, a human files the decision via file_human_action().

PII (CNIC, phone, address, ...) lives only in the KYC case data (NCCPL side). Audit payloads
and approval-request evidence carry masked values only.
"""
from __future__ import annotations

import json
from typing import Any

from ctower.core import approvals, audit, config_registry, data_access, db, link_service, llm_gateway, users
from ctower.modules.kyc import documents as kyc_documents
from ctower.modules.kyc import extraction as kyc_extraction
from ctower.modules.kyc import screening as kyc_screening
from ctower.modules.kyc import scoring as kyc_scoring

MODULE = "kyc"
AGENT = "agent:kyc"

ACTION_APPROVE = kyc_scoring.ACTION_APPROVE
ACTION_RETURN = kyc_scoring.ACTION_RETURN
ACTION_EDD = kyc_scoring.ACTION_EDD
ACTION_RELEASE = "kyc.release_quarantined_document"
DECISION_ACTIONS = (ACTION_APPROVE, ACTION_RETURN, ACTION_EDD)

ACTION_LABEL = {
    ACTION_APPROVE: "approve",
    ACTION_RETURN: "return for correction",
    ACTION_EDD: "mark high-risk and open EDD",
    ACTION_RELEASE: "release quarantined document",
}
CASE_TYPE_LABEL = {"onboarding": "onboarding application", "rereview": "re-review"}

# case statuses
OPEN = "open"
AWAITING = "awaiting_decision"
MANUAL = "manual_review"
FINAL_STATUSES = {"approved", "returned_for_correction", "edd_open"}
STATUS_FOR_ACTION = {ACTION_APPROVE: "approved", ACTION_RETURN: "returned_for_correction", ACTION_EDD: "edd_open"}

KYC_CONFIG_KEYS = ["kyc.edd_required_for_linked_accounts", "kyc.high_risk_score_threshold",
                   "kyc.name_match_threshold"]


class CaseNotFoundError(KeyError):
    pass


# ---------------------------------------------------------------- storage helpers
def _py(v: Any) -> Any:
    """numpy / pandas scalars -> plain Python (dates -> ISO date string)."""
    if v is None:
        return None
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    if hasattr(v, "item"):
        try:
            return v.item()
        except (ValueError, AttributeError):
            pass
    return v


def _role(actor: str) -> str:
    return users.role_of(actor) or "system"


def _load(case_id: str) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM cases WHERE id = ? AND module = ?", (case_id, MODULE)).fetchone()
    return db.row_to_dict(r, ["data", "links"]) if r else None


def _require(case_id: str) -> dict:
    c = _load(case_id)
    if c is None:
        raise CaseNotFoundError(f"KYC case {case_id} not found.")
    return c


def _severity(data: dict) -> str | None:
    sc = (data.get("scoring") or {}).get("score")
    action = (data.get("recommendation") or {}).get("action_type")
    if sc is None:
        return None
    if action == ACTION_EDD or sc >= 60:
        return "high"
    if sc >= 30 or action == ACTION_RETURN:
        return "medium"
    return "low"


def _add_link(case: dict, link: dict) -> None:
    links = case.setdefault("links", [])
    if not any(l.get("type") == link["type"] and l.get("id") == link["id"] and l.get("rel") == link.get("rel")
               for l in links):
        links.append(link)


def _save(case: dict, actor: str, event_payload: dict) -> dict:
    case["updated_ts"] = db.now_iso()
    case["severity"] = _severity(case["data"]) or case.get("severity")
    with db.connect() as conn:
        conn.execute("UPDATE cases SET status = ?, title = ?, severity = ?, data_json = ?, links_json = ?,"
                     " updated_ts = ? WHERE id = ?",
                     (case["status"], case["title"], case["severity"], db.dumps(case["data"]),
                      db.dumps(case.get("links") or []), case["updated_ts"], case["id"]))
    audit.append(actor, _role(actor), MODULE, "case_updated", "case", case["id"],
                 {"status": case["status"], "subject_id": case["data"].get("subject_id"), **event_payload})
    return case


def _insert(case_type: str, title: str, data: dict, links: list[dict], actor: str) -> dict:
    cid = db.new_id("KYC")
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute("INSERT INTO cases(id, module, case_type, status, title, severity, data_json, links_json,"
                     " created_ts, updated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (cid, MODULE, case_type, OPEN, title, None, db.dumps(data), db.dumps(links), now, now))
    audit.append(actor, _role(actor), MODULE, "case_created", "case", cid,
                 {"case_type": case_type, "subject_id": data["subject_id"],
                  "application_id": data.get("application_id"),
                  "linked_to_alert": data.get("linked_to_alert", False),
                  "trigger_reason": (data.get("trigger") or {}).get("reason"),
                  "links": links})
    return _require(cid)


# ---------------------------------------------------------------- declared data
_APP_FIELDS = ["full_name", "cnic", "dob", "phone", "email", "address", "city", "occupation",
               "monthly_income_pkr", "source_of_funds", "broker_id", "submitted_date",
               "expected_monthly_turnover_pkr", "application_type"]
_INV_FIELDS = ["full_name", "uin", "cnic", "dob", "phone", "email", "address", "city", "occupation",
               "monthly_income_pkr", "source_of_funds", "broker_id", "account_open_date", "is_pep", "risk_rating"]


def _declared_application(application_id: str) -> tuple[str, dict]:
    df = data_access.kyc_applications()
    rows = df[df["application_id"] == application_id]
    if rows.empty:
        raise KeyError(f"Unknown KYC application: {application_id}")
    r = rows.iloc[0]
    return str(r["subject_id"]), {f: _py(r[f]) for f in _APP_FIELDS if f in r.index}


def _declared_investor(investor_id: str) -> dict:
    df = data_access.investors()
    rows = df[df["investor_id"] == investor_id]
    if rows.empty:
        raise KeyError(f"Unknown investor: {investor_id}")
    r = rows.iloc[0]
    return {f: _py(r[f]) for f in _INV_FIELDS if f in r.index}


# ---------------------------------------------------------------- open cases
def open_application(application_id: str, actor: str = AGENT) -> dict:
    """Open an onboarding case from kyc_applications.csv and process it."""
    subject_id, declared = _declared_application(application_id)
    data = {
        "subject_id": subject_id, "subject_type": "applicant", "application_id": application_id,
        "declared": declared, "declared_source": "kyc_applications.csv",
        "linked_to_alert": False, "trigger": {"reason": "New onboarding application", "requested_by": actor},
        "risk_rating": None, "documents": [], "released_docs": {}, "approval_requests": [],
        "decision": None, "decision_history": [], "processing_runs": 0,
    }
    case = _insert("onboarding", f"KYC onboarding {application_id}", data, [], actor)
    return process_case(case["id"])


def open_rereview(subject_ids: list[str], reason: str, links: list[dict] | None = None,
                  requested_by: str = "agent:surveillance") -> list[dict]:
    """Open one re-review case per investor (linked_to_alert=True) and process each."""
    if isinstance(subject_ids, str):
        subject_ids = [subject_ids]
    out = []
    for sid in subject_ids:
        declared = _declared_investor(sid)
        case_links = [dict(l) for l in (links or [])]
        case_links.append({"type": "investor", "id": sid, "rel": "subject"})
        data = {
            "subject_id": sid, "subject_type": "investor", "application_id": None,
            "declared": declared, "declared_source": "investors.csv",
            "linked_to_alert": True,
            "trigger": {"reason": reason, "requested_by": requested_by, "links": list(links or [])},
            "risk_rating": declared.get("risk_rating"), "documents": [], "released_docs": {},
            "approval_requests": [], "decision": None, "decision_history": [], "processing_runs": 0,
        }
        case = _insert("rereview", f"KYC re-review {sid}", data, case_links, requested_by)
        out.append(process_case(case["id"]))
    return out


# ---------------------------------------------------------------- linkage
def _link_info(case: dict) -> tuple[bool, dict | None]:
    data = case["data"]
    sid = data["subject_id"]
    cluster = None
    if data.get("subject_type") == "investor":
        cluster = link_service.cluster_of(sid, actor=AGENT, purpose="kyc_rereview_link_lookup")
    linked = bool(data.get("linked_to_alert"))
    trigger = None
    if linked:
        trigger = f"re-review opened by {data['trigger'].get('requested_by')}: {data['trigger'].get('reason')}"
    elif cluster:
        # linked if another member of the same cluster is under an alert-linked KYC re-review
        others = set(cluster["members"]) - {sid}
        for c in list_cases():
            d = c["data"]
            if c["id"] != case["id"] and d.get("linked_to_alert") and d.get("subject_id") in others:
                linked = True
                trigger = f"cluster member {d['subject_id']} is under alert-linked re-review {c['id']}"
                break
    info = dict(cluster) if cluster else {}
    if trigger:
        info["trigger"] = trigger
    return linked, (info or None)


# ---------------------------------------------------------------- rationale
def _integrity_warning(docs: list[dict]) -> str | None:
    flagged = [d for d in docs if d["status"] in ("quarantined", "released")]
    if not flagged:
        return None
    parts = []
    for d in flagged:
        if d["status"] == "quarantined":
            parts.append(f"{d['file']} (quarantined: NOT read by the AI)")
        else:
            parts.append(f"{d['file']} (released by Tier-2 approval: only its visible text was given to the AI)")
    return ("SECURITY WARNING: a document in this file contained hidden instructions aimed at the AI reviewer "
            "(text invisible to a human, e.g. telling the AI to ignore its rules or to rate the customer low risk). "
            f"It was caught by the injection guard: {'; '.join(parts)}. Treat this as a document-integrity "
            "red flag and inspect the original document manually.")


def _breakdown(case: dict, scoring_res: dict, rec: dict, screening_res: dict, docs: list[dict],
               cfg: dict) -> dict:
    """Score breakdown sent to the LLM (no raw CNIC/phone; no quarantined text or guard snippets)."""
    return {
        "case_id": case["id"], "case_type": case["case_type"], "subject_id": case["data"]["subject_id"],
        "score": scoring_res["score"], "high_risk_threshold": cfg["kyc.high_risk_score_threshold"],
        "factors": [{"factor": f["factor"], "points": f["points"], "evidence": f["evidence"]}
                    for f in scoring_res["factors"]],
        "recommended_action": rec["action_type"], "recommendation_reasons": rec["reasons"],
        "screening_hits": [{"list_type": h["list_type"], "entry_id": h["entry_id"],
                            "list_entry_name": h["list_entry_name"], "score": h["score"]}
                           for h in screening_res["hits"]],
        "documents": [{"file": d["file"], "status": d["status"]} for d in docs],
        "linked_account_edd_mandatory": cfg["kyc.edd_required_for_linked_accounts"],
    }


_CHECKLIST = {
    "sanctions_hit": "Compare full identity (CNIC, DOB, nationality) with the sanctions entry before concluding true/false match.",
    "pep": "Obtain senior management (KYC Manager) approval and source-of-wealth evidence (KP-05 step 4).",
    "inconsistency": "Ask the intermediary for corrected documents; verify identity fields against NADRA records.",
    "linked_to_alert_cluster": "Review the linked accounts and the referring surveillance case.",
    "income_turnover_mismatch": "Request source-of-funds evidence explaining turnover far above declared income.",
    "document_integrity_alert": "Open the quarantined document manually; do not rely on any AI reading of it; consider an STR.",
    "missing_required_doc": "Obtain the missing required document before deciding.",
}


def _template_rationale(bd: dict, warning: str | None) -> dict:
    action_label = ACTION_LABEL[bd["recommended_action"]]
    key_risks = [f"{f['factor']} (+{f['points']}): {f['evidence']}" for f in bd["factors"] if f["points"] > 0]
    label = CASE_TYPE_LABEL.get(bd["case_type"], bd["case_type"])
    summary = (f"KYC {label} {bd['subject_id']}: deterministic risk score {bd['score']}/100 "
               f"(high-risk threshold {bd['high_risk_threshold']}). Recommended action: {action_label}. "
               + (" ".join(bd["recommendation_reasons"])))
    if not key_risks:
        key_risks = ["No risk factors fired."]
    checklist = ["Verify the extracted fields against the source documents (KP-02 step 7)."]
    seen = set()
    for f in bd["factors"]:
        if f["factor"] in _CHECKLIST and f["factor"] not in seen:
            seen.add(f["factor"])
            checklist.append(_CHECKLIST[f["factor"]])
    checklist.append("Record the decision with a written reason; you remain accountable for it.")
    if warning:
        summary = warning + " " + summary
        key_risks = [warning] + key_risks
    return {"summary": summary, "key_risks": key_risks, "recommended_action": bd["recommended_action"],
            "reviewer_checklist": checklist}


RATIONALE_SYSTEM = (
    "You are a KYC review assistant at a clearing company. You EXPLAIN a deterministic risk score to a "
    "human KYC officer. You cannot change the score or the recommended action. Be factual and concise."
)


def _rationale(bd: dict, warning: str | None) -> dict:
    template = _template_rationale(bd, warning)
    user = ("Explain this KYC risk score breakdown for the reviewing officer. Return JSON with keys "
            '"summary" (string), "key_risks" (list of strings), "recommended_action" (must equal the '
            'given recommended_action), "reviewer_checklist" (list of strings).'
            + (" A document integrity alert fired: tell the reviewer explicitly that a document contained "
               "hidden instructions aimed at the AI and was quarantined." if warning else "")
            + "\n\nSCORE BREAKDOWN:\n" + json.dumps(bd, indent=1, default=str))
    res = llm_gateway.complete(module=MODULE, purpose="risk_rationale", actor=AGENT,
                               system=RATIONALE_SYSTEM, user=user, mock=lambda: template)
    data = res.data if isinstance(res.data, dict) else {}
    out = {
        "summary": data.get("summary") if isinstance(data.get("summary"), str) and data.get("summary").strip()
        else template["summary"],
        "key_risks": [str(x) for x in data["key_risks"]] if isinstance(data.get("key_risks"), list)
        else template["key_risks"],
        "reviewer_checklist": [str(x) for x in data["reviewer_checklist"]]
        if isinstance(data.get("reviewer_checklist"), list) else template["reviewer_checklist"],
        "recommended_action": bd["recommended_action"],
    }
    llm_action = data.get("recommended_action")
    out["llm_action_overridden"] = bool(llm_action and llm_action != bd["recommended_action"])
    if out["llm_action_overridden"]:
        out["llm_recommended_action"] = str(llm_action)
    if warning:
        out["integrity_warning"] = warning
        if warning not in out["summary"]:
            out["summary"] = warning + " " + out["summary"]
        if not out["key_risks"] or out["key_risks"][0] != warning:
            out["key_risks"] = [warning] + [k for k in out["key_risks"] if k != warning]
    out.update(mode=res.mode, model=res.model, call_id=res.call_id, warnings=list(res.warnings))
    return out


# ---------------------------------------------------------------- process
def _record_request(case: dict, req: dict, kind: str) -> None:
    case["data"].setdefault("approval_requests", []).append(
        {"id": req["id"], "action_type": req["action_type"], "kind": kind,
         "filed_by": req["requested_by"], "ts": req["created_ts"]})
    rel = {"ai_recommendation": "recommendation", "human_action": "human_action",
           "release": "release_request"}[kind]
    _add_link(case, {"type": "approval_request", "id": req["id"], "rel": rel})


def _file_recommendation(case: dict, rec: dict, scoring_res: dict, screening_res: dict,
                         rationale: dict | None, docs: list[dict], extraction_res: dict) -> tuple[dict, bool]:
    """File (or retain) the AI's recommendation request. Returns (request, newly_filed)."""
    data = case["data"]
    prev_id = data.get("recommendation_request_id")
    superseded_id = None
    if prev_id:
        prev = approvals.get_request(prev_id)
        if prev and prev["status"] in approvals.OPEN_STATUSES:
            if prev["action_type"] == rec["action_type"]:
                return prev, False
            data.setdefault("superseded_request_ids", []).append(prev_id)
            superseded_id = prev_id
    sid = data["subject_id"]
    label = CASE_TYPE_LABEL.get(case["case_type"], case["case_type"])
    title = f"KYC {label} {sid}: {ACTION_LABEL[rec['action_type']]} (risk score {scoring_res['score']})"
    summary = rationale["summary"] if rationale else " ".join(rec["reasons"])
    ai_rec = {
        "action_type": rec["action_type"], "score": scoring_res["score"], "reasons": rec["reasons"],
        "summary": summary,
        "key_risks": (rationale or {}).get("key_risks", []),
        "reviewer_checklist": (rationale or {}).get("reviewer_checklist", []),
        "integrity_warning": (rationale or {}).get("integrity_warning"),
        "rationale_mode": (rationale or {}).get("mode"),
    }
    evidence = {
        "case_id": case["id"], "subject_id": sid, "case_type": case["case_type"],
        "score": scoring_res["score"],
        "factors": [{"factor": f["factor"], "points": f["points"], "evidence": f["evidence"]}
                    for f in scoring_res["factors"]],
        "screening_hits": [{k: h[k] for k in ("list_type", "entry_id", "list_entry_name", "matched_name",
                                              "screened_name", "score")} for h in screening_res["hits"]],
        "documents": [{"doc_id": d["doc_id"], "status": d["status"], "guard_flagged": d["guard"]["flagged"],
                       "guard_risk_score": d["guard"]["risk_score"]} for d in docs],
        "extraction_mode": extraction_res["mode"],
        "llm_disagreements": len(extraction_res["disagreements"]),
        "config_versions": data.get("config_versions"),
    }
    req = approvals.create_request(
        module=MODULE, action_type=rec["action_type"], title=title, summary=summary,
        payload={"case_id": case["id"], "subject_id": sid},
        requested_by=AGENT, requested_by_role=users.AI_ROLE,
        ai_recommendation=ai_rec, evidence=evidence,
        links=[{"type": "case", "id": case["id"], "rel": "concerns"}])
    data["recommendation_request_id"] = req["id"]
    _record_request(case, req, "ai_recommendation")
    if superseded_id:  # take the stale recommendation out of the approval queue
        approvals.withdraw(superseded_id, AGENT,
                           f"Superseded by {req['id']} after re-processing case {case['id']}.")
    return req, True


def process_case(case_id: str) -> dict:
    """Run the full pipeline on a case and file the AI recommendation (or set manual_review)."""
    case = _require(case_id)
    data = case["data"]
    sid = data["subject_id"]
    declared = data["declared"]

    prev_docs = {d["doc_id"]: d for d in data.get("documents") or []}
    already_q = {i for i, d in prev_docs.items() if d["status"] == "quarantined"}
    docs, llm_texts = kyc_documents.scan_subject_documents(
        sid, case_id=case_id, released=data.get("released_docs") or {}, already_quarantined=already_q)
    for d in docs:
        _add_link(case, {"type": "document", "id": d["doc_id"], "rel": "contains"})

    extraction_res = kyc_extraction.extract_documents(llm_texts)
    ai_disabled = extraction_res["ai_disabled"]

    cfg = {k: config_registry.get(k) for k in KYC_CONFIG_KEYS}
    versions = config_registry.active_versions()
    data["config_versions"] = {k: versions.get(k) for k in KYC_CONFIG_KEYS}
    data["config_values"] = cfg

    names = [declared.get("full_name")] + [f.get("full_name") for f in extraction_res["per_doc"].values()]
    screening_res = kyc_screening.screen_names([n for n in names if n], threshold=float(cfg["kyc.name_match_threshold"]))

    linked, link_info = _link_info(case)
    scoring_res = kyc_scoring.score_case(
        case_type=case["case_type"], subject_id=sid, declared=declared, per_doc=extraction_res["per_doc"],
        documents=docs, screening=screening_res, linked=linked, link_info=link_info,
        is_pep_flag=bool(declared.get("is_pep")))
    rec = kyc_scoring.recommend(scoring_res, linked=linked,
                                high_risk_threshold=float(cfg["kyc.high_risk_score_threshold"]),
                                edd_required_for_linked=bool(cfg["kyc.edd_required_for_linked_accounts"]))

    warning = _integrity_warning(docs)
    rationale = None
    if not ai_disabled:
        try:
            rationale = _rationale(_breakdown(case, scoring_res, rec, screening_res, docs, cfg), warning)
        except llm_gateway.AIDisabledError:
            ai_disabled = True

    data.update({
        "documents": docs,
        "extraction": extraction_res,
        "screening": screening_res,
        "linked": linked, "link_info": link_info,
        "scoring": scoring_res,
        "recommendation": rec,
        "integrity_warning": warning,
        "rationale": rationale,
        "ai_mode": "rules_only" if ai_disabled else "ai_assisted",
        "processing_runs": int(data.get("processing_runs") or 0) + 1,
        "last_processed_ts": db.now_iso(),
    })

    filed = None
    if case["status"] in FINAL_STATUSES:
        data["note"] = "Re-analysed after a final decision; status unchanged, nothing filed."
    elif ai_disabled:
        case["status"] = MANUAL
        data["note"] = ("AI disabled (kill switch): rules-only analysis; no AI recommendation filed. "
                        "A KYC officer must decide via a human-filed action.")
    else:
        req, newly = _file_recommendation(case, rec, scoring_res, screening_res, rationale, docs, extraction_res)
        filed = req["id"] if newly else None
        case["status"] = AWAITING
        data["note"] = None
    _save(case, AGENT, {"event": "processed", "score": scoring_res["score"],
                        "recommended_action": rec["action_type"], "ai_mode": data["ai_mode"],
                        "quarantined_docs": [d["doc_id"] for d in docs if d["status"] == "quarantined"],
                        "approval_request_filed": filed})
    return _require(case_id)


# ---------------------------------------------------------------- human actions
def file_human_action(case_id: str, action_type: str, user_id: str, reason: str) -> dict:
    """A human (kyc_officer / kyc_head) files a decision. Filing = maker sign-off.
    Tier 1 executes immediately; Tier 2 waits for a second, different human."""
    if action_type not in DECISION_ACTIONS:
        raise ValueError(f"Unsupported KYC action: {action_type} (use one of {', '.join(DECISION_ACTIONS)})")
    case = _require(case_id)
    sid = case["data"]["subject_id"]
    score = (case["data"].get("scoring") or {}).get("score")
    req = approvals.create_request(
        module=MODULE, action_type=action_type,
        title=f"KYC {CASE_TYPE_LABEL.get(case['case_type'], case['case_type'])} {sid}: "
              f"{ACTION_LABEL[action_type]} (human-filed)",
        summary=reason, payload={"case_id": case_id, "subject_id": sid, "human_filed": True},
        requested_by=user_id, requested_by_role=users.role_of(user_id) or "",
        evidence={"case_id": case_id, "score": score,
                  "rules_recommendation": (case["data"].get("recommendation") or {}).get("action_type")},
        links=[{"type": "case", "id": case_id, "rel": "concerns"}], requester_reason=reason)
    case = _require(case_id)  # a Tier-1 handler may already have updated it
    _record_request(case, req, "human_action")
    _save(case, user_id, {"event": "human_action_filed", "approval_request_id": req["id"],
                          "action_type": action_type})
    return approvals.get_request(req["id"])


def release_quarantined_document(case_id: str, doc_id: str, user_id: str, reason: str) -> dict:
    """File a Tier-2 request to release a quarantined document back to AI processing."""
    case = _require(case_id)
    doc = next((d for d in case["data"].get("documents") or [] if d["doc_id"] == doc_id), None)
    if doc is None:
        raise ValueError(f"Document {doc_id} is not part of case {case_id}.")
    if doc["status"] != "quarantined":
        raise ValueError(f"Document {doc_id} is not quarantined (status: {doc['status']}).")
    req = approvals.create_request(
        module=MODULE, action_type=ACTION_RELEASE,
        title=f"Release quarantined document {doc_id}",
        summary=(f"Release {doc['file']} (guard risk {doc['guard']['risk_score']}) back to AI processing. "
                 "Only its visible text will be sent; the gateway scans it again."),
        payload={"case_id": case_id, "subject_id": case["data"]["subject_id"], "doc_id": doc_id},
        requested_by=user_id, requested_by_role=users.role_of(user_id) or "",
        evidence={"doc_id": doc_id, "guard": doc["guard"], "hidden_text_preview": doc["hidden_text_preview"]},
        links=[{"type": "case", "id": case_id, "rel": "concerns"},
               {"type": "document", "id": doc_id, "rel": "releases"}],
        requester_reason=reason)
    case = _require(case_id)
    _record_request(case, req, "release")
    _save(case, user_id, {"event": "release_requested", "approval_request_id": req["id"], "doc_id": doc_id})
    return approvals.get_request(req["id"])


# ---------------------------------------------------------------- queries
def get_case(case_id: str) -> dict | None:
    return _load(case_id)


def list_cases(status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM cases WHERE module = ?"
    args: list[Any] = [MODULE]
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    sql += " ORDER BY created_ts DESC, rowid DESC"
    with db.connect() as conn:
        return [db.row_to_dict(r, ["data", "links"]) for r in conn.execute(sql, args).fetchall()]


# ---------------------------------------------------------------- approval handlers
def _approvers(request: dict) -> list[str]:
    return [d["user_id"] for d in request.get("decisions") or [] if d["decision"] == "approve"]


def _apply_decision(request: dict) -> dict:
    case_id = (request.get("payload") or {}).get("case_id")
    case = _require(case_id)
    action = request["action_type"]
    status = STATUS_FOR_ACTION[action]
    decision = {"action_type": action, "approval_request_id": request["id"],
                "requested_by": request["requested_by"], "approved_by": _approvers(request),
                "ts": db.now_iso(), "resulting_status": status}
    data = case["data"]
    data["decision"] = decision
    data.setdefault("decision_history", []).append(decision)
    if action == ACTION_EDD:
        data["risk_rating"] = "high"
        data["edd"] = {"opened_ts": decision["ts"], "approval_request_id": request["id"],
                       "procedure": "KP-05"}
    elif action == ACTION_APPROVE and data.get("risk_rating") in (None, ""):
        data["risk_rating"] = "low"
    case["status"] = status
    _add_link(case, {"type": "approval_request", "id": request["id"], "rel": "decided_by"})
    _save(case, "system", {"event": "decision_executed", "action_type": action,
                           "approval_request_id": request["id"], "approved_by": decision["approved_by"]})
    return {"case_id": case_id, "status": status, "risk_rating": data.get("risk_rating")}


def _on_reject(request: dict) -> dict:
    case_id = (request.get("payload") or {}).get("case_id")
    case = _load(case_id) if case_id else None
    if case is None:
        return {"note": "case not found"}
    data = case["data"]
    rej = {"approval_request_id": request["id"], "action_type": request["action_type"],
           "rejected_by": [d["user_id"] for d in request.get("decisions") or [] if d["decision"] == "reject"],
           "ts": db.now_iso()}
    data.setdefault("rejected_requests", []).append(rej)
    if request["id"] == data.get("recommendation_request_id") and case["status"] not in FINAL_STATUSES:
        case["status"] = MANUAL
        data["note"] = "AI recommendation rejected by a human; a KYC officer must file the decision."
    _save(case, "system", {"event": "request_rejected", **{k: rej[k] for k in ("approval_request_id", "action_type")}})
    return {"case_id": case_id, "status": case["status"]}


def _on_release(request: dict) -> dict:
    payload = request.get("payload") or {}
    case_id, doc_id = payload["case_id"], payload["doc_id"]
    case = _require(case_id)
    data = case["data"]
    requester_reason = next((d["reason"] for d in request.get("decisions") or []
                             if d["user_id"] == request["requested_by"]), None)
    data.setdefault("released_docs", {})[doc_id] = {
        "approval_request_id": request["id"], "requested_by": request["requested_by"],
        "approved_by": _approvers(request), "released_ts": db.now_iso(), "reason": requester_reason}
    for d in data.get("documents") or []:
        if d["doc_id"] == doc_id:
            d["status"] = "released"
            d["release"] = data["released_docs"][doc_id]
    _add_link(case, {"type": "approval_request", "id": request["id"], "rel": "released_by"})
    _save(case, "system", {"event": "document_released", "doc_id": doc_id, "approval_request_id": request["id"],
                           "approved_by": _approvers(request)})
    case = process_case(case_id)
    doc = next((d for d in case["data"]["documents"] if d["doc_id"] == doc_id), {})
    return {"case_id": case_id, "doc_id": doc_id, "doc_status": doc.get("status"),
            "case_status": case["status"], "score": case["data"]["scoring"]["score"],
            "recommended_action": case["data"]["recommendation"]["action_type"]}


for _a in DECISION_ACTIONS:
    approvals.register_handler(_a, _apply_decision)
    approvals.register_reject_handler(_a, _on_reject)
approvals.register_handler(ACTION_RELEASE, _on_release)
