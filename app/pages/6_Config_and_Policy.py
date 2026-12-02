"""Config & Policy: governed thresholds with version history, risk tiers, action rules, users and roles."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402
from ctower.core import approvals, canary, config_registry, policy, system, users  # noqa: E402

user = C.page_setup("Thresholds are data, not code. Changing one takes two people.",
                    "A threshold decides who gets watched, so it lives in a versioned registry and every change is a "
                    "Tier-2 decision. The policy below is exactly what the governance core enforces.",
                    eyebrow="Controls · Config & policy", tab_title="Config & policy")
uid = user["id"]

tab_cfg, tab_hist, tab_pol, tab_users = C.tabs(["Active config", "Version history", "Policy & tiers",
                                                 "Users & roles"], "cfg_tabs")

with tab_cfg:
    active = config_registry.get_all_active()
    C.table([{"key": k, "value": v["value"], "version": f"v{v['version']}",
              "changed?": C.chip("updated", "green") if v["version"] > 1 else "", "description": v.get("description"),
              "source procedure": v.get("source_ref")} for k, v in active.items()])
    st.caption("Every surveillance case and KYC score records the config versions it was computed under.")

with tab_hist:
    hist = config_registry.history()
    keys = sorted({h["key"] for h in hist})
    ksel = st.multiselect("Keys", keys)
    C.table([{"key": h["key"], "version": f"v{h['version']}", "value": h.get("value"),
              "status": C.status_chip(h["status"]), "proposed by": C.who(h.get("proposed_by")),
              "approval request": h.get("approval_request_id") or "", "source": h.get("source_ref"),
              "created": C.fmt_ts(h.get("created_ts")), "activated": C.fmt_ts(h.get("activated_ts"))}
             for h in hist if not ksel or h["key"] in ksel], height=420)

with tab_pol:
    pol = policy.load_policy()
    fp_fn = getattr(policy, "policy_fingerprint", None)
    if fp_fn is not None:
        ok, fp = C.safe_call(fp_fn)
        if ok and fp:
            st.markdown("**Policy fingerprint (SHA-256 of the enforced config/policy.yaml)** — recorded in the "
                        "audit log at start-up (`policy_loaded` / `policy_changed`), so any edit to the rules is visible:")
            if isinstance(fp, dict):
                C.code_block(fp.get("sha256") or str(fp), language=None)
                st.caption(f"File: {fp.get('path', '')} · loaded {C.fmt_ts(fp.get('loaded_ts'))}")
            else:
                C.code_block(str(fp), language=None)
    else:
        st.caption("Policy fingerprinting not available in this build.")

    C.section("Risk tiers")
    C.table([{"tier": t, "name": v.get("name"), "human sign-offs": "blocked" if v.get("signoffs") is None
              else v.get("signoffs"), "meaning": v.get("description")} for t, v in sorted(pol["tiers"].items())])

    C.section("Actions → tier → who may approve")
    raw_actions = pol.get("actions") or {}
    rows = []
    for a, spec in policy.list_actions().items():
        extra = raw_actions.get(a) or {}
        rows.append({"action": a, "tier": spec["tier"], "description": spec["description"],
                     "approver roles": ", ".join(C.role_label(r) for r in spec["approver_roles"]) or "— (prohibited)",
                     "required entities": " + ".join(spec.get("required_entities") or extra.get("required_entities") or [])})
    C.table(rows)

    p1, p2, p3 = st.columns(3)
    p1.metric("Minimum reason length", f"{policy.min_reason_length()} chars")
    p2.metric("Kill switch roles", ", ".join(sorted(system.KILL_SWITCH_ROLES)))
    p3.metric("Canary-visible roles", ", ".join(policy.canary_visible_roles()))

    if C.can_see_canaries(uid):
        C.section("Canary checks", eyebrow="Auditor and IT security only")
        s = canary.canary_stats()
        k = st.columns(4)
        k[0].metric("Planted", s["planted"])
        k[1].metric("Caught (rejected)", s["passed"])
        k[2].metric("Missed (approved)", s["failed"])
        k[3].metric("Pending", s["pending"])
        canaries = [r for r in approvals.list_requests() if r.get("is_canary")]
        C.table([{"id": r["id"], "title": r["title"], "status": C.status_chip(r["status"], uid),
                  "decided by": ", ".join(users.display_name(d["user_id"]) for d in r.get("decisions") or []),
                  "note": r.get("canary_note")} for r in canaries], empty="No canaries planted yet.")

with tab_users:
    C.section("People", eyebrow="Demo identities", note="Production: SSO + MFA + directory-based roles.")
    C.table([{"id": u["id"], "name": u["name"], "title": u["title"], "entity": u["entity"],
              "role": C.role_label(u["role"])} for u in users.list_users()])
    C.section("AI agents", note="Can analyse and file requests. Can never approve.")
    C.table([{"id": i, "name": a["name"], "entity": a["entity"], "role": a["role"], "note": a["title"]}
             for i, a in users.AGENT_USERS.items()])
