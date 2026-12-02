"""Regulatory Analyser service API (used by the UI, demo script and tests).

AI analyses circulars and may FILE one Tier-2 `config.change_bundle` request; the new thresholds only
become active after two distinct humans (compliance_officer / risk_officer) approve it. The activation
handler itself lives in ctower.core.config_registry.
"""
from __future__ import annotations

from typing import Any

from ctower.core import approvals, audit, config_registry, users
from ctower.modules.regulatory import analyzer, corpus

MODULE = analyzer.MODULE
AGENT = analyzer.AGENT
FILER_ROLE = "compliance_officer"


class RegulatoryError(ValueError):
    """A governance rule for the regulatory module was violated (message is user-facing)."""


# ---------------------------------------------------------------- circulars
def list_circulars() -> list[dict]:
    """Corpus circulars, each with the latest analysis case (if any)."""
    cases = list_cases()
    out = []
    for c in corpus.list_circulars():
        latest = next((k for k in cases if (k.get("data") or {}).get("circular_id") == c["circular_id"]), None)
        out.append({**c, "latest_case_id": latest["id"] if latest else None,
                    "latest_case_status": latest["status"] if latest else None})
    return out


def get_circular(circular_id: str) -> dict | None:
    return corpus.get_circular(circular_id)


def list_procedures() -> list[dict]:
    return corpus.list_procedures()


# ---------------------------------------------------------------- analysis
def analyze_circular(circular_id: str, actor: str = AGENT) -> dict:
    return analyzer.analyze(circular_id, actor=actor)


def analyze_uploaded(name: str, text: str, actor: str = AGENT) -> dict:
    if not (text or "").strip():
        raise RegulatoryError("Uploaded circular is empty.")
    return analyzer.analyze(None, text=text, name=name, actor=actor)


# ---------------------------------------------------------------- cases
def _decorate(case: dict | None) -> dict | None:
    if case is None:
        return None
    rid = (case.get("data") or {}).get("approval_request_id")
    if rid:
        req = approvals.get_request(rid)
        case["approval_request"] = ({"id": req["id"], "status": req["status"], "title": req["title"]}
                                    if req else None)
    return case


def list_cases() -> list[dict]:
    return [_decorate(c) for c in analyzer.list_case_rows()]


def get_case(case_id: str) -> dict | None:
    return _decorate(analyzer.load_case(case_id))


# ---------------------------------------------------------------- proposals
def submit_proposals(case_id: str, *, user_id: str | None = None, reason: str | None = None,
                     keys: list[str] | None = None) -> dict:
    """File the case's grounded config changes as ONE Tier-2 `config.change_bundle` request.

    user_id None -> filed by the AI agent (needs 2 human approvals). Otherwise a compliance officer files it
    with a reason (filing counts as the maker sign-off; one more human must approve).
    """
    case = analyzer.load_case(case_id)
    if case is None:
        raise RegulatoryError(f"Case {case_id} not found.")
    data = case.get("data") or {}
    if case["status"] == analyzer.STATUS_INTEGRITY:
        raise RegulatoryError("Case has an integrity alert (prompt injection in the circular); "
                              "no proposals can be filed from it.")
    if case["status"] == analyzer.STATUS_SUBMITTED or data.get("approval_request_id"):
        raise RegulatoryError(f"Proposals from this case were already filed as {data.get('approval_request_id')}.")
    analysis = data.get("analysis") or {}
    changes = list(analysis.get("proposed_config_changes") or [])
    if keys is not None:
        unknown = set(keys) - {c["key"] for c in changes}
        if unknown:
            raise RegulatoryError(f"Not proposed in this case: {', '.join(sorted(unknown))}.")
        changes = [c for c in changes if c["key"] in set(keys)]
    if not changes:
        raise RegulatoryError("This case has no grounded config changes to submit.")

    # staleness: the registry must still hold the value the analysis was grounded on
    active = config_registry.get_all_active()
    stale = [c["key"] for c in changes
             if c["key"] not in active or not analyzer._same_value(active[c["key"]]["value"], c["current"])]
    if stale:
        raise RegulatoryError("Registry changed since the analysis (stale current value for "
                              f"{', '.join(stale)}); re-run the analysis.")

    if user_id is None:
        requested_by, role, requester_reason = AGENT, users.AI_ROLE, None
    else:
        role = users.role_of(user_id)
        if not users.is_human(user_id) or role != FILER_ROLE:
            raise RegulatoryError(f"Only a {FILER_ROLE} may file config proposals (user '{user_id}' "
                                  f"has role '{role}').")
        requested_by, requester_reason = user_id, reason

    circular_id = data.get("circular_id")
    bundle = [{"key": c["key"], "new_value": c["proposed"],
               "justification": f"{c.get('justification') or ''} Circular {circular_id}"
                                f"{' req ' + str(c['req_no']) if c.get('req_no') else ''}: \"{c['quote']}\"".strip()}
              for c in changes]
    links = [{"type": "case", "id": case_id, "rel": "derived_from"},
             {"type": "circular", "id": circular_id, "rel": "implements"}]
    ai_rec: dict[str, Any] = {
        "advisory_only": True,
        "recommendation": "approve",
        "rationale": analysis.get("summary"),
        "changes": [{"key": c["key"], "current": c["current"], "proposed": c["proposed"],
                     "quote": c["quote"], "affected_procedure": c.get("affected_procedure")} for c in changes],
        "mode": data.get("mode"), "llm_call_id": data.get("llm_call_id"),
        "grounding": analysis.get("grounding"),
    }
    evidence = {
        "case_id": case_id, "circular_id": circular_id, "circular_title": data.get("circular_title"),
        "source": data.get("source"),
        "quotes": {c["key"]: c["quote"] for c in changes},
        "affected_procedures": sorted({c["affected_procedure"] for c in changes if c.get("affected_procedure")}),
        "manual_gaps": [{"req_no": g.get("req_no"), "gap": g.get("gap")} for g in analysis.get("manual_gaps") or []],
        "grounding_failures": len(analysis.get("grounding_failures") or []),
        "config_snapshot": {c["key"]: data.get("config_snapshot", {}).get(c["key"]) for c in changes},
    }
    try:
        req = config_registry.propose_changes(
            bundle, requested_by=requested_by, requested_by_role=role, source_ref=circular_id, links=links,
            ai_recommendation=ai_rec, evidence=evidence, requester_reason=requester_reason)
    except approvals.ApprovalError as exc:
        raise RegulatoryError(str(exc)) from exc

    new_data = {**data, "approval_request_id": req["id"], "submitted_keys": [c["key"] for c in changes],
                "submitted_by": requested_by}
    new_links = list(case.get("links") or []) + [{"type": "approval_request", "id": req["id"],
                                                  "rel": "proposals_filed_as"}]
    analyzer.update_case(case_id, status=analyzer.STATUS_SUBMITTED, data=new_data, links=new_links)
    audit.append(requested_by, role, MODULE, "case_updated", "case", case_id,
                 {"status": analyzer.STATUS_SUBMITTED, "approval_request_id": req["id"],
                  "keys": [c["key"] for c in changes], "filed_by": requested_by})
    return req
