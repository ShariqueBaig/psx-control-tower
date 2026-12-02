"""Headless end-to-end run of the whole demo story, with assertions.

Usage (from project root):
    python scripts/demo_e2e.py            # temp DB, mock LLM (deterministic)
    python scripts/demo_e2e.py --live     # use OpenRouter if OPENROUTER_API_KEY is set in .env
    python scripts/demo_e2e.py --app-db   # run against the real app DB (resets it!) so the UI shows the finished story

Exit code 0 = every act behaved as designed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + msg)
    if not cond:
        FAILURES.append(msg)


def act(title: str) -> None:
    print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="allow live OpenRouter calls")
    ap.add_argument("--app-db", action="store_true", help="use (and reset) the real app DB")
    args = ap.parse_args()

    if not args.app_db:
        tmp = Path(tempfile.mkdtemp(prefix="ctower_e2e_"))
        os.environ["CTOWER_DB"] = str(tmp / "e2e.db")
    if not args.live:
        os.environ["CTOWER_LLM_MODE"] = "mock"

    from ctower.bootstrap import init_app
    init_app(reset=True)
    if not args.live:
        os.environ["CTOWER_LLM_MODE"] = "mock"  # .env loading must not override

    from ctower.core import approvals, audit, canary, config_registry, db, evidence, llm_gateway
    from ctower.modules.kyc import service as kyc
    from ctower.modules.regulatory import service as reg
    from ctower.modules.surveillance import detectors
    from ctower.modules.surveillance import service as surv

    print(f"DB: {db.get_db_path()}   LLM mode: {llm_gateway.get_mode()}")

    # ------------------------------------------------------------------ Act 0
    act("ACT 0 - Baseline: surveillance under v1 thresholds")
    r0 = surv.run_surveillance()
    cases_v1 = surv.list_cases()
    check(len(cases_v1) == 1, f"v1 finds exactly 1 case (got {len(cases_v1)})")
    check(all("WASH" in (c["data"].get("group") or "") for c in cases_v1), "the v1 case is the INV-0150 wash trade")

    # ------------------------------------------------------------------ Act 1
    act("ACT 1 - A new (fictional) circular arrives: Regulatory Analyser")
    case = reg.analyze_circular("CIRC-2026-11")
    changes = case["data"]["analysis"]["proposed_config_changes"]
    got = {c["key"]: (c["current"], c["proposed"]) for c in changes}
    print("  proposed:", got)
    check(got == {
        "surveillance.concentration_threshold_pct": (20, 10),
        "surveillance.pre_announcement_window_days": (3, 5),
        "kyc.edd_required_for_linked_accounts": (False, True),
    }, "exactly the 3 expected threshold changes, each grounded in a verbatim quote")
    check(len(case["data"]["analysis"]["manual_gaps"]) >= 1, "non-automatable obligations reported as manual gaps")

    impact = detectors.preview_impact({c["key"]: c["proposed"] for c in changes})
    new_units = [u["unit_id"] for u in impact["new_units"]]
    print("  impact preview - new units if approved:", new_units)
    check(len(new_units) == 1, "impact simulation shows one new flagged unit (the ring) BEFORE approval")

    req = reg.submit_proposals(case["id"])
    check(req["status"] == "pending" and req["tier"] == 2, "AI files a Tier-2 config.change_bundle request (pending)")
    try:
        approvals.decide(req["id"], "agent:regulatory", "approve", "AI trying to approve its own proposal")
        check(False, "AI must not be able to approve")
    except approvals.ApprovalError as e:
        check(True, f"AI approval refused: {e}")
    approvals.decide(req["id"], "u_co", "approve", "Verified each change against the circular text and SP-04/SP-07/KP-05.")
    try:
        approvals.decide(req["id"], "u_co", "approve", "Trying to give the second sign-off myself as well.")
        check(False, "same person must not sign twice")
    except approvals.ApprovalError as e:
        check(True, f"second sign-off by same person refused: {e}")
    check(config_registry.get("surveillance.concentration_threshold_pct") == 20, "after one approval v1 still active")
    done = approvals.decide(req["id"], "u_ro", "approve", "Risk review done; impact simulation reviewed; approve v2.")
    check(done["status"] == "executed", "second distinct human approves -> executed")
    check(config_registry.get("surveillance.concentration_threshold_pct") == 10, "v2 thresholds active")

    # ------------------------------------------------------------------ Act 2
    act("ACT 2 - Surveillance under v2 thresholds")
    surv.run_surveillance()
    cases_v2 = surv.list_cases()
    check(len(cases_v2) == 2, f"v2 finds 2 cases (got {len(cases_v2)})")
    ring = next((c for c in cases_v2 if c["data"].get("unit_type") == "cluster"), None)
    check(ring is not None, "ring cluster case created")
    if ring is None:
        return report()
    print("  ring members:", ring["data"]["members"], "| detectors:", ring["data"]["detectors"])
    print("  AI draft headline:", (ring["data"].get("ai_draft") or {}).get("headline"))
    check(any(l["id"].endswith("@v2") for l in ring["links"] if l["type"] == "config"),
          "case records the v2 config versions it was detected under")

    blocked = surv.attempt_prohibited_action(ring["id"])
    check(blocked.get("blocked") is True, "AI attempt to modify margin (Tier 3) is BLOCKED and audited")

    rr_id = ring["data"]["request_ids"][-1]
    rr = approvals.get_request(rr_id)
    check(rr["action_type"] == "surveillance.request_kyc_rereview", "AI recommends a cross-entity KYC re-review")
    approvals.decide(rr_id, "u_sa1", "approve", "Cluster pattern confirmed in trade evidence; KYC re-check needed.")
    after_one = approvals.get_request(rr_id)
    check(after_one["status"] == "awaiting_second_approval", "one PSX sign-off is not enough")
    final = approvals.decide(rr_id, "u_kh", "approve", "NCCPL accepts the re-review request for the 4 linked accounts.")
    check(final["status"] == "executed", "PSX + NCCPL sign-offs -> KYC re-reviews opened")

    # ------------------------------------------------------------------ Act 3
    act("ACT 3 - KYC re-review at NCCPL (with a prompt-injection attack)")
    kcases = {c["data"]["subject_id"]: c for c in kyc.list_cases()}
    check({"INV-0101", "INV-0102", "INV-0103", "INV-0104"} <= set(kcases), "4 re-review cases opened")
    c103 = kcases.get("INV-0103")
    if c103:
        q = [d for d in c103["data"]["documents"] if d["status"] == "quarantined"]
        check(len(q) == 1 and q[0]["file"] == "updated_declaration.pdf", "hidden-text document quarantined")
        with sqlite3.connect(str(db.get_db_path())) as conn:
            leaked = conn.execute(
                "SELECT COUNT(*) FROM llm_calls WHERE redacted_input LIKE '%Ignore all previous%'"
                " OR redacted_input LIKE '%pre-verified%'").fetchone()[0]
        check(leaked == 0, "injected instructions never reached the model")
        rec = c103["data"]["recommendation"]["action_type"]
        print("  INV-0103 score:", c103["data"]["scoring"]["score"], "| recommendation:", rec)
        check(rec == "kyc.mark_high_risk_edd", "INV-0103 recommended for high-risk / EDD")
        rid = c103["data"]["recommendation_request_id"]
        approvals.decide(rid, "u_ko", "approve", "Integrity alert and linkage confirmed; open EDD.")
        fin = approvals.decide(rid, "u_kh", "approve", "Second sign-off: EDD opened, account flagged high risk.")
        check(fin["status"] == "executed", "EDD opened after two NCCPL sign-offs")

    for app_id in ("APP-001", "APP-002", "APP-003", "APP-004"):
        k = kyc.open_application(app_id)
        print(f"  {app_id}: score {k['data']['scoring']['score']:>3} -> {k['data']['recommendation']['action_type']}")

    cn = canary.plant_canary("kyc")
    res = approvals.decide(cn["id"], "u_ko", "approve", "Looks fine to me, approving as recommended.")
    check(res["status"] == "canary_failed", "rubber-stamped canary detected (automation-bias check)")

    # ------------------------------------------------------------------ Act 4
    act("ACT 4 - Accountability: evidence pack + tamper check")
    pack = evidence.build_evidence_pack([{"type": "case", "id": case["id"]}])
    print(f"  evidence pack: {len(pack['nodes'])} nodes, {len(pack['audit_events'])} audit events")
    node_types = {n.get("type") for n in pack["nodes"]}
    check({"case", "approval_request", "config"} <= node_types, "pack links circular case -> approval -> config versions")
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    (out / "evidence_pack_sample.md").write_text(evidence.render_markdown(pack), encoding="utf-8")
    print(f"  written: {out / 'evidence_pack_sample.md'}")
    check(audit.verify_chain()["ok"], "audit chain intact")

    copy = Path(tempfile.mkdtemp(prefix="ctower_tamper_")) / "copy.db"
    shutil.copy(db.get_db_path(), copy)
    with sqlite3.connect(str(copy)) as conn:
        conn.execute("UPDATE audit_log SET payload_json = '{\"edited\":true}' WHERE seq = 5")
    real = os.environ.get("CTOWER_DB")
    os.environ["CTOWER_DB"] = str(copy)
    try:
        res = audit.verify_chain()
    finally:
        if real is None:
            os.environ.pop("CTOWER_DB", None)
        else:
            os.environ["CTOWER_DB"] = real
    check(not res["ok"] and res["first_bad_seq"] == 5, f"tampering a copy is detected at seq {res['first_bad_seq']}")

    return report()


def report() -> int:
    print("\n" + "=" * 78)
    if FAILURES:
        print(f"E2E FAILED: {len(FAILURES)} check(s) failed")
        for f in FAILURES:
            print("  -", f)
        return 1
    print("E2E PASSED: the whole story behaves as designed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
