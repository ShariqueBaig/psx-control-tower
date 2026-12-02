"""Surveillance cases: storage, evidence assembly, deterministic scoring/recommendation and the
deterministic analyst-note template used as the LLM mock.

Principles applied here:
  - Severity and recommended action are decided by rules, never by the LLM.
  - Evidence contains investor ids, broker ids, trade data and link-reason codes only (no PII).
  - The AI narrative is checked so that every number it states appears in the evidence it was given.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ctower.core import db
from ctower.modules.surveillance import detectors as det

MODULE = "surveillance"
CASE_TYPE = "market_abuse"
AGENT = "agent:surveillance"

A_REFER = "surveillance.refer_to_enforcement"
A_DISMISS = "surveillance.dismiss_alert"
A_KYC = "surveillance.request_kyc_rereview"
ACTIONS = (A_REFER, A_DISMISS, A_KYC)

# Case statuses
S_OPEN = "open"
S_MANUAL = "manual_review"              # AI disabled: rules-only case, humans decide what to file
S_AWAITING = "awaiting_decision"        # a recommendation request is in the approval queue
S_REFERRED = "referred"
S_DISMISSED = "dismissed"
S_KYC = "kyc_rereview_requested"
CLOSED_STATUSES = (S_REFERRED, S_DISMISSED)

MAX_EVIDENCE_TRADES = 50
MAX_LLM_TRADES = 20

DETECTOR_LABEL = {det.WASH_TRADE: "wash trade", det.CONCENTRATION: "concentration",
                  det.PRE_ANNOUNCEMENT: "pre-announcement trading"}

_JSON = ["data", "links"]


# ---------------------------------------------------------------- storage
def _row(r) -> dict | None:
    return db.row_to_dict(r, _JSON) if r else None


def load_case(case_id: str) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM cases WHERE id = ? AND module = ?", (case_id, MODULE)).fetchone()
    return _row(r)


def list_cases(status: str | list[str] | None = None) -> list[dict]:
    sql = "SELECT * FROM cases WHERE module = ?"
    args: list[Any] = [MODULE]
    if status is not None:
        sts = [status] if isinstance(status, str) else list(status)
        if not sts:
            return []
        sql += f" AND status IN ({','.join('?' * len(sts))})"
        args += sts
    sql += " ORDER BY created_ts ASC, rowid ASC"
    with db.connect() as conn:
        return [_row(r) for r in conn.execute(sql, args).fetchall()]


def insert_case(*, case_id: str, status: str, title: str, severity: str, data: dict, links: list[dict]) -> dict:
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute("INSERT INTO cases(id, module, case_type, status, title, severity, data_json, links_json,"
                     " created_ts, updated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (case_id, MODULE, CASE_TYPE, status, title, severity, db.dumps(data), db.dumps(links),
                      now, now))
    return load_case(case_id)


def mutate_case(case_id: str, fn: Callable[[dict], None]) -> dict:
    """Load -> fn(case) mutates case['data'/'links'/'status'/'title'/'severity'] in place -> save (atomic)."""
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        r = conn.execute("SELECT * FROM cases WHERE id = ? AND module = ?", (case_id, MODULE)).fetchone()
        if r is None:
            raise KeyError(f"Surveillance case {case_id} not found")
        case = _row(r)
        fn(case)
        conn.execute("UPDATE cases SET status = ?, title = ?, severity = ?, data_json = ?, links_json = ?,"
                     " updated_ts = ? WHERE id = ?",
                     (case["status"], case["title"], case["severity"], db.dumps(case["data"]),
                      db.dumps(case["links"]), db.now_iso(), case_id))
    return load_case(case_id)


def add_history(case: dict, event: str, detail: str, actor: str = "system") -> None:
    case["data"].setdefault("history", []).append(
        {"ts": db.now_iso(), "actor": actor, "event": event, "detail": detail})


def merge_links(*groups: list[dict]) -> list[dict]:
    out, seen = [], set()
    for g in groups:
        for l in g or []:
            k = (l.get("type"), str(l.get("id")), l.get("rel"))
            if k not in seen:
                seen.add(k)
                out.append(l)
    return out


# ---------------------------------------------------------------- deterministic scoring
def detectors_of(alerts: list[dict]) -> list[str]:
    present = {a["detector"] for a in alerts}
    return [d for d in det.DETECTORS if d in present]


def severity(alerts: list[dict]) -> str:
    ds = detectors_of(alerts)
    return "high" if (det.WASH_TRADE in ds or len(ds) >= 2) else "medium"


def recommended_action_type(unit_type: str, alerts: list[dict]) -> str:
    """Rules (not the LLM) decide:
    wash trade -> refer to enforcement; linked cluster (concentration / pre-announcement) -> KYC re-review;
    single account trading ahead of an announcement -> refer; single-account concentration -> KYC re-review."""
    ds = detectors_of(alerts)
    if det.WASH_TRADE in ds:
        return A_REFER
    if unit_type == "cluster":
        return A_KYC
    if det.PRE_ANNOUNCEMENT in ds:
        return A_REFER
    return A_KYC


def config_used(alerts: list[dict]) -> dict[str, dict]:
    """{key: {value, version}} over every threshold the alerts were raised under (latest stamp wins)."""
    out: dict[str, dict] = {}
    for a in alerts:
        vers = a.get("config_versions") or {}
        for k, v in (a.get("threshold_refs") or {}).items():
            out[k] = {"value": v, "version": vers.get(k)}
    return dict(sorted(out.items()))


def config_links(alerts: list[dict]) -> list[dict]:
    ids = []
    for a in alerts:
        vers = a.get("config_versions") or {}
        for k in (a.get("threshold_refs") or {}):
            if vers.get(k) is not None:
                ids.append(f"{k}@v{vers[k]}")
    return [{"type": "config", "id": i, "rel": "detected_under"} for i in sorted(set(ids))]


def subject_links(members: list[str]) -> list[dict]:
    return [{"type": "investor", "id": m, "rel": "subject"} for m in members]


# ---------------------------------------------------------------- facts & evidence
def _span(dates: list[str]) -> str:
    return dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"


def compute_facts(case_core: dict, alerts: list[dict]) -> dict:
    """Plain numbers the narrative may use (all derived deterministically from the alerts)."""
    facts: dict[str, Any] = {"unit_id": case_core["unit_id"], "unit_type": case_core["unit_type"],
                             "n_members": len(case_core["members"]), "members": case_core["members"],
                             "cluster_reasons": case_core["cluster_reasons"],
                             "detectors": detectors_of(alerts), "n_alerts": len(alerts)}
    wash = [a for a in alerts if a["detector"] == det.WASH_TRADE]
    if wash:
        facts["wash"] = [{"symbol": a["symbol"], "date": a["dates"][0], "trade_ids": a["trade_ids"],
                          "n_trades": a["metrics"]["n_trades"], "total_qty": a["metrics"]["total_qty"],
                          "brokers": a["metrics"]["brokers"], "n_brokers": a["metrics"]["n_brokers"],
                          "min_gap_seconds": a["metrics"]["min_gap_seconds"],
                          "window_minutes": a["metrics"]["window_minutes"],
                          "trades": a["metrics"]["trades"]} for a in wash]
    conc = [a for a in alerts if a["detector"] == det.CONCENTRATION]
    if conc:
        by_sym: dict[str, list[dict]] = {}
        for a in conc:
            by_sym.setdefault(a["symbol"], []).append(a)
        facts["concentration"] = []
        for sym, al in sorted(by_sym.items()):
            al = sorted(al, key=lambda a: a["dates"][0])
            shares = [a["metrics"]["share_pct"] for a in al]
            brokers = sorted({b for a in al for b in a["metrics"]["brokers"]})
            facts["concentration"].append({
                "symbol": sym, "dates": [a["dates"][0] for a in al], "n_days": len(al),
                "min_share_pct": min(shares), "max_share_pct": max(shares),
                "unit_qty_total": sum(a["metrics"]["unit_qty"] for a in al),
                "n_trades": sum(a["metrics"]["n_trades"] for a in al),
                "internal_trades": sum(a["metrics"]["internal_trades"] for a in al),
                "max_single_member_share_pct": max(a["metrics"]["max_single_member_share_pct"] for a in al),
                "brokers": brokers, "n_brokers": len(brokers),
                "free_float_pct": al[0]["metrics"]["free_float_pct"],
                "threshold_pct": al[-1]["threshold_refs"][det.K_CONC],
                "low_free_float_pct": al[-1]["threshold_refs"][det.K_LFF],
            })
    pre = [a for a in alerts if a["detector"] == det.PRE_ANNOUNCEMENT]
    if pre:
        facts["pre_announcement"] = [{k: a["metrics"][k] for k in (
            "announcement_id", "announcement_date", "announcement_title", "window_days", "window_start",
            "window_end", "pre_window_date", "close_before", "close_end", "price_move_pct", "share_pct",
            "unit_qty", "window_qty", "n_trades", "internal_trades", "n_brokers")}
            | {"symbol": a["symbol"], "min_price_move_pct": a["threshold_refs"][det.K_MOVE],
               "participation_threshold_pct": a["threshold_refs"][det.K_CONC]} for a in pre]
    return facts


def build_evidence(case_core: dict, alerts: list[dict], md: det.MarketData,
                   cluster: dict | None) -> dict:
    members = set(case_core["members"])
    trade_ids: list[str] = []
    for a in alerts:
        trade_ids += a.get("trade_ids") or []
    uniq = sorted({t for t in trade_ids if t in md.by_id}, key=lambda i: (md.by_id[i]["ts"], i))
    rows = []
    for tid in uniq[:MAX_EVIDENCE_TRADES]:
        t = md.by_id[tid]
        rows.append({"trade_id": tid, "ts": t["ts"].isoformat(), "date": t["date"], "symbol": t["symbol"],
                     "price": t["price"], "qty": t["qty"],
                     "buyer_investor_id": t["buyer"], "buyer_broker_id": t["buyer_broker"],
                     "seller_investor_id": t["seller"], "seller_broker_id": t["seller_broker"],
                     "both_sides_in_unit": t["buyer"] in members and t["seller"] in members})
    symbols = sorted({a["symbol"] for a in alerts})
    alert_dates = {d for a in alerts for d in a["dates"]}
    daily = []
    for sym in symbols:
        for r in det.unit_daily_shares(md, sym, members):
            daily.append({"symbol": sym, **r, "alert_day": r["date"] in alert_dates})
    path = [{"symbol": sym, **r} for sym in symbols for r in det.price_path(md, sym)]
    ann_ids = {a.get("announcement_id") for a in alerts if a.get("announcement_id")}
    anns = [{"announcement_id": x["announcement_id"], "date": x["date"], "symbol": x["symbol"],
             "title": x["title"], "category": x["category"], "price_sensitive": x["price_sensitive"],
             "summary": x["summary"]} for x in md.announcements if x["announcement_id"] in ann_ids]
    secs = {s: {"symbol": s, "issuer": md.securities[s]["issuer"], "sector": md.securities[s]["sector"],
                "free_float_pct": md.securities[s]["free_float_pct"]} for s in symbols if s in md.securities}
    return {
        "facts": compute_facts(case_core, alerts),
        "trades": rows, "trades_total": len(uniq), "trades_truncated": len(uniq) > MAX_EVIDENCE_TRADES,
        "daily_shares": daily, "price_path": path, "announcements": anns,
        "securities": list(secs.values()),
        "cluster": ({"cluster_id": cluster["cluster_id"], "members": list(cluster["members"]),
                     "reasons": list(cluster.get("reasons") or [])} if cluster else None),
    }


def case_title(case_core: dict, alerts: list[dict]) -> str:
    labels = " + ".join(DETECTOR_LABEL[d] for d in detectors_of(alerts))
    syms = ", ".join(sorted({a["symbol"] for a in alerts}))
    if case_core["group"] == "WASH":
        return f"{syms}: wash trading by {case_core['unit_id']}"
    who = (f"linked cluster {case_core['unit_id']}" if case_core["unit_type"] == "cluster"
           else f"account {case_core['unit_id']}")
    return f"{syms}: {who} - {labels}"


def action_reason(case_id: str, case_core: dict, alerts: list[dict], action_type: str) -> str:
    """Deterministic reason text for the recommended action's payload."""
    expl = " ".join(a["explanation"] for a in alerts[:3])
    more = f" (+{len(alerts) - 3} more alerts)" if len(alerts) > 3 else ""
    if action_type == A_KYC:
        return (f"PSX surveillance case {case_id}: {expl}{more} Please re-review KYC of "
                f"{', '.join(case_core['members'])}: source of funds, relationship between the account holders "
                f"and beneficial ownership. Linkage alone is not evidence of misconduct.")
    if action_type == A_REFER:
        return f"PSX surveillance case {case_id}: {expl}{more} Refer for formal inquiry."
    return f"PSX surveillance case {case_id}: close with no further action."


def action_payload(case_id: str, case_core: dict, alerts: list[dict], action_type: str,
                   reason: str | None = None) -> dict:
    p = {"case_id": case_id, "subject_ids": list(case_core["members"]),
         "symbols": sorted({a["symbol"] for a in alerts}),
         "reason": reason or action_reason(case_id, case_core, alerts, action_type)}
    if case_core["unit_type"] == "cluster":
        p["cluster_id"] = case_core["unit_id"]
    return p


# ---------------------------------------------------------------- LLM input + deterministic analyst note
SYSTEM_PROMPT = (
    "You are an assistant to market surveillance analysts at a stock exchange (demonstration system, "
    "synthetic data). You draft case notes for human analysts. You cannot take actions or make decisions; "
    "humans decide.\n"
    "Rules:\n"
    "- Use ONLY facts and numbers present in the EVIDENCE JSON. Do not invent, estimate or round to new "
    "numbers; do not introduce names, events or dates that are not in the evidence.\n"
    "- Refer to investors only by investor id.\n"
    "- Linkage between accounts is not by itself evidence of misconduct; say what the data shows.\n"
    "- Write in a concise, professional analyst tone.\n"
    "Return JSON with keys: headline (string), narrative (string, 2-4 short paragraphs), "
    "timeline (list of {date, event}), red_flags (list of strings), recommended_action (one of "
    "'surveillance.refer_to_enforcement', 'surveillance.request_kyc_rereview', 'surveillance.dismiss_alert'), "
    "confidence (number 0-1), open_questions (list of strings)."
)


def llm_input(case_id: str, case_core: dict, alerts: list[dict], evidence: dict, cfg_used: dict) -> dict:
    slim_alerts = []
    for a in alerts:
        m = {k: v for k, v in a["metrics"].items() if k != "trades"}
        slim_alerts.append({"alert_id": a["alert_id"], "detector": a["detector"], "procedure": a.get("procedure"),
                            "symbol": a["symbol"], "dates": a["dates"], "explanation": a["explanation"],
                            "metrics": m, "thresholds": a["threshold_refs"]})
    return {
        "case_id": case_id,
        "subject": {"unit_id": case_core["unit_id"], "unit_type": case_core["unit_type"],
                    "members": case_core["members"], "link_reasons": case_core["cluster_reasons"]},
        "facts": evidence["facts"],
        "alerts": slim_alerts,
        "thresholds_in_force": cfg_used,
        "daily_shares": evidence["daily_shares"],
        "price_path": evidence["price_path"],
        "announcements": [{k: x[k] for k in ("announcement_id", "date", "symbol", "category",
                                             "price_sensitive")} for x in evidence["announcements"]],
        "trades_sample": evidence["trades"][:MAX_LLM_TRADES],
        "trades_total": evidence["trades_total"],
        "allowed_actions": list(ACTIONS),
    }


def _n(x: Any) -> str:
    return det.fmt_num(x)


def mock_draft(case_core: dict, alerts: list[dict], evidence: dict, action_type: str) -> dict:
    """Deterministic analyst note. Uses only numbers present in evidence['facts']."""
    f = evidence["facts"]
    members = case_core["members"]
    is_cluster = case_core["unit_type"] == "cluster"
    rs = det.reasons_text(case_core["cluster_reasons"]).split(", ")
    reasons = rs[0] if len(rs) == 1 else ", ".join(rs[:-1]) + " and " + rs[-1]
    who = (f"linked cluster {case_core['unit_id']}" if is_cluster else f"account {case_core['unit_id']}")
    paras: list[str] = []
    timeline: list[dict] = []
    flags: list[str] = []
    questions: list[str] = []
    headline_bits: list[str] = []

    for w in f.get("wash", []):
        ids = ", ".join(w["trade_ids"])
        p = (f"On {w['date']}, investor {case_core['unit_id']} appeared as both buyer and seller in "
             f"{w['n_trades']} {w['symbol']} trades ({ids}), {w['total_qty']:,} shares in total, routed through "
             f"{w['n_brokers']} brokers ({', '.join(w['brokers'])}).")
        if w["min_gap_seconds"] is not None:
            p += (f" The offsetting executions were {w['min_gap_seconds']} seconds apart, inside the "
                  f"{_n(w['window_minutes'])}-minute wash-trade window applied under SP-02.")
        p += (" With the same beneficial owner on both sides there was no change in beneficial ownership: the "
              "trades added apparent volume without transferring any economic risk.")
        paras.append(p)
        for t in w["trades"]:
            timeline.append({"date": w["date"], "event": f"{t['trade_id']} at {t['ts'][11:19]}: {t['qty']:,} "
                             f"{w['symbol']} at {t['price']:.2f} with {case_core['unit_id']} as both buyer and seller"})
        flags += ["Same investor on both sides of the trades (no change in beneficial ownership)",
                  f"Opposite orders routed through {w['n_brokers']} different brokers",
                  f"Position reversed within {w['min_gap_seconds']} seconds"]
        headline_bits.append(f"wash trades in {w['symbol']} on {w['date']}")
        questions += ["Why were the opposite orders routed through different brokers?",
                      "Were both orders entered by the account holder, or by a broker or algorithm on their behalf?"]

    for c in f.get("concentration", []):
        span = _span(c["dates"])
        rng = (f"{c['min_share_pct']:.2f}%" if c["min_share_pct"] == c["max_share_pct"]
               else f"{c['min_share_pct']:.2f}% to {c['max_share_pct']:.2f}%")
        subject = (f"{who}, {f['n_members']} accounts ({', '.join(members)}) linked by {reasons},"
                   if is_cluster else who)
        p = (f"On {c['n_days']} trading days ({span}), {subject} accounted for {rng} of daily {c['symbol']} "
             f"volume, at or above the {_n(c['threshold_pct'])}% concentration threshold for stocks with free "
             f"float below {_n(c['low_free_float_pct'])}% ({c['symbol']} free float: {_n(c['free_float_pct'])}%).")
        if is_cluster:
            if c["internal_trades"] == c["n_trades"]:
                p += f" All {c['n_trades']} of the cluster's trades on those days were between cluster members"
            else:
                p += (f" {c['internal_trades']} of the cluster's {c['n_trades']} trades on those days were between "
                      f"cluster members")
            p += (f", routed through {c['n_brokers']} different brokers. No single member exceeded "
                  f"{c['max_single_member_share_pct']:.2f}% of daily volume, so the concentration is visible only "
                  f"when the linked accounts are viewed together.")
            flags += [f"Linked accounts ({det.reasons_text(case_core['cluster_reasons'])}) trading the same thinly traded stock",
                      f"Activity spread across {c['n_brokers']} brokers",
                      "Concentration visible only at cluster level (each member individually below threshold)"]
            if c["internal_trades"]:
                flags.append("Trades with cluster members on both sides")
        paras.append(p)
        for r in evidence["daily_shares"]:
            if r["symbol"] == c["symbol"] and r["date"] in c["dates"]:
                timeline.append({"date": r["date"], "event": f"{who[0].upper() + who[1:]} {r['share_pct']:.2f}% of {c['symbol']} volume "
                                 f"({r['unit_qty']:,} of {r['total_qty']:,} shares); close {r['close']:.2f}"})
        headline_bits.append(f"{c['max_share_pct']:.2f}% peak share of {c['symbol']} volume on {c['n_days']} days")

    for pa in f.get("pre_announcement", []):
        direction = "up" if pa["price_move_pct"] >= 0 else "down"
        start = (f"from {pa['close_before']:.2f} on {pa['pre_window_date']}" if pa["pre_window_date"]
                 else f"from the reference price of {pa['close_before']:.2f}")
        p = (f"In the {pa['window_days']} trading days before the price-sensitive announcement {pa['announcement_id']} "
             f"of {pa['announcement_date']}, {pa['symbol']} closed {direction} {abs(pa['price_move_pct']):.2f}% "
             f"({start} to {pa['close_end']:.2f} on {pa['window_end']}), against a "
             f"{_n(pa['min_price_move_pct'])}% review threshold. Over the same window {who} accounted for "
             f"{pa['share_pct']:.2f}% of {pa['symbol']} volume ({pa['unit_qty']:,} of {pa['window_qty']:,} shares).")
        paras.append(p)
        if pa["pre_window_date"]:
            timeline.append({"date": pa["pre_window_date"],
                             "event": f"Reference close {pa['close_before']:.2f} (day before the monitoring window)"})
        timeline.append({"date": pa["announcement_date"],
                         "event": f"Price-sensitive announcement {pa['announcement_id']} published"})
        flags += [f"{abs(pa['price_move_pct']):.2f}% price move in the {pa['window_days']} trading days before a "
                  f"price-sensitive announcement",
                  f"{pa['share_pct']:.2f}% participation in window volume by the same {case_core['unit_type']}"]
        headline_bits.append(f"{abs(pa['price_move_pct']):.2f}% move before announcement {pa['announcement_id']}")
        questions += [f"Did any member have access to the information in {pa['announcement_id']} before it was "
                      f"published (insider list, employment, family ties)?"]

    if action_type == A_KYC:
        paras.append(f"Linkage between accounts is not in itself evidence of misconduct. The rule-based findings "
                     f"above justify asking NCCPL to re-review the KYC of the {f['n_members']} linked accounts "
                     f"(source of funds, relationship between the account holders, beneficial ownership) before any "
                     f"enforcement decision. The disposition rests with the reviewing analysts.")
        questions += ["Do the account holders share a beneficial owner or a common source of funds?",
                      "Is the trading activity consistent with each holder's declared income and occupation?",
                      "Were the orders placed from the same device, location or by the same person?"]
    elif action_type == A_REFER:
        paras.append("The pattern meets the procedure's alert criteria. Recommended next step, subject to human "
                     "approval: refer to enforcement for formal inquiry and request order-entry records from the "
                     "brokers involved.")
        questions.append("Has this account generated similar alerts previously?")

    head_who = (f"Linked cluster {case_core['unit_id']}" if is_cluster
                else f"{'Investor' if case_core['group'] == 'WASH' else 'Account'} {case_core['unit_id']}")
    headline = f"{head_who}: " + "; ".join(headline_bits)
    timeline.sort(key=lambda e: e["date"])
    ds = detectors_of(alerts)
    confidence = 0.9 if det.WASH_TRADE in ds else (0.8 if len(ds) >= 2 else 0.65)
    return {"headline": headline, "narrative": "\n\n".join(paras), "timeline": timeline,
            "red_flags": list(dict.fromkeys(flags)), "recommended_action": action_type,
            "confidence": confidence, "open_questions": list(dict.fromkeys(questions))}


# ---------------------------------------------------------------- draft normalisation + grounding
_ACTION_HINTS = ((A_KYC, ("kyc", "rereview", "re-review")),
                 (A_REFER, ("refer", "enforcement", "investigat")),
                 (A_DISMISS, ("dismiss", "no further", "close")))


def map_action(raw: Any) -> str | None:
    s = str(raw or "").strip().lower()
    if not s:
        return None
    for a in ACTIONS:
        if s == a or s == a.split(".", 1)[1]:
            return a
    for a, hints in _ACTION_HINTS:
        if any(h in s for h in hints):
            return a
    return None


def normalise_draft(raw: Any, fallback: dict, action_type: str) -> tuple[dict, str | None]:
    """Coerce LLM output to the draft schema; the recommended action is ALWAYS the rule-based one.
    Returns (draft, disagreement_note_or_None)."""
    d = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    out["headline"] = str(d.get("headline") or fallback["headline"])
    out["narrative"] = str(d.get("narrative") or fallback["narrative"])
    tl = d.get("timeline")
    if isinstance(tl, list):
        out["timeline"] = [{"date": str(e.get("date", "")), "event": str(e.get("event", ""))}
                           for e in tl if isinstance(e, dict)]
    else:
        out["timeline"] = fallback["timeline"]
    for k in ("red_flags", "open_questions"):
        v = d.get(k)
        out[k] = [str(x) for x in v] if isinstance(v, list) else fallback[k]
    try:
        out["confidence"] = max(0.0, min(1.0, float(d.get("confidence", fallback["confidence"]))))
    except (TypeError, ValueError):
        out["confidence"] = fallback["confidence"]
    suggested = d.get("recommended_action", fallback["recommended_action"])
    out["llm_suggested_action"] = suggested
    out["recommended_action"] = action_type
    note = None
    mapped = map_action(suggested)
    if mapped != action_type:
        note = (f"The AI draft suggested '{suggested}', but the deterministic rule requires '{action_type}'. "
                f"The rule-based action was filed; the disagreement is shown to reviewers.")
    return out, note


_ID_RE = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*-[0-9A-Z]+\b|\b[A-Z]{2,}\d+[A-Z0-9]*\b")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?\b")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_NUM_RE = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])\d+(?:\.\d+)?(?![\w])")


def _numbers_in_text(s: str) -> tuple[list[str], list[str]]:
    s = _ID_RE.sub(" ", s)
    dates = [m.group(0)[:10] for m in _DATE_RE.finditer(s)]
    s = _DATE_RE.sub(" ", s)
    s = _TIME_RE.sub(" ", s)
    return dates, [m.group(0) for m in _NUM_RE.finditer(s)]


def _collect(obj: Any, nums: set[float], dates: set[str]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        nums.add(abs(float(obj)))
    elif isinstance(obj, str):
        ds, ns = _numbers_in_text(obj)
        dates.update(ds)
        for n in ns:
            nums.add(float(n.replace(",", "")))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _collect(k, nums, dates)
            _collect(v, nums, dates)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect(v, nums, dates)


def grounding_check(draft: dict, evidence_input: dict) -> dict:
    """Every number/date the draft states must appear in the evidence it was given."""
    nums: set[float] = set()
    dates: set[str] = set()
    _collect(evidence_input, nums, dates)
    texts = [draft.get("headline", ""), draft.get("narrative", "")]
    texts += [e.get("event", "") for e in draft.get("timeline", [])]
    texts += list(draft.get("red_flags", []))
    bad: list[str] = []
    for t in texts:
        ds, ns = _numbers_in_text(str(t))
        bad += [d for d in ds if d not in dates]
        for n in ns:
            v = float(n.replace(",", ""))
            places = len(n.split(".")[1]) if "." in n else 0
            if not any(round(e, places) == round(v, places) for e in nums):
                bad.append(n)
    for e in draft.get("timeline", []):
        if e.get("date") and str(e["date"])[:10] not in dates:
            bad.append(str(e["date"]))
    bad = list(dict.fromkeys(bad))
    return {"ok": not bad, "ungrounded": bad}
