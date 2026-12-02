"""Audit & Evidence: hash-chain verification, audit log, LLM call log, tamper demo, evidence packs."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402
from ctower.core import approvals, audit, db, evidence, llm_gateway  # noqa: E402

user = C.page_setup("Change one record and the chain breaks at that record.",
                    "Every event is chained with SHA-256 to the one before it. Verification re-computes the whole "
                    "chain, and an evidence pack follows every link from circular to final decision.",
                    eyebrow="Controls · Audit & evidence", tab_title="Audit & evidence")
uid = user["id"]
AUDITORS = {"auditor", "sys_admin"}
TAMPER = "audit_tamper_result"
PACK = "audit_pack"

# --------------------------------------------------------------------------- chain
c1, c2 = st.columns([2, 3])
with c1:
    C.section("Audit chain", eyebrow="Verified on every page load")
    res = audit.verify_chain()
    if res["ok"]:
        st.success(f"✓ Chain intact — {res['checked']} records verified (SHA-256, genesis → latest).")
    else:
        st.error(f"✗ Chain BROKEN at seq {res['first_bad_seq']}: {res['reason']} ({res['checked']} checked).")
    if st.button("Re-verify now", use_container_width=True):
        st.rerun()
with c2:
    C.section("Tamper test", eyebrow="Runs on a copy, never the real database")
    if user["role"] not in AUDITORS:
        st.info("Available to the Internal Auditor and the System Admin. Switch role in the sidebar.")
    else:
        st.caption("Copies the database to a temporary file, edits ONE audit record in the copy, and runs the same "
                   "verification on it. The real database is never touched.")
        if st.button("Run tamper test on a copy", type="primary", use_container_width=True):
            real = db.get_db_path()
            tmpdir = tempfile.mkdtemp(prefix="ctower_tamper_")
            copy_path = Path(tmpdir) / "tamper_copy.db"
            old_env = os.environ.get("CTOWER_DB")
            out: dict = {}
            try:
                src = sqlite3.connect(str(real))
                dst = sqlite3.connect(str(copy_path))
                try:
                    src.backup(dst)
                finally:
                    src.close()
                    dst.close()
                os.environ["CTOWER_DB"] = str(copy_path)
                before = audit.verify_chain()
                with db.connect() as conn:
                    row = (conn.execute("SELECT seq, event_type, payload_json FROM audit_log "
                                        "WHERE event_type = 'approval_decision' ORDER BY seq DESC LIMIT 1").fetchone()
                           or conn.execute("SELECT seq, event_type, payload_json FROM audit_log "
                                           "ORDER BY seq LIMIT 1 OFFSET (SELECT COUNT(*)/2 FROM audit_log)").fetchone())
                    if row is None:
                        raise ValueError("The audit log is empty — do something first.")
                    payload = db.loads(row["payload_json"]) or {}
                    old = dict(payload)
                    if "decision" in payload:
                        payload["decision"] = "reject" if payload["decision"] == "approve" else "approve"
                        payload["reason"] = "(edited by an insider after the fact)"
                        change = f"decision {old.get('decision')} → {payload['decision']}, reason rewritten"
                    else:
                        payload["tampered"] = True
                        change = "added field tampered=true"
                    conn.execute("UPDATE audit_log SET payload_json = ? WHERE seq = ?",
                                 (db.dumps(payload), row["seq"]))
                after = audit.verify_chain()
                out = {"seq": row["seq"], "event_type": row["event_type"], "change": change, "before": before,
                       "after": after, "old": old, "new": payload}
            except Exception as exc:  # noqa: BLE001
                out = {"error": f"{type(exc).__name__}: {exc}"}
            finally:
                if old_env is None:
                    os.environ.pop("CTOWER_DB", None)
                else:
                    os.environ["CTOWER_DB"] = old_env
                shutil.rmtree(tmpdir, ignore_errors=True)
            out["real_after"] = audit.verify_chain()
            st.session_state[TAMPER] = out
        t = st.session_state.get(TAMPER)
        if t:
            if t.get("error"):
                st.error(f"Tamper demo could not run: {t['error']}")
            else:
                st.markdown(f"Edited **seq {t['seq']}** (`{t['event_type']}`) in the copy: "
                            f"{C.md_escape(t['change'])}.")
                C.figures([
                    {"label": "Copy before edit", "value": "✓ intact" if t["before"]["ok"] else "✗ broken",
                     "tone": "green" if t["before"]["ok"] else "red"},
                    {"label": "Copy after edit", "value": "✓ intact" if t["after"]["ok"]
                     else f"✗ seq {t['after']['first_bad_seq']}", "tone": "green" if t["after"]["ok"] else "red",
                     "note": "first record that no longer matches its hash"},
                    {"label": "Real database", "value": "✓ intact" if t["real_after"]["ok"] else "✗ broken",
                     "tone": "green" if t["real_after"]["ok"] else "red", "note": "never touched"},
                ], compact=True)
                if not t["after"]["ok"]:
                    st.error(f"Detected: {t['after']['reason']} — first bad record seq {t['after']['first_bad_seq']}.")
                jc1, jc2 = st.columns(2)
                jc1.caption("Original payload")
                jc1.json(t["old"], expanded=False)
                jc2.caption("Edited payload")
                jc2.json(t["new"], expanded=False)

st.write("")
tab_log, tab_llm, tab_pack = C.tabs(["Audit log", "Model calls", "Evidence pack"], "aud_tabs")

# --------------------------------------------------------------------------- audit log
with tab_log:
    events = C.visible_events(audit.list_events(limit=5000), uid)
    f1, f2, f3, f4 = st.columns(4)
    mods = f1.multiselect("Module", sorted({e["module"] for e in events}))
    types = f2.multiselect("Event type", sorted({e["event_type"] for e in events}))
    actors = f3.multiselect("Actor", sorted({e["actor"] for e in events}), format_func=C.who)
    q = f4.text_input("Entity id contains")
    rows = [e for e in events
            if (not mods or e["module"] in mods) and (not types or e["event_type"] in types)
            and (not actors or e["actor"] in actors) and (not q or q.lower() in str(e.get("entity_id") or "").lower())]
    C.table([{"seq": e["seq"], "time": C.fmt_ts(e["ts"]), "who": C.who(e["actor"]), "role": e["actor_role"],
              "module": e["module"], "event": e["event_type"],
              "entity": f"{e.get('entity_type') or ''}:{e.get('entity_id') or ''}",
              "payload": json.dumps(e.get("payload"), default=str, ensure_ascii=False)[:160],
              "hash": e["hash"][:12] + "…"} for e in rows], height=420)
    st.caption(f"{len(rows)} event(s), newest first.")
    if rows:
        seq = st.selectbox("Inspect event (full JSON payload)", [e["seq"] for e in rows[:500]],
                           format_func=lambda s: next(f"#{e['seq']} · {e['event_type']} · {e.get('entity_id') or ''}"
                                                      for e in rows if e["seq"] == s))
        e = next(x for x in rows if x["seq"] == seq)
        st.json({"seq": e["seq"], "ts": e["ts"], "actor": e["actor"], "actor_role": e["actor_role"],
                 "module": e["module"], "event_type": e["event_type"], "entity_type": e.get("entity_type"),
                 "entity_id": e.get("entity_id"), "payload": e.get("payload"), "prev_hash": e["prev_hash"],
                 "hash": e["hash"]}, expanded=True)

# --------------------------------------------------------------------------- llm calls
with tab_llm:
    st.caption("Every model call goes through one gateway: kill-switch check → injection guard → spotlighting → "
               "PII redaction → model → log. Only redacted input is stored.")
    calls = llm_gateway.list_calls(limit=300)
    C.table([{"time": C.fmt_ts(c["ts"]), "id": c["id"], "module": c["module"], "purpose": c["purpose"],
              "actor": c["actor"], "mode": c["mode"], "model": c.get("model"), "PII redactions": c.get("redactions"),
              "latency ms": c.get("latency_ms"), "error": c.get("error")} for c in calls],
            empty="No model calls yet.", height=320)
    if calls:
        cid = st.selectbox("Inspect call", [c["id"] for c in calls],
                           format_func=lambda i: next(f"{c['id']} · {c['module']} · {c['purpose']} · {c['mode']}"
                                                      for c in calls if c["id"] == i))
        c = next(x for x in calls if x["id"] == cid)
        a, b = st.columns(2)
        with a:
            st.markdown("**Redacted input sent to the model**")
            C.code_block(c.get("redacted_input"), language=None)
        with b:
            C.badges(C.ai_tag("model output · advisory"))
            C.code_block(c.get("output"), language="json")


# --------------------------------------------------------------------------- evidence pack
def strip_canaries(pack: dict) -> dict:
    """For viewers who may not see canaries: mask canary markers and drop canary_* audit events.
    Canary nodes are kept (masked) so a pack rooted on one does not reveal it by being empty."""
    p = copy.deepcopy(pack)
    for n in p.get("nodes", []):
        rec = n.get("record")
        if n.get("type") == "approval_request" and isinstance(rec, dict):
            masked = C.mask_status(rec.get("status"), uid)
            if masked != rec.get("status"):
                n["summary"] = (n.get("summary") or "").replace(f"[{rec.get('status')}]", f"[{masked}]")
                n["status"] = masked
            rec.pop("is_canary", None)
            rec.pop("canary_note", None)
            rec["status"] = masked
    p["audit_events"] = [e for e in p.get("audit_events", []) if e.get("event_type") not in C.CANARY_EVENTS]
    return p


def _build_pack(typ: str, rid: str) -> dict:
    try:
        return evidence.build_evidence_pack([{"type": typ, "id": rid}], viewer=uid)
    except TypeError:  # older core without viewer=
        return evidence.build_evidence_pack([{"type": typ, "id": rid}])


def _render_pack(pack: dict) -> str:
    try:
        return evidence.render_markdown(pack, viewer=uid)
    except TypeError:
        return evidence.render_markdown(pack)


with tab_pack:
    st.caption("Pick any case or approval request. The pack follows every link (case ↔ request ↔ config version ↔ "
               "circular/document), collects all human decisions and audit events, and verifies the chain.")
    from ctower.modules.kyc import service as kyc
    from ctower.modules.regulatory import service as reg
    from ctower.modules.surveillance import service as srv

    options: list[tuple[str, str, str]] = []
    for c in srv.list_cases()[::-1]:
        options.append(("case", c["id"], f"Surveillance · {c['id']} — {c['title']}"))
    for c in kyc.list_cases():
        options.append(("case", c["id"], f"KYC · {c['id']} — {c['title']}"))
    for c in reg.list_cases():
        options.append(("case", c["id"], f"Regulatory · {c['id']} — {c['title']}"))
    for r in approvals.list_requests():
        options.append(("approval_request", r["id"], f"Request · {r['id']} — {r['title']}"))
    if not options:
        st.info("Nothing to pack yet — run the story first.")
    else:
        i = st.selectbox("Root item", range(len(options)), format_func=lambda k: options[k][2])
        if st.button("Build evidence pack", type="primary"):
            typ, rid, _ = options[i]
            ok, pack = C.safe_call(_build_pack, typ, rid)
            if ok:
                if not C.can_see_canaries(uid):
                    pack = strip_canaries(pack)
                ok2, md = C.safe_call(_render_pack, pack)
                if ok2:
                    st.session_state[PACK] = {"root": rid, "md": md, "nodes": len(pack.get("nodes", [])),
                                              "events": len(pack.get("audit_events", [])),
                                              "chain": pack.get("chain_verification") or {}, "viewer": uid}
                    st.session_state["evidence_built"] = True
                    st.rerun()
        pk = st.session_state.get(PACK)
        if pk and pk.get("viewer") == uid:
            C.figures([
                {"label": "Linked items", "value": pk["nodes"], "note": "followed through every link"},
                {"label": "Audit events", "value": pk["events"]},
                {"label": "Chain", "value": "✓ verified" if pk["chain"].get("ok") else "✗ broken",
                 "tone": "green" if pk["chain"].get("ok") else "red"},
            ])
            st.download_button("Download evidence pack (.md)", pk["md"].encode("utf-8"),
                               file_name=f"evidence_pack_{pk['root']}.md", mime="text/markdown")
            if not C.can_see_canaries(uid):
                st.caption("Pack prepared for your role: control-test (canary) records are visible only to the "
                           "auditor and the system admin.")
            with st.container(height=600, border=True):
                st.markdown(pk["md"])
        elif pk:
            st.caption("Rebuild the pack for the current role.")
