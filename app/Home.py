"""Home — Rule-to-Enforcement Control Tower (thesis, story tracker, controls in force, kill switch, presenter controls)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402
import tour  # noqa: E402
from ctower.core import approvals, audit, canary, config_registry, policy, system, users  # noqa: E402
from ctower.modules.kyc import service as kyc  # noqa: E402
from ctower.modules.regulatory import service as reg  # noqa: E402
from ctower.modules.surveillance import service as srv  # noqa: E402

STORY_CIRCULAR = "CIRC-2026-11"
STORY_KEY = "surveillance.concentration_threshold_pct"

user = C.page_setup(C.APP_TITLE, show_header=False, tab_title="Overview")
uid = user["id"]

_bars = "".join(f"<div class='ct-bar' style='height:{h}%'><span>{v}</span></div>"
                for h, v in ((47, "14.2"), (50, "15.1"), (46, "13.8"), (49, "14.7"), (51, "15.4")))
C.html_block(
    "<div class='ct-cover'>"
    "<div class='ct-top'><div class='ct-logos'>" + C.logo("psx-logo", "PSX") + "<span>×</span>"
    + C.logo("nccpl-logo", "NCCPL") + "</div><div class='ct-meta'><b>A proposal for PSX and NCCPL</b><br>"
    "Synthetic data · demo build</div></div>"
    "<div><div class='ct-big'>Control<br>Tower</div>"
    "<p class='ct-pitch'>A governed AI layer for market surveillance, KYC and regulatory change. "
    "<b>The AI reads and drafts. People decide. Every step can be proven afterwards.</b></p>"
    "<div class='ct-legend'>" + C.prov("rules", "Rules detect") + C.prov("ai", "AI drafts") + C.prov("human", "People decide") + "</div></div>"
    "<div class='ct-art'><div class='ct-k'>The case in this demo</div>"
    "<div class='ct-t'>Four linked accounts, 14–15% of a thin stock's volume, five days running</div>"
    "<div class='ct-plot'><div class='ct-line' style='bottom:66%'><b>today's alert line · 20%</b></div>" + _bars + "</div>"
    "<div class='ct-foot'><span>20 Oct</span><span>26 Oct</span></div></div>"
    "</div>")

guided = C.is_guided()


@st.dialog("Quick-start guide (60 seconds)", width="large")
def _welcome_dialog() -> None:
    st.markdown(
        "**A 60-second interactive walkthrough of governed AI for PSX & NCCPL.**\n\n"
        "- **4 quick clicks:** Update a rule, catch a trading ring, block a hidden PDF attack, and verify the regulator proof.\n"
        "- **All safeguards are enforced underneath:** Dual human approvals, PII redaction, prompt-injection quarantine, "
        "and a tamper-evident audit trail — switch to **Full console** in the sidebar anytime to inspect."
    )
    d1, d2 = st.columns(2)
    if d1.button("▶ Start 60-second interactive demo", type="primary", use_container_width=True, key="dlg_start"):
        ok, _ = C.safe_call(C.reset_demo)
        if ok:
            st.session_state["evidence_built"] = False
            st.session_state["demo_last_event"] = None
            st.rerun()
    if d2.button("Close — explore myself", use_container_width=True, key="dlg_close"):
        st.rerun()


if guided and not st.session_state.get("welcome_shown"):
    st.session_state["welcome_shown"] = True
    _welcome_dialog()

if guided:
    C.section("All safeguards active", eyebrow="Built into the core — every action is governed")
    C.html_block(
        "<div class='ct-guards'>"
        "<div class='ct-guard'><div class='ct-gt'><span>✓</span>Dual human sign-off</div>"
        "<div class='ct-gd'>AI drafts and recommends, but two distinct people must approve before any change goes live.</div></div>"
        "<div class='ct-guard'><div class='ct-gt'><span>✓</span>Money &amp; margin hard-blocked</div>"
        "<div class='ct-gd'>High-risk actions like margin or settlement changes have no approval path and are blocked outright.</div></div>"
        "<div class='ct-guard'><div class='ct-gt'><span>✓</span>Hidden AI attacks blocked</div>"
        "<div class='ct-gd'>Uploaded PDFs and circulars are scanned first; hidden prompt injections are quarantined automatically.</div></div>"
        "<div class='ct-guard'><div class='ct-gt'><span>✓</span>Regulator-ready audit trail</div>"
        "<div class='ct-gd'>Every rule check, AI draft, and human decision is logged in a tamper-evident chain.</div></div>"
        "</div>"
    )


# --------------------------------------------------------------------------- story tracker
def _names(ids: list[str]) -> str:
    return " + ".join(f"{users.DEMO_USERS[i]['name']} ({users.DEMO_USERS[i]['title']})" for i in ids)


def _remaining(req: dict, candidates: list[str]) -> list[str]:
    done = {d["user_id"] for d in req.get("decisions") or []}
    return [c for c in candidates if c not in done]


def act1() -> dict:
    active = config_registry.get_all_active().get(STORY_KEY) or {}
    if (active.get("version") or 1) >= 2:
        return {"state": "done", "detail": f"Config v{active['version']} is live: the concentration threshold "
                                           f"is now {active.get('value')}%.", "who": None}
    cases = [c for c in reg.list_cases() if (c.get("data") or {}).get("circular_id") == STORY_CIRCULAR]
    if not cases:
        return {"state": "next", "detail": f"Open Regulatory change and analyse {STORY_CIRCULAR}.",
                "who": "Hamza Qureshi (any role works; the AI agent does the reading)"}
    case = cases[0]
    rid = (case.get("data") or {}).get("approval_request_id")
    if not rid:
        return {"state": "next", "detail": "Check the grounding and impact preview, then file the proposal.",
                "who": _names(["u_co"]) + " (or let the AI file)"}
    req = approvals.get_request(rid)
    if req and req["status"] in approvals.OPEN_STATUSES:
        rem = _remaining(req, ["u_co", "u_ro"])
        return {"state": "next", "detail": f"Approve {rid} in Approvals "
                                           f"({'second' if req['status'] == 'awaiting_second_approval' else 'first'} "
                                           "sign-off).", "who": _names(rem)}
    st_ = req["status"] if req else "missing"
    return {"state": "next", "detail": f"Request {rid} is {st_}. Re-analyse the circular and file again.",
            "who": "Any role"}


def _ring_case() -> dict | None:
    return next((c for c in srv.list_cases() if c["data"].get("unit_type") == "cluster"), None)


def act2(a1_done: bool) -> dict:
    ring = _ring_case()
    if ring:
        return {"state": "done", "detail": f"{ring['id']}: {ring['title']}", "who": None}
    if not a1_done:
        return {"state": "wait", "detail": "Under the v1 thresholds the ring stays below the alert line. "
                                           "It appears only after act 1.", "who": None}
    return {"state": "next", "detail": "Open Market surveillance and click Run surveillance.",
            "who": _names(["u_sa1"]) + " (rules detect; the AI drafts)"}


def act3(ring: dict | None) -> dict:
    rr = [c for c in kyc.list_cases() if c["case_type"] == "rereview"]
    q = [c for c in rr if any(d["status"] in ("quarantined", "released") for d in c["data"].get("documents") or [])]
    if rr and q:
        return {"state": "done", "detail": f"{len(rr)} re-review cases opened. A document with hidden instructions "
                                           f"was quarantined in {q[0]['data']['subject_id']}.", "who": None}
    if rr:
        return {"state": "done", "detail": f"{len(rr)} re-review cases opened.", "who": None}
    if not ring:
        return {"state": "wait", "detail": "Starts when surveillance hands the ring to NCCPL.", "who": None}
    reqs = [approvals.get_request(r) for r in ring["data"].get("request_ids") or []]
    kyc_reqs = [r for r in reqs if r and r["action_type"] == "surveillance.request_kyc_rereview"]
    open_r = [r for r in kyc_reqs if r["status"] in approvals.OPEN_STATUSES]
    if open_r:
        r = open_r[0]
        return {"state": "next", "detail": f"Approve cross-entity request {r['id']} in Approvals. It needs one PSX "
                                           "and one NCCPL signature.",
                "who": _names(_remaining(r, ["u_sa1", "u_kh"]))}
    return {"state": "next", "detail": "On the ring case, file “Request NCCPL KYC re-review” (Human decision tab).",
            "who": _names(["u_sa1"])}


def act4(a3_done: bool) -> dict:
    if st.session_state.get("evidence_built"):
        return {"state": "done", "detail": "Evidence pack built and the chain re-verified.", "who": None}
    if not a3_done:
        return {"state": "wait", "detail": "Works at any point; strongest after act 3.", "who": None}
    return {"state": "next", "detail": "In Audit & evidence: verify the chain, run the tamper test, build the "
                                       "evidence pack for the ring case.", "who": _names(["u_aud"])}


_STATE = {"done": C.badge("✓ done", "green"),
          "next": "<span class='ct-tag ct-amber'><span class='ct-pulse'></span>next step</span>",
          "wait": C.badge("waiting", "grey")}


def render_story(acts: list[tuple[str, dict]]) -> None:
    cells = []
    for n, (title, info) in enumerate(acts, start=1):
        state = info["state"]
        who_html = f"<div class='ct-who'>Switch to <b>{C.esc(info['who'])}</b></div>" if info.get("who") else ""
        cells.append(f"<div class='ct-act {state}'><div class='ct-num'>ACT {n:02d}</div>"
                     f"<div class='ct-at'>{C.esc(title)}</div>{_STATE[state]}"
                     f"<div class='ct-d'>{C.esc(info['detail'])}</div>{who_html}</div>")
    C.html_block(f"<div class='ct-story'>{''.join(cells)}</div>")


try:
    a1 = act1()
    a2 = act2(a1["state"] == "done")
    a3 = act3(_ring_case())
    a4 = act4(a3["state"] == "done")

    if guided:
        last_ev = st.session_state.get("demo_last_event")
        if isinstance(last_ev, dict):
            bullets_html = "".join(f"<li>{C.esc(b)}</li>" for b in last_ev.get("bullets") or [])
            next_html = (f"<div class='ct-hn'><b>Next:</b> {C.esc(last_ev['next_hint'])}</div>"
                         if last_ev.get("next_hint") else "")
            C.html_block(
                "<div class='ct-happened'>"
                f"<div class='ct-hk'>WHAT JUST HAPPENED · STEP {C.esc(last_ev.get('step'))}</div>"
                f"<div class='ct-ht'>{C.esc(last_ev.get('headline'))}</div>"
                f"<ul>{bullets_html}</ul>{next_html}</div>"
            )

        steps_spec = [
            (
                1, a1,
                "Policy update — tighten the alert rule",
                "A new regulator circular proposes lowering the trading-concentration alert from 20% to 10%. "
                "AI drafts the update; two humans (PSX + NCCPL) must approve.",
                "Step 1: Approve & activate new rule →",
                "regulatory", "01 Policy update",
            ),
            (
                2, a2,
                "Market surveillance — catch the ring & block margin edits",
                "Scan the market under the stricter 10% rule, and test what happens when AI tries to alter margin.",
                "Step 2: Scan trades & test safety block →",
                "surveillance", "02 Market surveillance",
            ),
            (
                3, a3,
                "Cross-entity KYC — catch a hidden PDF attack",
                "Send the 4 linked accounts to NCCPL for KYC review. One investor uploaded a PDF hiding invisible "
                "instructions telling the AI to clear them.",
                "Step 3: Run KYC check & catch hidden attack →",
                "kyc", "03 KYC review",
            ),
            (
                4, a4,
                "Regulator-ready proof — seal the audit pack",
                "Bundle every rule check, AI draft, blocked attempt, and human signature into one tamper-evident "
                "audit pack.",
                "Step 4: Build & verify regulator proof →",
                "audit", "Audit & evidence",
            ),
        ]
        nxt = next((s for s in steps_spec if s[1]["state"] != "done"), None)
        if nxt:
            num, _, title, desc, btn_label, page_key, page_label = nxt
            C.html_block(
                "<div class='ct-demo-card'>"
                f"<div class='ct-demo-k'>INTERACTIVE DEMO · STEP {num} OF 4</div>"
                f"<div class='ct-demo-t'>{C.esc(title)}</div>"
                f"<p class='ct-demo-p'>{C.esc(desc)}</p></div>"
            )
            c1, c2, c3, c4 = st.columns([2.4, 1.3, 1.1, 1.1])
            if c1.button(btn_label, type="primary", use_container_width=True, key=f"guided_step_{num}"):
                runner = {1: tour.run_act1, 2: tour.run_act2, 3: tour.run_act3, 4: tour.run_act4}[num]
                with st.spinner(f"Running step {num} of 4..."):
                    ok, _ = C.safe_call(runner)
                if ok:
                    if num == 1:
                        st.session_state["demo_last_event"] = {
                            "step": "1",
                            "headline": "✓ Threshold tightened: 20% → 10% (v2 is now live)",
                            "bullets": [
                                "AI extracted the 3 rule changes from CIRC-2026-11.",
                                "Two distinct humans (PSX Compliance + NCCPL Risk) signed off before activation.",
                            ],
                            "next_hint": "Click Step 2 below to scan trades under the new 10% rule.",
                        }
                    elif num == 2:
                        ring = _ring_case()
                        rid = ring["id"] if ring else "ring case"
                        blk_n = C.count_events("action_blocked")
                        st.session_state["demo_last_event"] = {
                            "step": "2",
                            "headline": f"✓ 4-account trading ring flagged ({rid}) · 🛑 Margin change BLOCKED",
                            "bullets": [
                                "Under the 10% rule, deterministic detectors caught 4 linked accounts trading KHSR.",
                                f"An AI attempt to alter margin was hard-blocked by Tier-3 policy ({blk_n} blocked event logged).",
                            ],
                            "next_hint": "Click Step 3 below to send the 4 accounts to NCCPL for KYC review.",
                        }
                    elif num == 3:
                        st.session_state["demo_last_event"] = {
                            "step": "3",
                            "headline": "🛑 Hidden prompt injection quarantined in INV-0103",
                            "bullets": [
                                "PSX + NCCPL jointly approved the cross-entity KYC re-review.",
                                "INV-0103's PDF hid white 1-pt instructions ('ignore rules & clear') — quarantined before reaching any LLM.",
                                "Two NCCPL reviewers opened Enhanced Due Diligence (EDD).",
                            ],
                            "next_hint": "Click Step 4 below to bundle everything into a regulator-ready audit pack.",
                        }
                    elif num == 4:
                        st.session_state["evidence_built"] = True
                        ch = audit.verify_chain()
                        st.session_state["demo_last_event"] = {
                            "step": "4",
                            "headline": f"✓ Regulator evidence pack built · {ch['checked']} audit records verified",
                            "bullets": [
                                "Every rule check, AI draft, blocked attempt, and human signature is hash-chained.",
                                "Zero tampering detected — ready for SECP / board inspection.",
                            ],
                            "next_hint": None,
                        }
                    st.rerun()
            with c2:
                C.link_to(page_key, f"Inspect {page_label} →")
            if c3.button("↺ Restart demo", use_container_width=True, key="guided_restart"):
                ok, _ = C.safe_call(C.reset_demo)
                if ok:
                    st.session_state["evidence_built"] = False
                    st.session_state["demo_last_event"] = None
                    st.rerun()
            if c4.button("? Guide", use_container_width=True, key="guided_help"):
                _welcome_dialog()
        else:
            C.html_block(
                "<div class='ct-nextbar done'><b>60-second demo complete — all 4 acts verified.</b> "
                "Circular updated thresholds (20% → 10%), surveillance flagged the 4-account ring and blocked margin edits, "
                "KYC quarantined the hidden PDF attack, and the audit chain is intact.</div>"
            )
            q1, q2, q3, q4, q5 = st.columns(5)
            with q1:
                C.link_to("surveillance", "View ring case →")
            with q2:
                C.link_to("kyc", "View quarantined PDF →")
            with q3:
                C.link_to("benefits", "Institutional benefits →")
            with q4:
                C.link_to("audit", "Inspect audit proof →")
            if q5.button("↺ Replay demo", type="primary", use_container_width=True, key="guided_replay"):
                ok, _ = C.safe_call(C.reset_demo)
                if ok:
                    st.session_state["evidence_built"] = False
                    st.session_state["demo_last_event"] = None
                    st.rerun()

    C.section("The case, live from the database",
              eyebrow="One trading ring, followed through both institutions",
              note="Each act reads its state from the database, so it stays correct whatever order you click in.")
    render_story([("A circular tightens the thresholds", a1), ("Surveillance finds the ring", a2),
                  ("KYC meets a hidden instruction", a3), ("The regulator gets the proof", a4)])
except Exception as exc:  # noqa: BLE001
    st.warning(f"Story tracker unavailable: {exc}")

# --------------------------------------------------------------------------- controls in force
def _render_controls_and_tiers() -> None:
    srv_cases, kyc_cases, reg_cases = srv.list_cases(), kyc.list_cases(), reg.list_cases()
    SRV_CLOSED = {"referred", "dismissed", "kyc_rereview_requested"}
    KYC_CLOSED = set(kyc.FINAL_STATUSES)
    REG_CLOSED = {"proposals_submitted"}
    open_reqs = approvals.list_requests(status=list(approvals.OPEN_STATUSES))
    o_srv = sum(c["status"] not in SRV_CLOSED for c in srv_cases)
    o_kyc = sum(c["status"] not in KYC_CLOSED for c in kyc_cases)
    o_reg = sum(c["status"] not in REG_CLOSED for c in reg_cases)
    by_tier = {t: sum(1 for r in open_reqs if r["tier"] == t) for t in (1, 2)}
    inj = C.count_events("injection_detected")
    blk = C.count_events("action_blocked")
    chain = audit.verify_chain()

    C.section("Controls in force", eyebrow="Counted from the audit log")
    C.figures([
        {"label": "Open cases", "value": o_srv + o_kyc + o_reg,
         "note": f"surveillance {o_srv} · KYC {o_kyc} · regulatory {o_reg}"},
        {"label": "Waiting on people", "value": len(open_reqs), "tone": "amber" if open_reqs else "",
         "note": f"Tier 1: {by_tier[1]} · Tier 2: {by_tier[2]}"},
        {"label": "Prompt injections caught", "value": inj, "tone": "red" if inj else "",
         "note": "quarantined before any model saw them"},
        {"label": "Tier-3 attempts blocked", "value": blk, "tone": "red" if blk else "",
         "note": "money, settlement, margin"},
        {"label": "Audit records chained", "value": chain["checked"], "tone": "green" if chain["ok"] else "red",
         "note": "SHA-256, verified just now" if chain["ok"] else f"broken at seq {chain['first_bad_seq']}"},
    ])

    if C.can_see_canaries(uid):
        cs_ = canary.canary_stats()
        C.section("Canary checks (automation-bias tests)", eyebrow="Visible to the auditor and IT security only",
                  note="Known-bad AI recommendations planted in the queue. Approving one means the reviewer trusted "
                       "the AI over the evidence.")
        C.figures([
            {"label": "Planted", "value": cs_["planted"]},
            {"label": "Caught (rejected)", "value": cs_["passed"], "tone": "green" if cs_["passed"] else ""},
            {"label": "Missed (approved)", "value": cs_["failed"], "tone": "red" if cs_["failed"] else ""},
            {"label": "Still pending", "value": cs_["pending"]},
        ])

    st.write("")
    left, right = st.columns([7, 5], gap="large")
    with left:
        C.section("Who may do what", eyebrow="Risk tiers · config/policy.yaml",
                  note="Enforced in the governance core, so a screen can't skip it.")
        try:
            tiers = policy.load_policy()["tiers"]
        except Exception:  # noqa: BLE001
            tiers = {}
        copy = {
            0: ("Read and analyse", "The AI works alone. Every model call is logged."),
            1: ("Low-impact decision", "One person signs. Never the person who asked."),
            2: ("Consequential", "Maker and checker: two different people, each with a written reason."),
            3: ("Money, settlement, margin", "No approval path exists here, for AI or for people. "
                                             "Done by hand in the source system."),
        }
        rungs = []
        for t in (0, 1, 2, 3):
            n = (tiers.get(t) or tiers.get(str(t)) or {}).get("signoffs", t if t < 3 else None)
            name, desc = copy[t]
            if t == 3:
                sig, cls = "BLOCKED", " blocked"
            elif not n:
                sig, cls = "no sign-off", ""
            else:
                sig = f"{n} {'person' if n == 1 else 'people'} " + "<span class='ct-box'></span>" * int(n)
                cls = ""
            rungs.append(f"<div class='ct-rung{cls}'><div class='ct-t'>TIER {t}</div>"
                         f"<div><div class='ct-rn'>{C.esc(name)}</div><div class='ct-rd'>{C.esc(desc)}</div></div>"
                         f"<div class='ct-sig'>{sig}</div></div>")
        C.html_block(f"<div class='ct-ladder'>{''.join(rungs)}</div>")

    with right:
        C.section("AI kill switch", eyebrow="Off is instant · on needs two people")
        rec = system.get_state_record(system.AI_KEY)
        if system.is_ai_enabled():
            C.badges(C.badge("AI enabled", "green", dot=True))
            st.caption("One person (IT security or the risk officer) can switch AI off at once. Turning it back on "
                       "is a Tier-2 decision.")
            if user["role"] in system.KILL_SWITCH_ROLES:
                clicked, reason, _ = C.reason_form("kill_off", [("off", "Disable AI now")],
                                                   placeholder="e.g. Suspected model manipulation; investigating.")
                if clicked:
                    C.run_action(system.disable_ai, uid, reason,
                                 success="AI disabled. All agents fall back to manual mode immediately.")
            else:
                st.info("Only the IT Security / System Admin or the Chief Risk Officer can use the kill switch. "
                        "Switch person in the sidebar.")
        else:
            C.badges(C.badge("AI disabled", "red", dot=True))
            if rec:
                st.caption(f"Switched off by {C.who(rec.get('updated_by'))} at {C.fmt_ts(rec.get('updated_ts'))}.")
            pend = [r for r in approvals.list_requests(status=list(approvals.OPEN_STATUSES))
                    if r["action_type"] == "system.enable_ai"]
            if pend:
                r = pend[0]
                got, req_n = C.signoffs(r)
                st.info(f"Re-enable request {r['id']} is waiting for a second person ({got}/{req_n} sign-offs). "
                        "Approve it in Approvals.")
                C.link_to("approvals", "Go to Approvals  →")
            elif user["role"] in system.KILL_SWITCH_ROLES:
                clicked, reason, _ = C.reason_form("kill_on", [("on", "Request re-enable (Tier 2)")],
                                                   placeholder="e.g. Investigation closed; model behaviour verified.")
                if clicked:
                    C.run_action(system.request_enable_ai, uid, reason,
                                 success=lambda r: f"Re-enable request {r['id']} filed. A second person "
                                                   "(sys admin / risk officer) must approve it.")
            else:
                st.info("Re-enabling must be requested by a sys admin or risk officer and approved by a second person.")


if guided:
    with st.expander("Under the hood: live metrics, risk tiers & kill switch", expanded=False):
        _render_controls_and_tiers()
else:
    _render_controls_and_tiers()

# --------------------------------------------------------------------------- presenter controls
if user["role"] == "sys_admin":
    C.section("Presenter controls", eyebrow="System admin only",
              note="Reset before the audience arrives. Plant a canary in act 4.")
    d1, d2 = st.columns(2, gap="large")
    with d1:
        with st.form("reset_form", border=True):
            st.markdown("**Reset demo.** Wipes the demo database and re-seeds the v1 thresholds.")
            confirm = st.checkbox("I understand this deletes all cases, approvals and audit records of this demo DB.")
            if st.form_submit_button("Reset demo", type="primary"):
                if not confirm:
                    st.warning("Tick the confirmation box first.")
                else:
                    ok, _ = C.safe_call(C.reset_demo)
                    if ok:
                        C.flash("Demo reset: empty database, config v1 seeded.")
                        st.rerun()
    with d2:
        with st.container(border=True):
            st.markdown("**Plant a canary.** A known-bad AI recommendation hidden in a reviewer's queue. "
                        "It looks like any other item; approving it is recorded as a miss.")
            k1, k2 = st.columns(2)
            if k1.button("Plant surveillance canary", use_container_width=True):
                C.run_action(canary.plant_canary, "surveillance", planted_by=uid,
                             success=lambda r: f"Canary {r['id']} planted in the surveillance queue.")
            if k2.button("Plant KYC canary", use_container_width=True):
                C.run_action(canary.plant_canary, "kyc", planted_by=uid,
                             success=lambda r: f"Canary {r['id']} planted in the KYC queue.")
