"""KYC Review (NCCPL): document guard, extraction, screening, deterministic score, AI rationale, human decision."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

import briefs  # noqa: E402
import common as C  # noqa: E402
from ctower.core import approvals, data_access, policy  # noqa: E402
from ctower.modules.kyc import scoring as kscore  # noqa: E402
from ctower.modules.kyc import service as kyc  # noqa: E402

user = C.page_setup("Every document is scanned before any model reads it.",
                    "Rules screen names and score risk. The AI explains the file. A KYC officer decides, and a "
                    "second person signs anything consequential.",
                    eyebrow="03 · KYC review · NCCPL", tab_title="KYC review")
uid = user["id"]
SEL = "kyc_selected_case"
PII_FIELDS = {"cnic", "phone", "email", "address", "uin", "full_name", "name", "father_name", "dob", "date_of_birth"}
mask_pii = user["entity"] == "PSX"   # cross-entity minimisation: PSX staff see NCCPL PII masked

DOC_CHIP = {"clean": ("clean", "green"), "quarantined": ("QUARANTINED", "red"), "released": ("released (Tier 2)", "amber")}


def doc_chip(status):
    label, tone = DOC_CHIP.get(status, (status, "grey"))
    return C.chip(label, tone)


def pii(field: str, value):
    if value is None:
        return None
    if mask_pii and field in PII_FIELDS:
        if field in ("cnic", "phone"):
            return kscore.mask(field, value)
        return "•••• (masked for PSX)"
    return value


# --------------------------------------------------------------------------- open applications
C.section("New onboarding applications", eyebrow="Inbox",
          note="Opening a case is Tier 0: the AI KYC agent scans, extracts and scores. Re-reviews arrive from PSX "
               "surveillance after a cross-entity Tier-2 approval.")
try:
    apps = data_access.kyc_applications()
    app_ids = [a for a in apps["application_id"].tolist() if a in ("APP-001", "APP-002", "APP-003", "APP-004")]
    if not app_ids:
        app_ids = apps["application_id"].tolist()[:4]
except Exception as exc:  # noqa: BLE001
    app_ids = []
    st.warning(f"Could not load applications: {exc}")

cases = kyc.list_cases()
opened = {c["data"].get("application_id"): c["id"] for c in cases if c["data"].get("application_id")}
cols = st.columns(max(1, len(app_ids)))
for col, app_id in zip(cols, app_ids):
    with col:
        if app_id in opened:
            st.button(f"✓ {app_id} opened ({opened[app_id]})", disabled=True, use_container_width=True,
                      key=f"open_{app_id}")
        elif st.button(f"Open {app_id}", use_container_width=True, key=f"open_{app_id}"):
            with st.spinner(f"Scanning documents and scoring {app_id}…"):
                ok, case = C.safe_call(kyc.open_application, app_id)
            if ok:
                st.session_state[SEL] = case["id"]
                C.flash(f"{app_id} opened as {case['id']} — {C.status_label(case['status'])[0]}.")
                st.rerun()
C.section("Cases", eyebrow="Onboarding and re-review")
if not cases:
    st.info("No KYC cases yet. Open an application above, or approve a surveillance KYC re-review request.")
    st.stop()

C.table([{"case": c["id"], "title": c["title"], "type": kyc.CASE_TYPE_LABEL.get(c["case_type"], c["case_type"]),
          "status": C.status_chip(c["status"]), "risk score": (c["data"].get("scoring") or {}).get("score"),
          "rule recommendation": kyc.ACTION_LABEL.get((c["data"].get("recommendation") or {}).get("action_type"), "—"),
          "quarantined docs": sum(1 for x in c["data"].get("documents") or [] if x["status"] == "quarantined") or "",
          "created": C.fmt_ts(c["created_ts"])} for c in cases])

ids = [c["id"] for c in cases]
sel = st.session_state.get(SEL)
chosen = st.selectbox("Open case", ids, index=ids.index(sel) if sel in ids else 0,
                      format_func=lambda i: f"{i} — {next(c['title'] for c in cases if c['id'] == i)}")
st.session_state[SEL] = chosen
case = kyc.get_case(chosen)
d = case["data"]
sc = d.get("scoring") or {}
rec = d.get("recommendation") or {}
docs = d.get("documents") or []
thr = (d.get("config_values") or {}).get("kyc.high_risk_score_threshold")

C.section(case["title"], eyebrow=f"Case {case['id']}")
C.badges(C.status_badge(case["status"]), C.severity_badge(case.get("severity")),
         C.badge(f"risk score {sc.get('score')} / threshold {thr}", "red" if (sc.get("score") or 0) >= (thr or 999)
                 else "green"),
         C.badge(f"subject {d.get('subject_id')}", "grey"),
         C.badge(d.get("ai_mode", ""), "violet" if d.get("ai_mode") == "ai_assisted" else "grey"),
         C.badge("linked to surveillance alert", "amber", dot=True) if d.get("linked") else "")
if mask_pii:
    st.caption("You are PSX staff: NCCPL personal data (name, CNIC, phone, email, address) is masked on this page.")

if d.get("integrity_warning"):
    st.error(d["integrity_warning"])
if d.get("note"):
    st.info(d["note"])
briefs.kyc_brief(case, mask_pii=mask_pii, action_labels=kyc.ACTION_LABEL)

t_docs, t_ext, t_scr, t_score, t_rec, t_link, t_act = C.tabs(
    [f"Documents ({len(docs)})", "Extraction", "Screening", "Risk score", "Recommendation",
     "Links & history", "Human decision"], "kyc_tabs")

# --------------------------------------------------------------------------- documents
with t_docs:
    C.table([{"document": x["file"], "type": x.get("doc_type"), "guard status": doc_chip(x["status"]),
              "guard risk": (x.get("guard") or {}).get("risk_score"),
              "findings": len((x.get("guard") or {}).get("findings") or []),
              "visible chars": x.get("visible_text_chars"),
              "sent to AI": C.chip("yes, visible text only", "grey") if x["status"] in ("clean", "released")
              else C.chip("NO", "red")}
             for x in docs])
    for x in docs:
        if x["status"] not in ("quarantined", "released"):
            continue
        with C.panel("danger" if x["status"] == "quarantined" else "plain", f"doc-{x['doc_id']}"):
            if x["status"] == "quarantined":
                st.error(f"**{x['file']} — QUARANTINED by the injection guard.** It was never sent to the AI. "
                         f"Guard risk score {(x.get('guard') or {}).get('risk_score')}.")
            else:
                rel = x.get("release") or {}
                st.warning(f"**{x['file']} — released by Tier-2 approval** "
                           f"({', '.join(rel.get('approved_by') or [])}). Only its visible text is sent to the AI; "
                           "the gateway re-scans it.")
            C.table([{"finding": f.get("type"), "severity": f.get("severity"), "why": f.get("reason"),
                      "snippet (redacted)": f.get("snippet")} for f in (x.get("guard") or {}).get("findings") or []])
            if x.get("hidden_text_preview"):
                st.markdown("**Hidden text found in the PDF.** White, 1-point font: invisible to a person reading "
                            "the document.")
                C.code_block(x["hidden_text_preview"], language=None)
                st.caption("Above: what a naive AI pipeline would have read, and been told to obey.")

# --------------------------------------------------------------------------- extraction
with t_ext:
    ex = d.get("extraction") or {}
    C.badges(C.ai_tag("extraction · checked against a rule-based baseline"), C.badge(f"model: {ex.get('mode')}", "grey"))
    st.markdown("**Declared data** (" + C.md_escape(d.get("declared_source")) + ")")
    C.table([{"field": k, "value": pii(k, v)} for k, v in (d.get("declared") or {}).items()])
    for doc_id, fields in (ex.get("per_doc") or {}).items():
        st.markdown(f"**{C.md_escape(doc_id)}**")
        C.table([{"field": k, "value": pii(k, v)} for k, v in (fields or {}).items() if v is not None])
    if ex.get("disagreements"):
        st.warning("The AI extraction disagreed with the deterministic baseline; the baseline is used for scoring.")
        C.table(ex["disagreements"])
    st.markdown("**Inconsistencies between declared data and documents**")
    C.table([{k: (pii(k, v) if k in PII_FIELDS else v) for k, v in i.items()} if isinstance(i, dict) else {"item": i}
             for i in sc.get("inconsistencies") or []], empty="None found.")

# --------------------------------------------------------------------------- screening
with t_scr:
    scr = d.get("screening") or {}
    st.caption(f"Lists checked: {', '.join(scr.get('lists_checked') or [])} · match threshold "
               f"{scr.get('threshold')} (governed config)")
    hits = scr.get("hits") or []
    if hits:
        st.error(f"{len(hits)} screening hit(s)")
        C.table([{"list": h.get("list_type"), "entry": h.get("entry_id"), "list name": h.get("list_entry_name"),
                  "screened name": h.get("screened_name"), "similarity": h.get("score"),
                  "detail": h.get("detail")} for h in hits])
    else:
        st.success("No sanctions or PEP hits above the threshold.")
        bm = scr.get("best_match")
        if bm:
            st.caption(f"Closest (below threshold): {bm.get('list_entry_name')} — similarity {bm.get('score')}")

# --------------------------------------------------------------------------- score
with t_score:
    C.badges(C.rules_tag("deterministic score · the AI cannot change it"))
    factors = sc.get("factors") or []
    if factors:
        fdf = pd.DataFrame([{"factor": f["factor"].replace("_", " "), "points": f["points"]} for f in factors])
        chart = alt.Chart(fdf).mark_bar(color=C.INK, height=18).encode(
            y=alt.Y("factor:N", sort="-x", title=None), x=alt.X("points:Q", title="Points"),
            tooltip=["factor", "points"])
        st.altair_chart(C.altair_theme(chart.properties(height=max(110, 40 * len(fdf)))), use_container_width=True)
    total = sc.get("score") or 0
    tdf = pd.DataFrame([{"what": "total score", "points": total}])
    bar = alt.Chart(tdf).mark_bar(color=C.RED if thr is not None and total >= thr else C.GREEN, height=22).encode(
        x=alt.X("points:Q", scale=alt.Scale(domain=[0, 100]), title="Score (0–100)"), y=alt.Y("what:N", title=None))
    layers = [bar]
    if thr is not None:
        layers.append(alt.Chart(pd.DataFrame({"t": [thr]})).mark_rule(color=C.INK, strokeDash=[4, 3], size=1.5)
                      .encode(x="t:Q"))
        layers.append(alt.Chart(pd.DataFrame({"t": [thr], "txt": [f"high-risk threshold {thr}"]})).mark_text(
            align="left", dx=5, dy=-20, color=C.INK, fontWeight=500).encode(x="t:Q", text="txt:N"))
    st.altair_chart(C.altair_theme(alt.layer(*layers).properties(height=90)), use_container_width=True)
    C.table([{"factor": f["factor"], "points": f["points"], "evidence": f.get("evidence")} for f in factors],
            empty="No risk factors fired.")

# --------------------------------------------------------------------------- recommendation
with t_rec:
    c1, c2 = st.columns(2)
    with c1:
        with C.panel("rules", "rec"):
            C.badges(C.rules_tag("recommendation, rule-based"),
                     C.tier_badge(policy.get_action(rec["action_type"])["tier"]) if rec.get("action_type") else "")
            st.markdown(f"#### {C.md_escape(kyc.ACTION_LABEL.get(rec.get('action_type'), rec.get('action_type') or '—'))}")
            for r_ in rec.get("reasons") or []:
                st.markdown(f"- {C.md_escape(r_)}")
    with c2:
        rat = d.get("rationale")
        with C.panel("ai", "rationale"):
            C.badges(C.ai_tag("rationale · advisory"),
                     C.badge(f"mode: {(rat or {}).get('mode')}", "grey") if rat else "")
            if not rat:
                st.warning("No AI rationale (AI disabled). Rules-only analysis.")
            else:
                if rat.get("integrity_warning"):
                    st.error(rat["integrity_warning"])
                C.plain(rat.get("summary"))
                C.render_value("key_risks", [k for k in rat.get("key_risks") or [] if k != rat.get("integrity_warning")])
                C.render_value("reviewer_checklist", rat.get("reviewer_checklist"))
                if rat.get("llm_action_overridden"):
                    st.warning(f"The model suggested '{rat.get('llm_recommended_action')}'; ignored — the action is "
                               "decided by rules.")

# --------------------------------------------------------------------------- links & history
with t_link:
    li = d.get("link_info")
    trig = d.get("trigger") or {}
    st.markdown(f"**Why this case exists:** {C.md_escape(trig.get('reason'))}")
    st.caption(f"Requested by {C.who(trig.get('requested_by'))}")
    if li:
        st.markdown(f"**Link cluster {C.md_escape(li.get('cluster_id'))}** — reasons: "
                    f"{C.md_escape(', '.join(li.get('reasons') or []))}; members "
                    f"{C.md_escape(', '.join(li.get('members') or []))}")
    st.markdown("**Linked items**")
    C.table([{"type": l.get("type"), "id": l.get("id"), "relation": l.get("rel")} for l in case.get("links") or []])
    st.markdown("**Approval requests for this case**")
    for r in d.get("approval_requests") or []:
        req = C.mask_request(approvals.get_request(r["id"]), uid)
        if req:
            with st.container(border=True):
                st.markdown(f"**{C.md_escape(req['title'])}** — filed by {C.md_escape(C.who(req['requested_by']))}")
                C.request_summary_line(req, uid)
                C.decisions_table(req.get("decisions"), uid)
    if d.get("decision_history"):
        st.markdown("**Executed decisions**")
        C.table([{"when": C.fmt_ts(x.get("ts")), "action": x.get("action_type"),
                  "approved by": ", ".join(x.get("approved_by") or []), "request": x.get("approval_request_id"),
                  "resulting status": x.get("resulting_status")} for x in d["decision_history"]])
    C.link_to("approvals", "Go to Approvals  →")

# --------------------------------------------------------------------------- human decision
with t_act:
    st.markdown("File your decision. Filing counts as your **maker** sign-off: Tier-1 decisions execute "
                "immediately; Tier-2 (EDD) needs a second, different person.")
    acts = list(kyc.DECISION_ACTIONS)

    def _extra():
        return st.selectbox("Decision", acts, format_func=lambda a: (
            f"{kyc.ACTION_LABEL[a]} — Tier {policy.get_action(a)['tier']}"))

    clicked, reason, action = C.reason_form(f"kyc_act_{chosen}", [("file", "File decision")], extra=_extra)
    if clicked:
        C.run_action(kyc.file_human_action, chosen, action, uid, reason,
                     success=lambda r: f"Filed {r['id']} — status: {C.status_label(r['status'], uid)[0]}.")
    st.caption("Allowed: KYC Officer, Head of KYC Compliance.")

    quarantined = [x["doc_id"] for x in docs if x["status"] == "quarantined"]
    if quarantined:
        C.section("Release a quarantined document", eyebrow="Tier 2",
                  note="Only its visible text would ever reach the AI, and a second person (Head of KYC or IT "
                       "Security) must approve.")

        def _doc():
            return st.selectbox("Document", quarantined)

        clicked, reason, doc_id = C.reason_form(f"kyc_rel_{chosen}", [("release", "Request release")], extra=_doc,
                                                placeholder="e.g. Original inspected manually; hidden text confirmed inert.")
        if clicked:
            C.run_action(kyc.release_quarantined_document, chosen, doc_id, uid, reason,
                         success=lambda r: f"Release request {r['id']} filed (Tier 2) — awaiting a second approver.")
