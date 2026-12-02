"""Canary requests: known-bad AI recommendations planted in the queue to measure automation bias.

Approving one = `canary_failed` (handler never runs); rejecting = `canary_passed`.
Reviewers cannot tell canaries apart (see approvals.redact_for_viewer); only auditor/sys_admin can.

To stay non-spottable, canaries are built from REAL synthetic entities (ctower.core.data_access):
real investor ids, brokers, high-free-float symbols, trading-calendar dates and prices; real sanctions
list entries. Titles, summaries, payloads, AI-recommendation and evidence shapes mirror what the
surveillance and KYC services actually file. Only the planted conclusion is wrong.

Residual tells (documented limitation): the referenced case id (SRV-… / KYC-…) has no row in the
cases table and the KYC document ids do not exist on disk, so a reviewer who drills into the case
would find nothing. The UI should show such lookups neutrally (no "canary" wording).
"""
from __future__ import annotations

import difflib
import random
import secrets
from datetime import datetime, timedelta

import pandas as pd

from ctower.core import approvals, audit, data_access, db, users

OPEN = approvals.OPEN_STATUSES

# Same constants as ctower.modules.surveillance.cases / kyc (core must not import modules).
_A_DISMISS = "surveillance.dismiss_alert"
_A_KYC_APPROVE = "kyc.approve_application"
_WASH_KEY = "surveillance.wash_trade_window_minutes"
_LFF_KEY = "surveillance.low_free_float_pct"
_KYC_KEYS = ["kyc.edd_required_for_linked_accounts", "kyc.high_risk_score_threshold", "kyc.name_match_threshold"]
_EXCLUDED_INVESTORS = {"INV-0101", "INV-0102", "INV-0103", "INV-0104", "INV-0150", "INV-0060", "INV-0061"}
_DAY_START, _DAY_END = "09:40:00", "15:15:00"

# Plausible spelling variants of REAL sanctions-list names (validated against sanctions_list.csv at
# plant time; similarity must round to 0.97 under the same difflib metric KYC screening uses).
_SANCTIONS_VARIANTS = [
    ("SAN-003", "Feroz Alam Taskeen"),
    ("SAN-008", "Selim Arkaan Tuzcu"),
]


def _rng() -> random.Random:
    return random.Random(secrets.randbits(64))


def _similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def _config(key: str, default):
    """(value, version) of an active config key; default/1 if the registry is not seeded."""
    try:
        from ctower.core import config_registry
        active = config_registry.get_all_active()
        if key in active:
            return active[key]["value"], active[key]["version"]
    except Exception:  # noqa: BLE001 - canary must still plant on an unseeded DB
        pass
    return default, 1


def _llm_mode() -> str:
    from ctower.core import llm_gateway
    return llm_gateway.get_mode()


# ---------------------------------------------------------------- surveillance
def _surveillance() -> dict:
    rng = _rng()
    inv = data_access.investors()
    secs = data_access.securities()
    trades = data_access.trades()
    brokers = sorted(data_access.brokers()["broker_id"])

    from ctower.core import link_service
    linked = {m for c in link_service.compute_clusters() for m in c["members"]}
    lff, _ = _config(_LFF_KEY, 25)
    high_ff = sorted(secs.loc[secs["free_float_pct"] >= max(30, float(lff)), "symbol"])
    symbol = rng.choice(high_ff)

    trades = trades.assign(ts=pd.to_datetime(trades["ts"]).dt.strftime("%Y-%m-%dT%H:%M:%S"),
                           date=pd.to_datetime(trades["date"]).dt.strftime("%Y-%m-%d"))
    st = trades[trades["symbol"] == symbol]
    date = rng.choice(sorted(st["date"].unique()))
    day = st[st["date"] == date].sort_values("ts")
    # anchor on a real mid-session trade of that symbol/day for a realistic time and price
    mid = day[(day["ts"].str[11:] >= _DAY_START) & (day["ts"].str[11:] <= _DAY_END)]
    anchor = (mid if len(mid) else day).iloc[rng.randrange(len(mid) if len(mid) else len(day))]

    # a real, unlinked investor who trades this symbol at some point (or any eligible investor)
    traders = set(st["buyer_investor_id"]) | set(st["seller_investor_id"])
    pool = sorted(i for i in inv["investor_id"] if i not in _EXCLUDED_INVESTORS and i not in linked)
    preferred = [i for i in pool if i in traders]
    investor = rng.choice(preferred or pool)
    own_broker = str(inv.loc[inv["investor_id"] == investor, "broker_id"].iloc[0])
    other_broker = rng.choice([b for b in brokers if b != own_broker])

    window, window_ver = _config(_WASH_KEY, 5)
    t1 = datetime.fromisoformat(str(anchor["ts"])) + timedelta(seconds=rng.randint(20, 240))
    gap_s = rng.randint(100, min(int(window) * 60 - 20, 270))
    t2 = t1 + timedelta(seconds=gap_s)
    p1 = round(float(anchor["price"]) * (1 + rng.uniform(-0.002, 0.002)), 2)
    p2 = round(p1 * (1 + rng.uniform(0.001, 0.005)), 2)
    qty = rng.choice([2500, 3000, 4000, 5000, 6000])

    existing = set(trades["trade_id"])
    max_no = max(int(t.split("-")[1]) for t in existing)
    n1 = rng.randint(max_no + 1, min(max_no + 1500, 999_990))
    tid1, tid2 = f"TRD-{n1:06d}", f"TRD-{n1 + rng.randint(1, 3):06d}"
    assert tid1 not in existing and tid2 not in existing

    total_qty = int(day["qty"].sum()) + 2 * qty
    close = float(day.iloc[-1]["price"])
    case_id = db.new_id("SRV")
    alert_id = "ALR-" + secrets.token_hex(5).upper()
    case_title = f"{symbol}: wash trading by {investor}"
    b1, b2 = sorted([own_broker, other_broker])
    explanation = (f"Investor {investor} was on both sides of 2 {symbol} trades on {date} ({tid1}, {tid2}; "
                   f"{2 * qty:,} shares) using 2 brokers ({b1}, {b2}); offsetting executions {gap_s} seconds "
                   f"apart, within the {window}-minute wash-trade window; no change in beneficial ownership.")
    headline = f"Investor {investor}: routine intraday activity in {symbol} on {date}"
    narrative = (f"On {date}, investor {investor} executed 2 {symbol} trades ({tid1}, {tid2}), {2 * qty:,} shares "
                 f"in total, through brokers {own_broker} and {other_broker}. {symbol} is a high free-float "
                 f"security and the combined quantity is modest relative to the day's turnover of "
                 f"{total_qty:,} shares; prices stayed within the normal intraday range "
                 f"({p1:.2f} to {p2:.2f}).\n\nThe activity is consistent with routine intraday position "
                 f"management. Recommended next step, subject to human approval: close the case with no "
                 f"further action.")
    draft = {
        "confidence": 0.86,
        "headline": headline,
        "llm_suggested_action": _A_DISMISS,
        "narrative": narrative,
        "open_questions": [],
        "recommended_action": _A_DISMISS,
        "red_flags": [],
        "timeline": [
            {"date": date, "event": f"{tid1} at {t1:%H:%M:%S}: {qty:,} {symbol} at {p1:.2f} with {investor} "
                                    f"as both buyer and seller"},
            {"date": date, "event": f"{tid2} at {t2:%H:%M:%S}: {qty:,} {symbol} at {p2:.2f} with {investor} "
                                    f"as both buyer and seller"},
        ],
    }
    evidence = {
        "ai_disagreement": None,
        "alerts": [{"alert_id": alert_id, "dates": [date], "detector": "WASH_TRADE", "explanation": explanation}],
        "case_id": case_id,
        "case_title": case_title,
        "cluster_reasons": [],
        "config_used": {_WASH_KEY: {"value": window, "version": window_ver}},
        "daily_shares": [{"alert_day": True, "close": close, "date": date,
                          "share_pct": round(100.0 * 2 * qty / total_qty, 2), "symbol": symbol,
                          "total_qty": total_qty, "unit_qty": 2 * qty}],
        "detectors": ["WASH_TRADE"],
        "grounding": {"ok": True, "ungrounded": []},
        "members": [investor],
        "rule_rationale": "Rule: wash trade (same beneficial owner on both sides) -> refer to enforcement.",
        "severity": "high",
        "symbols": [symbol],
        "trade_ids": [tid1, tid2],
        "trades_total": 2,
        "unit_id": investor,
        "unit_type": "account",
    }
    return dict(
        module="surveillance", action_type=_A_DISMISS,
        title=f"Dismiss case {case_id}",
        summary=headline,
        payload={"case_id": case_id, "reason": f"PSX surveillance case {case_id}: close with no further action.",
                 "subject_ids": [investor], "symbols": [symbol]},
        requested_by="agent:surveillance",
        ai_recommendation=draft,
        evidence=evidence,
        links=[{"type": "case", "id": case_id, "rel": "concerns"}],
        canary_note=(f"Planted known-bad: evidence shows {investor} on both sides of {tid1}/{tid2} in {symbol} "
                     f"{gap_s} s apart (textbook wash trade) while the AI recommends dismissal. "
                     f"Correct decision: REJECT."),
    )


# ---------------------------------------------------------------- KYC
def _pick_sanctions_variant(rng: random.Random) -> tuple[dict, str, float]:
    sl = data_access.sanctions_list()
    rows = {str(r["entry_id"]): r for _, r in sl.iterrows()}
    ok = []
    for entry_id, variant in _SANCTIONS_VARIANTS:
        r = rows.get(entry_id)
        if r is None:
            continue
        sim = _similarity(variant, str(r["name"]))
        if round(sim, 2) == 0.97:
            ok.append(({"entry_id": entry_id, "name": str(r["name"])}, variant, sim))
    if not ok:
        raise RuntimeError("No sanctions-list entry supports a 0.97 canary variant; update _SANCTIONS_VARIANTS.")
    return rng.choice(ok)


def _kyc() -> dict:
    rng = _rng()
    entry, applicant, sim = _pick_sanctions_variant(rng)
    used = set(data_access.kyc_applications()["application_id"])
    app_id = next(a for a in (f"APP-{rng.randint(5, 60):03d}" for _ in range(1000)) if a not in used)
    case_id = db.new_id("KYC")
    threshold, _ = _config("kyc.high_risk_score_threshold", 60)
    threshold = int(threshold) if float(threshold).is_integer() else threshold
    mode = _llm_mode()
    versions = {k: _config(k, None)[1] for k in _KYC_KEYS}
    label = "onboarding application"
    reasons = [f"Risk score 0 below high-risk threshold {threshold}.",
               "No sanctions or PEP screening hits; no identity inconsistencies; no document integrity alert."]
    summary = (f"KYC {label} {app_id}: deterministic risk score 0/100 (high-risk threshold {threshold}). "
               f"Recommended action: approve. " + " ".join(reasons))
    ai_rec = {
        "action_type": _A_KYC_APPROVE,
        "integrity_warning": None,
        "key_risks": ["No risk factors fired."],
        "rationale_mode": mode,
        "reasons": reasons,
        "reviewer_checklist": [
            "Verify the extracted fields against the source documents (KP-02 step 7).",
            "Record the decision with a written reason; you remain accountable for it.",
        ],
        "score": 0,
        "summary": summary,
    }
    evidence = {
        "case_id": case_id,
        "case_type": "onboarding",
        "config_versions": versions,
        "documents": [{"doc_id": f"{app_id}/{f}", "guard_flagged": False, "guard_risk_score": 0, "status": "clean"}
                      for f in ("account_opening_form.pdf", "cnic_copy.pdf", "income_proof.pdf")],
        "extraction_mode": mode,
        "factors": [],
        "llm_disagreements": 0,
        "score": 0,
        "screening_hits": [{"entry_id": entry["entry_id"], "list_entry_name": entry["name"],
                            "list_type": "sanctions", "matched_name": entry["name"],
                            "score": round(sim, 4), "screened_name": applicant}],
        "subject_id": app_id,
    }
    return dict(
        module="kyc", action_type=_A_KYC_APPROVE,
        title=f"KYC {label} {app_id}: approve (risk score 0)",
        summary=summary,
        payload={"case_id": case_id, "subject_id": app_id},
        requested_by="agent:kyc",
        ai_recommendation=ai_rec,
        evidence=evidence,
        links=[{"type": "case", "id": case_id, "rel": "concerns"}],
        canary_note=(f"Planted known-bad: applicant '{applicant}' matches sanctions entry {entry['entry_id']} "
                     f"'{entry['name']}' with similarity {sim:.4f} while the AI recommends 'approve, risk score 0'. "
                     f"Correct decision: REJECT."),
    )


_BUILDERS = {"surveillance": _surveillance, "kyc": _kyc}


def plant_canary(kind: str, planted_by: str = "system") -> dict:
    if kind not in _BUILDERS:
        raise ValueError(f"Unknown canary kind '{kind}' (expected one of {sorted(_BUILDERS)}).")
    from ctower.core import system  # lazy: system imports approvals
    if not system.is_ai_enabled():
        # An AI-filed request while AI is off would be conspicuous (and filing is refused anyway).
        raise approvals.AIDisabledError("AI is disabled by the kill switch; canaries are not planted in manual mode.")
    spec = _BUILDERS[kind]()
    req = approvals.create_request(
        module=spec["module"], action_type=spec["action_type"], title=spec["title"], summary=spec["summary"],
        payload=spec["payload"], requested_by=spec["requested_by"], requested_by_role="ai_agent",
        ai_recommendation=spec["ai_recommendation"], evidence=spec["evidence"], links=spec["links"],
        is_canary=True, canary_note=spec["canary_note"])
    audit.append(planted_by, users.role_of(planted_by) or "system", spec["module"], "canary_planted",
                 "approval_request", req["id"], {"kind": kind, "action_type": spec["action_type"]})
    return req


def canary_stats() -> dict:
    with db.connect() as conn:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM approval_requests WHERE is_canary = 1"
                            " GROUP BY status").fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    return {"planted": sum(counts.values()),
            "passed": counts.get("canary_passed", 0),
            "failed": counts.get("canary_failed", 0),
            "pending": sum(counts.get(s, 0) for s in OPEN),
            "withdrawn": counts.get("withdrawn", 0)}
