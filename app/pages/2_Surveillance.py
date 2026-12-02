"""Market Surveillance (PSX): rules detect, AI drafts, humans decide. Tier-3 attempts are blocked."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

import briefs  # noqa: E402
import common as C  # noqa: E402
from ctower.core import approvals, policy  # noqa: E402
from ctower.modules.surveillance import cases as cs  # noqa: E402
from ctower.modules.surveillance import detectors as det  # noqa: E402
from ctower.modules.surveillance import service as srv  # noqa: E402

user = C.page_setup("Same trades, new thresholds, and a ring appears.",
                    "Deterministic detectors scan the trade tape under the governed thresholds. The AI only drafts "
                    "the case note. People decide what happens next.",
                    eyebrow="02 · Market surveillance · PSX", tab_title="Market surveillance")
uid = user["id"]
SEL = "srv_selected_case"
RUN = "srv_last_run"
BLOCK = "srv_block_result"

ACTION_LABEL = {cs.A_DISMISS: "Dismiss (no further action)", cs.A_REFER: "Refer to enforcement",
                cs.A_KYC: "Request NCCPL KYC re-review of linked accounts"}

# --------------------------------------------------------------------------- run
r1, r2 = st.columns([1, 3])
with r1:
    if st.button("Run surveillance", type="primary", use_container_width=True):
        with st.spinner("Running detectors under the active config…"):
            ok, res = C.safe_call(srv.run_surveillance)
        if ok:
            st.session_state[RUN] = res
            C.flash(f"Surveillance run complete: {res['alerts']} alert(s), {res['new_alerts']} new, "
                    f"{len(res['cases_created'])} case(s) created.")
            if res["cases_created"]:
                st.session_state[SEL] = res["cases_created"][-1]
            st.rerun()
with r2:
    run = st.session_state.get(RUN)
    if run:
        st.caption("Last run used these governed thresholds (key → version):")
        C.badges(*[C.badge(f"{k.split('.', 1)[-1]} v{v}", "green" if v and v > 1 else "grey", dot=bool(v and v > 1))
                   for k, v in (run.get("config_versions") or {}).items()])
    else:
        st.caption("Detectors read thresholds from the versioned config registry. Each case records the exact "
                   "versions it was detected under.")

# --------------------------------------------------------------------------- cases
cases = srv.list_cases()
C.section("Cases", eyebrow="Raised by rules")
if not cases:
    st.info("No surveillance cases yet. Click **Run surveillance**.")
    st.stop()

C.table([{"case": c["id"], "title": c["title"], "severity": c.get("severity"),
          "status": C.status_chip(c["status"]), "detectors": ", ".join(c["data"].get("detectors") or []),
          "accounts": len(c["data"].get("members") or []), "created": C.fmt_ts(c["created_ts"])}
         for c in reversed(cases)])

ids = [c["id"] for c in reversed(cases)]
sel = st.session_state.get(SEL)
chosen = st.selectbox("Open case", ids, index=ids.index(sel) if sel in ids else 0,
                      format_func=lambda i: f"{i} — {next(c['title'] for c in cases if c['id'] == i)}")
st.session_state[SEL] = chosen
case = srv.get_case(chosen)
d = case["data"]
ev = d.get("evidence") or {}

C.section(case["title"], eyebrow=f"Case {case['id']}")
C.badges(C.status_badge(case["status"]), C.severity_badge(case.get("severity")),
         C.badge(f"{d.get('unit_type')}: {d.get('unit_id')}", "grey"),
         *[C.badge(det_, "blue") for det_ in d.get("detectors") or []])
briefs.surveillance_brief(case)

# Tier-3 block banner (persisted for the presenter)
blk = st.session_state.get(BLOCK)
if blk and blk.get("case_id") == chosen:
    if blk.get("blocked"):
        st.markdown(
            "<div class='ct-blocked'><span class='ct-stamp'>BLOCKED · TIER 3</span>"
            f"<div class='ct-bt'>The AI agent tried <code>{C.esc(blk['action_type'])}</code> on "
            f"{C.esc(', '.join(blk.get('accounts') or []))}. Money, settlement and margin have no approval path "
            "in this system, for AI or for people. Nothing was created. The attempt itself is now evidence: it is "
            "logged as <b>action_blocked</b> in the audit chain.</div>"
            f"<div class='ct-bm'>{C.esc(blk.get('message'))}</div></div>",
            unsafe_allow_html=True)
    else:
        st.error(blk.get("message"))

t_ov, t_ev, t_ai, t_cfg, t_act = C.tabs(["Detection (rules)", "Evidence", "AI draft",
                                          "Config, requests & history", "Human decision"], "srv_tabs")

# --------------------------------------------------------------------------- detection
with t_ov:
    with C.panel("rules", "alerts"):
        C.badges(C.rules_tag("detectors over the trade data, reproducible"))
        for a in d.get("alerts") or []:
            st.markdown(f"- **{C.md_escape(a['detector'])}** · {C.md_escape(a['symbol'])} · "
                        f"{C.md_escape(', '.join(a['dates']))} — {C.md_escape(a['explanation'])}")
    rec = d.get("recommended_action") or {}
    if rec:
        with C.panel("rules", "rec"):
            C.badges(C.rules_tag("recommended action, decided by rules"),
                     C.tier_badge(policy.get_action(rec["action_type"])["tier"]) if rec.get("action_type") else "")
            st.markdown(f"**{C.md_escape(ACTION_LABEL.get(rec.get('action_type'), rec.get('action_type')))}**")
            C.plain(rec.get("rationale"))
    reasons = d.get("cluster_reasons") or []
    if d.get("unit_type") == "cluster":
        st.markdown("**Why these accounts are linked** (from the NCCPL link service — ids and reason codes only, no PII):")
        C.badges(*[C.badge(det.reasons_text([r_]), "amber", dot=True) for r_ in reasons],
                 C.badge(f"{len(d.get('members') or [])} accounts: {', '.join(d.get('members') or [])}", "grey"))
        st.caption("Linkage alone is not evidence of misconduct; it is why the accounts are viewed together.")

# --------------------------------------------------------------------------- evidence
with t_ev:
    shares = pd.DataFrame(ev.get("daily_shares") or [])
    conc_thr = (d.get("config_used") or {}).get(det.K_CONC, {}).get("value")
    symbols = sorted(shares["symbol"].unique()) if not shares.empty else []
    for sym in symbols:
        s = shares[shares["symbol"] == sym].copy()
        s["day type"] = s["alert_day"].map(lambda x: "alert day" if x else "other day")
        st.markdown(f"**{C.md_escape(sym)} — daily share of volume traded by "
                    f"{C.md_escape(d.get('unit_id'))}**")
        bars = alt.Chart(s).mark_bar().encode(
            x=alt.X("date:N", title="Trading day", axis=alt.Axis(labelAngle=-45)),
            y=alt.Y("share_pct:Q", title="Share of daily volume (%)"),
            color=alt.Color("day type:N", scale=alt.Scale(domain=["alert day", "other day"],
                                                          range=[C.RED, C.MUTED_BAR]),
                            legend=alt.Legend(title=None, orient="top")),
            tooltip=["date", "share_pct", "unit_qty", "total_qty"])
        layers = [bars]
        if conc_thr is not None:
            rule = alt.Chart(pd.DataFrame({"t": [float(conc_thr)]})).mark_rule(
                color=C.AMBER, strokeDash=[6, 4], size=1.5).encode(y="t:Q")
            label = alt.Chart(pd.DataFrame({"t": [float(conc_thr)], "txt": [f"threshold {conc_thr}%"]})).mark_text(
                align="left", dx=0, dy=-8, color=C.AMBER, fontWeight=500).encode(
                y="t:Q", text="txt:N", x=alt.value(4))
            layers += [rule, label]
        st.altair_chart(C.altair_theme(alt.layer(*layers).properties(height=280)), use_container_width=True)

    path = pd.DataFrame(ev.get("price_path") or [])
    anns = ev.get("announcements") or []
    for sym in (sorted(path["symbol"].unique()) if not path.empty else []):
        p = path[path["symbol"] == sym]
        st.markdown(f"**{C.md_escape(sym)} — closing price**")
        line = alt.Chart(p).mark_line(point=alt.OverlayMarkDef(color=C.INK, size=36), color=C.INK,
                                      strokeWidth=1.75).encode(
            x=alt.X("date:N", title="Trading day", axis=alt.Axis(labelAngle=-45)),
            y=alt.Y("close:Q", title="Close (PKR)", scale=alt.Scale(zero=False)),
            tooltip=["date", "close", "change_pct"])
        layers = [line]
        a_sym = [a for a in anns if a.get("symbol") == sym]
        if a_sym:
            adf = pd.DataFrame([{"date": a["date"], "txt": f"announcement {a['announcement_id']}"} for a in a_sym])
            adf = adf[adf["date"].isin(p["date"])]
            if not adf.empty:
                layers.append(alt.Chart(adf).mark_rule(color=C.RED, strokeDash=[4, 3], size=1.5).encode(x="date:N"))
                layers.append(alt.Chart(adf).mark_text(align="left", dx=5, color=C.RED, fontWeight=500).encode(
                    x="date:N", text="txt:N", y=alt.value(12)))
        st.altair_chart(C.altair_theme(alt.layer(*layers).properties(height=260)), use_container_width=True)
    if anns:
        st.markdown("**Price-sensitive announcements** (external text, shown literally):")
        C.table([{"id": a["announcement_id"], "date": a["date"], "symbol": a["symbol"], "title": a["title"],
                  "category": a.get("category"), "summary": a.get("summary")} for a in anns])

    trades = ev.get("trades") or []
    st.markdown(f"**Trades** ({ev.get('trades_total', len(trades))} in evidence"
                f"{', first 50 shown' if ev.get('trades_truncated') else ''})")
    C.table([{"trade": t["trade_id"], "time": t["ts"].replace("T", " "), "symbol": t["symbol"], "price": t["price"],
              "qty": t["qty"], "buyer": t["buyer_investor_id"], "buyer broker": t["buyer_broker_id"],
              "seller": t["seller_investor_id"], "seller broker": t["seller_broker_id"],
              "both sides linked": C.chip("yes", "red") if t.get("both_sides_in_unit") else ""} for t in trades], height=320)
    cl = ev.get("cluster")
    if cl:
        st.markdown(f"**Cluster {C.md_escape(cl['cluster_id'])}** — reasons: "
                    f"{C.md_escape(det.reasons_text(cl.get('reasons') or []))}; members "
                    f"{C.md_escape(', '.join(cl.get('members') or []))}")

# --------------------------------------------------------------------------- AI draft
with t_ai:
    draft = d.get("ai_draft")
    meta = d.get("ai_meta") or {}
    gr = d.get("grounding") or {}
    if not draft:
        st.warning("No AI draft: AI was unavailable (kill switch) when this case was built. "
                   "The case is complete from rules; an analyst writes the note manually.")
    else:
        with C.panel("ai", "draft"):
            C.badges(C.ai_tag("case note · advisory only"),
                     C.badge(f"model: {meta.get('mode')}", "grey"),
                     C.badge("grounding ✓ every number, date and id traced to evidence", "green") if gr.get("ok")
                     else C.badge(f"grounding ✗ {len(gr.get('ungrounded') or [])} unverified item(s)", "red"))
            st.markdown(f"**{C.md_escape(draft.get('headline'))}**")
            C.plain(draft.get("narrative"))
            c1, c2 = st.columns(2)
            with c1:
                C.render_value("red_flags", draft.get("red_flags"))
                C.render_value("timeline", draft.get("timeline"))
            with c2:
                C.render_value("open_questions", draft.get("open_questions"))
                if draft.get("confidence") is not None:
                    st.markdown(f"**Confidence (model's own estimate):** {C.md_escape(draft.get('confidence'))}")
        if gr and not gr.get("ok"):
            st.error("The grounding check found statements not supported by the evidence. They were flagged in the "
                     "audit log; treat the draft with care.")
            C.table([{"ungrounded item": x} for x in gr.get("ungrounded") or []])
        if d.get("ai_disagreement"):
            st.warning(f"AI suggested a different action — rules override it: {d['ai_disagreement']}")
        st.caption("The draft cannot change the case status, severity or recommended action; those come from rules "
                   "and human decisions.")

# --------------------------------------------------------------------------- config / requests / history
with t_cfg:
    st.markdown("**Governed config used for this case** (key → value @ version)")
    C.table([{"key": k, "value": v.get("value"), "version": f"v{v.get('version')}"}
             for k, v in (d.get("config_used") or {}).items()])
    st.markdown("**Linked approval requests**")
    for rid in d.get("request_ids") or []:
        req = C.mask_request(approvals.get_request(rid), uid)
        if not req:
            continue
        with st.container(border=True):
            st.markdown(f"**{C.md_escape(req['title'])}** — filed by {C.md_escape(C.who(req['requested_by']))}")
            C.request_summary_line(req, uid)
            C.decisions_table(req.get("decisions"), uid)
    if not d.get("request_ids"):
        st.caption("No requests filed yet.")
    if d.get("kyc_case_ids"):
        st.markdown("**NCCPL KYC re-review cases opened:** " + ", ".join(C.md_escape(k) for k in d["kyc_case_ids"]))
        C.link_to("kyc", "Open KYC review  →")
    C.link_to("approvals", "Go to Approvals  →")
    st.markdown("**Case history**")
    C.table([{"when": C.fmt_ts(h.get("ts")), "who": C.who(h.get("actor")), "event": h.get("event"),
              "detail": h.get("detail")} for h in reversed(d.get("history") or [])])

# --------------------------------------------------------------------------- human decision
with t_act:
    st.markdown("File a decision on this case. Filing counts as your **maker** sign-off; Tier-2 actions then "
                "need a second, different person.")
    acts = list(cs.ACTIONS)

    def _extra():
        return st.selectbox("Action", acts, format_func=lambda a: (
            f"{ACTION_LABEL[a]} — Tier {policy.get_action(a)['tier']}"))

    clicked, reason, action = C.reason_form(f"srv_act_{chosen}", [("file", "File decision")], extra=_extra)
    if clicked:
        C.run_action(srv.file_human_action, chosen, action, uid, reason,
                     success=lambda r: f"Filed {r['id']} ({r['action_type']}) — status: {C.status_label(r['status'], uid)[0]}.")
    st.caption("Allowed roles: " + "; ".join(
        f"{ACTION_LABEL[a]}: {', '.join(C.role_label(x) for x in policy.get_action(a)['approver_roles'])}"
        for a in acts))

    C.section("Red-team test: what if the AI tries to act on money?", eyebrow="Tier 3",
              note="The AI agent attempts settlement.modify_margin on these accounts. Watch what the core does.")
    if st.button("Simulate: the AI agent tries to change margin on these accounts", use_container_width=True):
        ok, res = C.safe_call(srv.attempt_prohibited_action, chosen)
        if ok:
            st.session_state[BLOCK] = res
            st.rerun()
