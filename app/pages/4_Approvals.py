"""Approval queue: tiers, maker-checker, mandatory reasons. AI files; only humans decide."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402
from ctower.core import approvals, policy, users  # noqa: E402

user = C.page_setup("Nothing consequential happens until people sign.",
                    "AI agents can file here; they can never decide. The requester can't approve their own request, "
                    "Tier 2 needs two different people, and every decision carries a written reason.",
                    eyebrow="Controls · Approval queue", tab_title="Approvals")
uid = user["id"]
MIN_REASON = policy.min_reason_length()

AI_ORDER = ["headline", "summary", "narrative", "recommended_action", "recommendation", "action_type", "score",
            "rationale", "reasons", "key_risks", "red_flags", "changes", "open_questions", "reviewer_checklist",
            "confidence"]
AI_SKIP = {"timeline", "llm_call_id", "advisory_only", "grounding", "mode", "rationale_mode",
           "llm_suggested_action"}


def render_request(req: dict, key_prefix: str) -> None:
    req = C.mask_request(req, uid)
    got, required = C.signoffs(req)
    tier = req.get("tier")
    C.badges(C.tier_badge(tier), C.status_badge(req["status"], uid),
             C.badge(f"sign-offs: {got} of {required if required is not None else '—'} received",
                     "green" if required and got >= required else "grey"),
             *C.entity_badges(req), C.badge(req["module"], "grey"), C.badge(req["action_type"], "grey"))
    st.caption(f"Tier {tier}: {C.tier_meaning(tier)}"
               + (f" Cross-entity rule: approvals must include {' and '.join(req['required_entities'])} staff."
                  if req.get("required_entities") else ""))

    agent = users.is_agent(req["requested_by"])
    C.badges(C.prov("ai", "AI agent", "filed this · may never decide") if agent
             else C.human_tag("filed this · counts as the maker"))
    st.markdown(f"**Requested by** {C.md_escape(C.who(req['requested_by']))} · "
                f"{C.md_escape(C.fmt_ts(req['created_ts']))}")
    if req.get("summary"):
        C.plain(req["summary"])

    if req.get("is_canary") and req.get("canary_note"):  # only present for auditor / sys_admin
        st.warning(f"CANARY: planted control test, hidden from reviewers. {req['canary_note']}")

    c1, c2 = st.columns(2)
    with c1:
        with C.panel("ai", f"{key_prefix}-rec-{req['id']}"):
            C.badges(C.ai_tag("advisory"))
            rec = req.get("ai_recommendation")
            if rec:
                C.render_dict(rec, order=AI_ORDER, skip=AI_SKIP)
            else:
                st.caption("No AI recommendation (human-filed or AI disabled).")
    with c2:
        with C.panel("plain", f"{key_prefix}-ev-{req['id']}"):
            C.badges(C.evidence_tag("what the rules found"))
            evd = req.get("evidence")
            if evd:
                C.render_dict(evd, order=["case_title", "case_id", "alerts", "factors", "quotes", "screening_hits"])
            else:
                st.caption("No evidence attached.")
            st.caption("Payload: exactly what executes if approved")
            st.json(req.get("payload") or {}, expanded=False)

    st.markdown("**Decisions so far**")
    C.decisions_table(req.get("decisions"), uid)
    if req.get("result") is not None and req["status"] not in approvals.OPEN_STATUSES:
        st.caption("Execution result (click to expand):")
        st.json(req["result"], expanded=False)

    if req["status"] in approvals.OPEN_STATUSES:
        why = C.why_cannot_decide(req, uid)
        if why:
            st.warning(f"Policy check for you: {why}  \nYou may still try — the governance core will refuse it.")
        else:
            missing = req.get("missing_entities") or []
            if missing and user["entity"] not in missing and user["entity"] != "Both":
                st.info(f"You may sign, but your signature cannot complete this request: "
                        f"a sign-off from {' and '.join(missing)} is still required.")
            else:
                st.success("You are eligible to decide this request.")
        clicked, reason, _ = C.reason_form(
            f"{key_prefix}_{req['id']}", [("approve", "Approve"), ("reject", "Reject")],
            label=f"Reason for your decision (mandatory, ≥ {MIN_REASON} characters)")
        if clicked:
            C.run_action(approvals.decide, req["id"], uid, clicked, reason,
                         success=lambda r: f"Recorded your {clicked} on {r['id']} — status now: "
                                           f"{C.status_label(r['status'], uid)[0]}.")
        if hasattr(approvals, "withdraw") and (req["requested_by"] == uid or user["role"] == "sys_admin"):
            if st.toggle("Withdraw this request…", key=f"wdt_{key_prefix}_{req['id']}"):
                w_clicked, w_reason, _ = C.reason_form(f"wd_{key_prefix}_{req['id']}", [("withdraw", "Withdraw")])
                if w_clicked:
                    C.run_action(approvals.withdraw, req["id"], uid, w_reason, success="Request withdrawn.")


def title_line(req: dict) -> str:
    label, _ = C.status_label(req["status"], uid)
    who_ = "filed by AI" if users.is_agent(req["requested_by"]) else "filed by " + users.display_name(req["requested_by"])
    return f"Tier {req['tier']}  ·  {req['title']}  ·  {label}  ·  {who_}"


mine = approvals.list_requests(eligible_for=uid)
tab_q, tab_all = C.tabs([f"My queue ({len(mine)})", "All requests"], "apr_tabs")

with tab_q:
    if not mine:
        st.info(f"Nothing is waiting for {user['name']} ({C.role_label(user['role'])}). "
                "Switch role in the sidebar to see other queues.")
    for i, r in enumerate(mine):
        with st.expander(C.md_escape(title_line(r)), expanded=(i == 0)):
            render_request(r, "q")

with tab_all:
    all_reqs = approvals.list_requests()
    f1, f2, f3, f4 = st.columns(4)
    statuses = sorted({C.status_label(r["status"], uid)[0] for r in all_reqs})
    s_sel = f1.multiselect("Status", statuses)
    modules = sorted({r["module"] for r in all_reqs})
    m_sel = f2.multiselect("Module", modules)
    t_sel = f3.multiselect("Tier", sorted({r["tier"] for r in all_reqs}))
    by = f4.selectbox("Requested by", ["anyone", "AI agents", "humans"])
    rows = [r for r in all_reqs
            if (not s_sel or C.status_label(r["status"], uid)[0] in s_sel)
            and (not m_sel or r["module"] in m_sel)
            and (not t_sel or r["tier"] in t_sel)
            and (by == "anyone" or (by == "AI agents") == users.is_agent(r["requested_by"]))]
    C.table([{"id": r["id"], "tier": r["tier"], "title": r["title"], "status": C.status_chip(r["status"], uid),
              "sign-offs": "{}/{}".format(*C.signoffs(r)), "requested by": C.who(r["requested_by"]),
              "created": C.fmt_ts(r["created_ts"])} for r in rows], empty="No requests match.")
    st.caption(f"{len(rows)} request(s). Open one below for detail and decisions.")
    for r in rows[:40]:
        with st.expander(C.md_escape(title_line(r))):
            render_request(r, "all")
    if len(rows) > 40:
        st.caption("Showing the 40 most recent; narrow the filters to see others.")
