"""Deterministic, explainable KYC risk scoring and recommendation (KP-02 step 4/5, KP-05).

Every point in the score comes from a named factor with evidence. The LLM never changes
the score or the recommended action; it only explains them.

Factors (score capped at 100):
    sanctions_hit            +60
    pep                      +30
    inconsistency            +15 per inconsistent field (name/cnic/dob/address/phone), max +30
    linked_to_alert_cluster  +25
    income_turnover_mismatch +15  (turnover / monthly income > 10)
    document_integrity_alert +40
    missing_required_doc     +10 per missing / unusable required document
"""
from __future__ import annotations

from typing import Any

from ctower.core import data_access
from ctower.modules.kyc.documents import REQUIRED_DOC_TYPES
from ctower.modules.kyc.extraction import normalise

POINTS = {
    "sanctions_hit": 60,
    "pep": 30,
    "inconsistency": 15,
    "linked_to_alert_cluster": 25,
    "income_turnover_mismatch": 15,
    "document_integrity_alert": 40,
    "missing_required_doc": 10,
}
INCONSISTENCY_CAP = 30
SCORE_CAP = 100
TURNOVER_RATIO_LIMIT = 10.0
CONSISTENCY_FIELDS = ["full_name", "cnic", "dob", "address", "phone"]
IDENTITY_FIELDS = {"full_name", "cnic", "dob"}
FIELD_LABEL = {"full_name": "name", "cnic": "CNIC", "dob": "date of birth", "address": "address",
               "phone": "phone"}

ACTION_APPROVE = "kyc.approve_application"
ACTION_RETURN = "kyc.reject_application"
ACTION_EDD = "kyc.mark_high_risk_edd"


def mask(field: str, value: Any) -> str:
    """Mask CNIC / phone so evidence and audit never carry the raw value."""
    if value is None:
        return "(absent)"
    s = str(value)
    if field in ("cnic", "phone"):
        digits = [c for c in s if c.isdigit()]
        tail = "".join(digits[-3:])
        return f"***{tail}" if tail else "***"
    return s


# ---------------------------------------------------------------- turnover
def investor_turnover(investor_id: str) -> dict:
    """Monthly turnover (buy + sell value, each trade counted once) from trades.csv."""
    t = data_access.trades()
    mine = t[(t["buyer_investor_id"] == investor_id) | (t["seller_investor_id"] == investor_id)].copy()
    if mine.empty:
        return {"months": {}, "max_month": None, "max_month_turnover_pkr": 0.0, "by_symbol": {},
                "trades": 0}
    mine["value"] = mine["price"].astype(float) * mine["qty"].astype(float)
    mine["month"] = mine["date"].dt.strftime("%Y-%m")
    months = {m: round(float(v), 2) for m, v in mine.groupby("month")["value"].sum().items()}
    max_month = max(months, key=months.get)
    in_max = mine[mine["month"] == max_month]
    by_symbol = {s: round(float(v), 2) for s, v in in_max.groupby("symbol")["value"].sum().items()}
    return {"months": months, "max_month": max_month, "max_month_turnover_pkr": months[max_month],
            "by_symbol": by_symbol, "trades": int(len(mine))}


def income_turnover_check(*, case_type: str, subject_id: str, declared: dict) -> dict:
    income = declared.get("monthly_income_pkr")
    try:
        income = float(income) if income not in (None, "") else None
    except (TypeError, ValueError):
        income = None
    if case_type == "onboarding":
        exp = declared.get("expected_monthly_turnover_pkr")
        try:
            turnover = float(exp) if exp not in (None, "") else None
        except (TypeError, ValueError):
            turnover = None
        basis = "declared expected monthly turnover"
        detail: dict = {}
    else:
        detail = investor_turnover(subject_id)
        turnover = detail["max_month_turnover_pkr"]
        basis = f"actual turnover in {detail['max_month']}" if detail["max_month"] else "actual turnover (no trades)"
    ratio = (turnover / income) if (turnover is not None and income) else None
    return {"basis": basis, "monthly_income_pkr": income, "turnover_pkr": turnover,
            "ratio": round(ratio, 2) if ratio is not None else None, "limit": TURNOVER_RATIO_LIMIT,
            "mismatch": bool(ratio is not None and ratio > TURNOVER_RATIO_LIMIT), "detail": detail}


# ---------------------------------------------------------------- consistency
def find_inconsistencies(declared: dict, per_doc: dict[str, dict]) -> list[dict]:
    """Fields whose normalised values differ between the declared record and/or documents."""
    out = []
    for f in CONSISTENCY_FIELDS:
        sources: list[tuple[str, Any]] = []
        if declared.get(f) not in (None, ""):
            sources.append(("declared", declared.get(f)))
        for doc_id, fields in per_doc.items():
            if (fields or {}).get(f) not in (None, ""):
                sources.append((doc_id.split("/", 1)[-1], fields[f]))
        distinct = {normalise(f, v) for _, v in sources} - {None}
        if len(distinct) > 1:
            out.append({"field": f, "identity_field": f in IDENTITY_FIELDS,
                        "values": [{"source": s, "value": mask(f, v)} for s, v in sources]})
    return out


# ---------------------------------------------------------------- scoring
def score_case(*, case_type: str, subject_id: str, declared: dict, per_doc: dict[str, dict],
               documents: list[dict], screening: dict, linked: bool, link_info: dict | None,
               is_pep_flag: bool = False) -> dict:
    factors: list[dict] = []

    def add(factor: str, points: int, evidence: str, **extra) -> None:
        factors.append({"factor": factor, "points": points, "evidence": evidence, **extra})

    hits = screening.get("hits", [])
    san = [h for h in hits if h["list_type"] == "sanctions"]
    pep = [h for h in hits if h["list_type"] == "pep"]
    if san:
        h = san[0]
        add("sanctions_hit", POINTS["sanctions_hit"],
            f"'{h['screened_name']}' matches sanctions entry {h['entry_id']} '{h['list_entry_name']}' "
            f"({h['matched_on']} '{h['matched_name']}') with similarity {h['score']:.4f} "
            f">= threshold {screening['threshold']}")
    if pep or is_pep_flag:
        if pep:
            h = pep[0]
            ev = (f"'{h['screened_name']}' matches PEP entry {h['entry_id']} '{h['list_entry_name']}' "
                  f"({h['detail']}) with similarity {h['score']:.4f}")
        else:
            ev = "Investor record is flagged is_pep = True"
        add("pep", POINTS["pep"], ev)

    inconsistencies = find_inconsistencies(declared, per_doc)
    budget = INCONSISTENCY_CAP
    for inc in inconsistencies:
        pts = min(POINTS["inconsistency"], budget)
        budget -= pts
        vals = ", ".join(f"{v['source']}={v['value']}" for v in inc["values"])
        add("inconsistency", pts,
            f"{FIELD_LABEL[inc['field']]} differs: {vals}" + ("" if pts else " (inconsistency cap of 30 reached)"),
            field=inc["field"])

    if linked:
        info = link_info or {}
        ev = "Subject is linked to a surveillance-alert cluster"
        if info.get("cluster_id"):
            ev += f" {info['cluster_id']} (reasons: {', '.join(info.get('reasons') or []) or 'n/a'}; " \
                  f"{len(info.get('members') or [])} members)"
        if info.get("trigger"):
            ev += f"; {info['trigger']}"
        add("linked_to_alert_cluster", POINTS["linked_to_alert_cluster"], ev)

    turnover = income_turnover_check(case_type=case_type, subject_id=subject_id, declared=declared)
    if turnover["mismatch"]:
        add("income_turnover_mismatch", POINTS["income_turnover_mismatch"],
            f"{turnover['basis']} PKR {turnover['turnover_pkr']:,.0f} vs declared monthly income "
            f"PKR {turnover['monthly_income_pkr']:,.0f} = {turnover['ratio']}x (> {TURNOVER_RATIO_LIMIT:g}x)")

    flagged = [d for d in documents if d["status"] in ("quarantined", "released")]
    if flagged:
        parts = []
        for d in flagged:
            types = sorted({f["type"] for f in d["guard"]["findings"]})
            parts.append(f"{d['file']} ({d['status']}; guard risk {d['guard']['risk_score']}; "
                         f"findings: {', '.join(types)})")
        add("document_integrity_alert", POINTS["document_integrity_alert"],
            "Injection guard flagged hidden or instruction-like content aimed at the AI in: "
            + "; ".join(parts), documents=[d["doc_id"] for d in flagged])

    usable = {d["doc_type"] for d in documents if d["status"] in ("clean", "released")}
    present = {d["doc_type"] for d in documents}
    for dt, label in REQUIRED_DOC_TYPES.items():
        if dt not in usable:
            why = "quarantined (not usable)" if dt in present else "not provided"
            add("missing_required_doc", POINTS["missing_required_doc"], f"{label} {why}", doc_type=dt)

    raw = sum(f["points"] for f in factors)
    return {"score": min(SCORE_CAP, raw), "raw_score": raw, "capped": raw > SCORE_CAP,
            "factors": factors, "inconsistencies": inconsistencies, "turnover": turnover,
            "identity_inconsistency": any(i["identity_field"] for i in inconsistencies)}


def recommend(scoring: dict, *, linked: bool, high_risk_threshold: float,
              edd_required_for_linked: bool) -> dict:
    """Deterministic recommended action + reasons."""
    names = {f["factor"] for f in scoring["factors"]}
    score = scoring["score"]
    reasons: list[str] = []
    if "document_integrity_alert" in names:
        reasons.append("Document integrity alert: a document contained hidden instructions aimed at the AI "
                       "and was quarantined (automatic escalation).")
    if "sanctions_hit" in names:
        reasons.append("Sanctions screening hit at or above the name-match threshold.")
    if "pep" in names:
        reasons.append("Politically exposed person: EDD and senior approval required (KP-05 step 4).")
    if score >= high_risk_threshold:
        reasons.append(f"Risk score {score} >= high-risk threshold {high_risk_threshold:g} (KP-02 step 5).")
    if linked and edd_required_for_linked:
        reasons.append("Linked to a surveillance-alert cluster and kyc.edd_required_for_linked_accounts = true "
                       "(EDD mandatory, KP-05).")
    if reasons:
        return {"action_type": ACTION_EDD, "reasons": reasons}

    if scoring["identity_inconsistency"]:
        fields = [FIELD_LABEL[i["field"]] for i in scoring["inconsistencies"] if i["identity_field"]]
        return {"action_type": ACTION_RETURN,
                "reasons": [f"Identity data inconsistent across declared data / documents ({', '.join(fields)}): "
                            "return to the intermediary for correction before any approval.",
                            f"Risk score {score} below high-risk threshold {high_risk_threshold:g}."]}

    reasons = [f"Risk score {score} below high-risk threshold {high_risk_threshold:g}.",
               "No sanctions or PEP screening hits; no identity inconsistencies; no document integrity alert."]
    if linked:
        reasons.append("Linked to a surveillance-alert cluster, but kyc.edd_required_for_linked_accounts = false: "
                       "EDD for linked accounts is at the officer's discretion (KP-05 step 5).")
    other = [FIELD_LABEL[i["field"]] for i in scoring["inconsistencies"]]
    if other:
        reasons.append(f"Non-identity inconsistencies to verify: {', '.join(other)}.")
    return {"action_type": ACTION_APPROVE, "reasons": reasons}
