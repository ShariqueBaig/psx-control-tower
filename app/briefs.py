"""Plain-language case briefs, built only from rule results (no AI).

A presenter can read a brief aloud: who is involved, what the rules found, why it matters and what happens next.
Every value comes from the case record; untrusted text is escaped before rendering.
"""
from __future__ import annotations

from typing import Any

import common as C
from ctower.core import policy

_REASONS = {"shared_phone": "a shared phone number", "shared_address": "a shared address",
            "shared_email": "a shared email address", "shared_bank_account": "a shared bank account"}

_FACTORS = {
    "linked_to_alert_cluster": "linked to the accounts under surveillance",
    "income_turnover_mismatch": "turnover far above declared income",
    "document_integrity_alert": "a document tried to instruct the AI reviewer",
    "sanctions_hit": "a match on the sanctions list",
    "pep_match": "a politically exposed person",
    "pep_hit": "a politically exposed person",
    "inconsistency": "details that don't match across documents",
    "missing_document": "a missing document",
}


def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _next_step(action_type: str | None) -> str:
    if not action_type:
        return "No action recommended yet."
    try:
        spec = policy.get_action(action_type)
        labels = [C.role_label(r) for r in spec.get("approver_roles") or []]
        roles = ", ".join(labels[:-1]) + (" or " if len(labels) > 1 else "") + labels[-1] if labels else ""
        ents = spec.get("required_entities") or []
        who = (f"two different people, each a {roles}" if spec["tier"] == 2 else f"one {roles}")
        if ents:
            who += f", including someone from each of {' and '.join(ents)}"
        return f"{spec['description'].rstrip('.')}. Tier {spec['tier']}: needs {who}."
    except Exception:  # noqa: BLE001
        return action_type


def _render(lines: list[tuple[str, str]], key: str) -> None:
    rows = "".join(f"<dt>{C.esc(k)}</dt><dd>{C.esc(v)}</dd>" for k, v in lines if v)
    with C.panel("rules", key):
        C.badges(C.rules_tag("case in plain words, from the rule results"))
        C.html_block(f"<dl class='ct-kv ct-brief'>{rows}</dl>")


def surveillance_brief(case: dict) -> None:
    d: dict[str, Any] = case.get("data") or {}
    facts = (d.get("evidence") or {}).get("facts") or {}
    alerts = d.get("alerts") or []
    members = d.get("members") or []
    brokers = sorted({b for a in alerts for b in (a.get("metrics") or {}).get("brokers") or []})

    if d.get("unit_type") == "cluster":
        reasons = _join([_REASONS.get(r, r.replace("_", " ")) for r in d.get("cluster_reasons") or []])
        who = (f"{len(members)} accounts ({', '.join(members)}) at {len(brokers) or 'several'} different brokers, "
               f"linked by {reasons}. Linkage alone isn't misconduct; it's why they're looked at together.")
    else:
        who = f"One account, {d.get('unit_id')}" + (f", trading through {len(brokers)} brokers." if brokers else ".")

    found: list[str] = []
    for c in facts.get("concentration") or []:
        dates = c.get("dates") or []
        found.append(f"Traded {c.get('min_share_pct')}–{c.get('max_share_pct')}% of {c.get('symbol')}'s daily volume "
                     f"on {c.get('n_days')} days ({dates[0] if dates else ''} to {dates[-1] if dates else ''}). "
                     f"The alert line is {c.get('threshold_pct')}% for stocks with free float under "
                     f"{c.get('low_free_float_pct')}%; {c.get('symbol')}'s free float is {c.get('free_float_pct')}%.")
    for p in facts.get("pre_announcement") or []:
        found.append(f"In the {p.get('window_days')} trading days before the {p.get('announcement_date')} announcement "
                     f"(\"{p.get('announcement_title')}\"), the price rose {p.get('price_move_pct')}% "
                     f"({p.get('close_before')} → {p.get('close_end')}) while they held {p.get('share_pct')}% of volume.")
    if not found:
        found = [a.get("explanation", "") for a in alerts[:2]]

    why = {"WASH_TRADE": "Trading with yourself creates fake volume and a misleading price.",
           "CONCENTRATION": "A few linked hands controlling a thin stock can move its price.",
           "PRE_ANNOUNCEMENT": "Heavy buying just before good news can point to inside information."}
    lines = [("Who", who)] + [("What the rules found", f) for f in found]
    lines.append(("Why it matters", " ".join(why[x] for x in d.get("detectors") or [] if x in why)))
    status = case.get("status")
    if status in ("kyc_rereview_requested", "referred", "dismissed"):
        lines.append(("What happened", f"Done: {C.status_label(status)[0]}, after the required human sign-offs."))
    else:
        lines.append(("What happens next", _next_step((d.get("recommended_action") or {}).get("action_type"))))
    lines.append(("Thresholds used", ", ".join(f"{k.split('.', 1)[-1]} {v.get('value')} (v{v.get('version')})"
                                                for k, v in (d.get("config_used") or {}).items()
                                                if "concentration" in k or "window" in k)))
    _render(lines, f"brief-{case.get('id')}")


def kyc_brief(case: dict, *, mask_pii: bool, action_labels: dict[str, str]) -> None:
    d: dict[str, Any] = case.get("data") or {}
    declared = d.get("declared") or {}
    sc = d.get("scoring") or {}
    thr = (d.get("config_values") or {}).get("kyc.high_risk_score_threshold")
    docs = d.get("documents") or []
    hits = (d.get("screening") or {}).get("hits") or []
    rec = d.get("recommendation") or {}

    name = declared.get("full_name") or d.get("subject_id")
    who = f"{name} ({d.get('subject_id')})" + (f", {declared.get('occupation')}" if declared.get("occupation") else "")
    if case.get("case_type") == "rereview":
        cl = (d.get("link_info") or {}).get("cluster_id")
        why_here = "Re-review asked for by PSX surveillance" + (f" (cluster {cl})" if cl else "") + \
                   ", approved by PSX and NCCPL."
    else:
        why_here = f"New account application {d.get('application_id') or ''}".strip() + "."

    factors = [f"{_FACTORS.get(f['factor'], f['factor'].replace('_', ' '))} (+{f['points']})"
               for f in sc.get("factors") or []]
    score = (f"{sc.get('score')} against a high-risk line of {thr}"
             + (f": {_join(factors)}." if factors else ". No risk factors fired."))
    q = sum(1 for x in docs if x.get("status") == "quarantined")
    doc_line = f"{len(docs)} scanned before any model saw them" + (
        f"; {q} quarantined for hidden instructions." if q else "; all clean.")
    if hits:
        h = hits[0]
        screen = f"Match on the {h.get('list_type')} list: {h.get('list_entry_name')} ({h.get('entry_id')}), " \
                 f"similarity {h.get('score')}."
    else:
        screen = "No sanctions or PEP match above the threshold."
    nxt = action_labels.get(rec.get("action_type"), rec.get("action_type") or "")
    lines = [("Who", who if not mask_pii else f"{d.get('subject_id')} (name shown to NCCPL staff only)"),
             ("Why this file is open", why_here), ("Risk score", score), ("Documents", doc_line),
             ("Screening", screen),
             (("What happened", f"Done: {C.status_label(case.get('status'))[0]}, after the required sign-offs.")
              if case.get("status") in ("approved", "returned_for_correction", "edd_open") else
              ("What happens next", f"Rules recommend: {nxt}. " + _next_step(rec.get("action_type")).split(". ", 1)[-1]))]
    _render(lines, f"brief-{case.get('id')}")
