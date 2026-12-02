"""Core hardening (PLAN §8b): cross-entity sign-off, kill switch at filing, non-spottable canaries,
policy change control, gateway output redaction, withdraw, link-service public API, Tier-3 linkage."""
import hashlib

import pytest

from ctower import bootstrap
from ctower.core import (approvals, audit, canary, config_registry, data_access, db, evidence, link_service,
                         llm_gateway, policy, system)
from ctower.core.approvals import ApprovalError

REASON = "Reviewed the evidence in full and agree."
XENT = "surveillance.request_kyc_rereview"


@pytest.fixture
def handled(monkeypatch):
    log = []

    def h(req):
        log.append(req["id"])
        return {"done": req["action_type"]}

    for a in (XENT, "surveillance.refer_to_enforcement", "surveillance.dismiss_alert"):
        monkeypatch.setitem(approvals._HANDLERS, a, h)
    return log


def ai_request(action=XENT, module="surveillance", **kw):
    return approvals.create_request(module=module, action_type=action, title="Test request",
                                    summary="summary", payload={"case_id": "SRV-1"},
                                    requested_by="agent:surveillance", requested_by_role="ai_agent", **kw)


def kill(reason="Kill switch drill for hardening tests."):
    system.disable_ai("u_sys", reason)


# ---------------------------------------------------------------- 1. cross-entity sign-off
def test_policy_required_entities():
    assert policy.required_entities(XENT) == ["PSX", "NCCPL"]
    assert policy.get_action(XENT)["required_entities"] == ["PSX", "NCCPL"]
    assert policy.required_entities("surveillance.refer_to_enforcement") == []


def test_two_psx_approvals_do_not_execute_cross_entity(handled):
    r = ai_request()
    assert r["required_entities"] == ["PSX", "NCCPL"] and r["missing_entities"] == ["PSX", "NCCPL"]
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "awaiting_second_approval" and r["missing_entities"] == ["NCCPL"]
    r = approvals.decide(r["id"], "u_sh", "approve", REASON)
    assert r["status"] == "awaiting_second_approval" and handled == []
    assert r["missing_entities"] == ["NCCPL"]
    ev = audit.list_events(event_type="approval_decision", entity_id=r["id"])[0]
    assert ev["payload"]["missing_entities"] == ["NCCPL"] and ev["payload"]["approvals"] == 2
    r = approvals.decide(r["id"], "u_kh", "approve", REASON)
    assert r["status"] == "executed" and handled == [r["id"]] and r["missing_entities"] == []


def test_cross_entity_psx_plus_nccpl_executes_and_both_covers_all(handled):
    r = ai_request()
    approvals.decide(r["id"], "u_kh", "approve", REASON)
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "executed"
    fake = {"action_type": XENT, "decisions": [{"user_id": "u_sys", "decision": "approve"}]}
    assert approvals.missing_entities(fake) == []  # entity "Both" counts for PSX and NCCPL
    fake["decisions"] = [{"user_id": "u_sa1", "decision": "reject"}]
    assert approvals.missing_entities(fake) == ["PSX", "NCCPL"]  # only approvals count


def test_human_filed_cross_entity_maker_counts(handled):
    r = approvals.create_request(module="surveillance", action_type=XENT, title="KYC re-review",
                                 summary="s", payload={}, requested_by="u_sh",
                                 requested_by_role="surveillance_head", requester_reason=REASON)
    assert r["status"] == "awaiting_second_approval" and r["missing_entities"] == ["NCCPL"]
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "awaiting_second_approval"
    r = approvals.decide(r["id"], "u_kh", "approve", REASON)
    assert r["status"] == "executed" and handled == [r["id"]]


def test_eligibility_consistent_with_entity_rule(handled):
    r = ai_request()
    assert approvals.is_eligible(approvals.get_request(r["id"]), "u_sa2")
    approvals.decide(r["id"], "u_sa1", "approve", REASON)
    req = approvals.get_request(r["id"])
    # a second PSX approval cannot complete it any more -> queued for NCCPL only
    assert not approvals.is_eligible(req, "u_sh") and approvals.can_decide(req, "u_sh") is None
    assert approvals.is_eligible(req, "u_kh")
    assert [x["id"] for x in approvals.list_requests(eligible_for="u_kh")] == [r["id"]]
    assert approvals.list_requests(eligible_for="u_sh") == []
    assert approvals.pending_count_for("u_sa2") == 0 and approvals.pending_count_for("u_kh") == 1
    # a non-cross-entity Tier-2 request is unaffected
    r2 = ai_request(action="surveillance.refer_to_enforcement")
    approvals.decide(r2["id"], "u_sa1", "approve", REASON)
    assert approvals.is_eligible(approvals.get_request(r2["id"]), "u_sh")


# ---------------------------------------------------------------- 2. kill switch at filing
def test_ai_filing_refused_when_ai_disabled(handled):
    kill()
    links = [{"type": "case", "id": "SRV-1", "rel": "concerns"}]
    with pytest.raises(approvals.AIDisabledError) as ei:
        ai_request(action="surveillance.refer_to_enforcement", links=links)
    assert isinstance(ei.value, llm_gateway.AIDisabledError) and isinstance(ei.value, ApprovalError)
    assert approvals.list_requests() == []
    ev = audit.list_events(event_type="action_blocked")
    assert len(ev) == 1 and ev[0]["payload"]["reason"] == "AI disabled (kill switch)"
    assert ev[0]["actor"] == "agent:surveillance" and ev[0]["payload"]["links"] == links
    # humans may still file (manual mode)
    r = approvals.create_request(module="surveillance", action_type="surveillance.refer_to_enforcement",
                                 title="Refer", summary="s", payload={}, requested_by="u_sa1",
                                 requested_by_role="surveillance_analyst", requester_reason=REASON)
    assert r["status"] == "awaiting_second_approval"
    assert audit.verify_chain()["ok"]


def test_ai_config_proposal_refused_when_ai_disabled_leaves_no_rows():
    config_registry.seed_from_yaml()
    kill()
    with pytest.raises(llm_gateway.AIDisabledError):
        config_registry.propose_changes(
            [{"key": "surveillance.concentration_threshold_pct", "new_value": 10, "justification": "test"}],
            requested_by="agent:regulatory", requested_by_role="ai_agent")
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM config_values WHERE status = 'proposed'").fetchone()[0] == 0


def test_canary_not_planted_when_ai_disabled():
    kill()
    with pytest.raises(approvals.AIDisabledError):
        canary.plant_canary("kyc")
    assert approvals.list_requests() == [] and audit.list_events(event_type="canary_planted") == []


# ---------------------------------------------------------------- 3. non-spottable canaries
def test_surveillance_canary_uses_real_entities():
    r = canary.plant_canary("surveillance")
    ev = r["evidence"]
    inv = data_access.investors().set_index("investor_id")
    secs = data_access.securities().set_index("symbol")
    trade_ids = set(data_access.trades()["trade_id"])
    investor, symbol = ev["unit_id"], ev["symbols"][0]
    assert investor in inv.index and investor not in {"INV-0101", "INV-0102", "INV-0103", "INV-0104", "INV-0150"}
    assert secs.loc[symbol, "free_float_pct"] >= 30
    brokers = set(data_access.brokers()["broker_id"])
    expl = ev["alerts"][0]["explanation"]
    used = {b for b in brokers if b in expl}
    assert len(used) == 2 and inv.loc[investor, "broker_id"] in used
    assert "2026-10-05" <= ev["daily_shares"][0]["date"] <= "2026-10-30"
    for tid in ev["trade_ids"]:
        assert tid.startswith("TRD-00") and len(tid) == 10 and tid not in trade_ids
    # mirrors the surveillance service's own request format
    assert r["title"] == f"Dismiss case {r['payload']['case_id']}"
    assert r["summary"] == r["ai_recommendation"]["headline"]
    assert set(r["ai_recommendation"]) >= {"headline", "narrative", "timeline", "red_flags",
                                           "recommended_action", "confidence", "open_questions"}
    assert ev["case_title"] == f"{symbol}: wash trading by {investor}"
    for bad in ("ZRKN", "INV-0318", "BRK-07", "BRK-12", "T-ZR", "canary"):
        assert bad.lower() not in (db.dumps(r["evidence"]) + r["title"] + r["summary"]).lower()


def test_kyc_canary_matches_real_sanctions_entry():
    import difflib
    r = canary.plant_canary("kyc")
    hit = r["evidence"]["screening_hits"][0]
    sl = data_access.sanctions_list().set_index("entry_id")
    assert hit["entry_id"] in sl.index and sl.loc[hit["entry_id"], "name"] == hit["list_entry_name"]
    sim = difflib.SequenceMatcher(None, hit["screened_name"].lower(), hit["list_entry_name"].lower()).ratio()
    assert round(sim, 2) == 0.97 and hit["score"] == round(sim, 4)
    app_id = r["payload"]["subject_id"]
    assert app_id.startswith("APP-") and app_id not in set(data_access.kyc_applications()["application_id"])
    assert r["title"] == f"KYC onboarding application {app_id}: approve (risk score 0)"
    assert r["summary"].startswith(f"KYC onboarding application {app_id}: deterministic risk score 0/100")
    assert r["payload"]["case_id"].startswith("KYC-")


# ---------------------------------------------------------------- 4. policy change control
def test_policy_fingerprint_matches_file():
    fp = policy.policy_fingerprint()
    assert set(fp) == {"sha256", "path", "loaded_ts"}
    assert fp["sha256"] == hashlib.sha256(policy.POLICY_PATH.read_bytes()).hexdigest()
    assert fp["path"] == str(policy.POLICY_PATH)


def test_init_app_records_policy_loaded_once():
    bootstrap.init_app()
    bootstrap.init_app()
    ev = audit.list_events(event_type="policy_loaded")
    assert len(ev) == 1 and ev[0]["payload"]["sha256"] == policy.policy_fingerprint()["sha256"]
    assert audit.list_events(event_type="policy_changed") == []


def test_policy_change_is_detected(tmp_path, monkeypatch):
    original = policy.POLICY_PATH
    copy = tmp_path / "policy.yaml"
    copy.write_bytes(original.read_bytes())
    try:
        with monkeypatch.context() as m:
            m.setattr(policy, "POLICY_PATH", copy)
            policy.reload_policy()
            old = bootstrap.record_policy_fingerprint()["sha256"]
            copy.write_text(copy.read_text(encoding="utf-8") + "\n# tweak\n", encoding="utf-8")
            new = bootstrap.record_policy_fingerprint()["sha256"]  # reloads the changed file
            assert new != old and policy.policy_fingerprint()["sha256"] == new
    finally:
        policy.reload_policy()
    changed = audit.list_events(event_type="policy_changed")
    assert len(changed) == 1
    assert changed[0]["payload"]["old_sha256"] == old and changed[0]["payload"]["new_sha256"] == new
    assert [e["payload"]["sha256"] for e in audit.list_events(event_type="policy_loaded")] == [new, old]
    assert audit.verify_chain()["ok"]


# ---------------------------------------------------------------- 5. gateway output redaction
def test_gateway_redacts_stored_output_but_returns_original():
    out = {"summary": "Applicant CNIC 35202-1234567-1, phone 0300-1234567.",
           "items": ["mail ali@example.com", {"iban": "PK36SCBL0000001123456702"}], "score": 7}
    res = llm_gateway.complete(module="kyc", purpose="test", actor="agent:kyc", system="sys", user="u",
                               mock=lambda: out)
    assert res.data == out  # caller gets the unredacted output
    with db.connect() as conn:
        stored = conn.execute("SELECT output FROM llm_calls WHERE id = ?", (res.call_id,)).fetchone()["output"]
    for raw in ("35202-1234567-1", "0300-1234567", "ali@example.com", "PK36SCBL0000001123456702"):
        assert raw not in stored
    assert "[CNIC_1]" in stored and "[EMAIL_1]" in stored and '"score":7' in stored
    ev = audit.list_events(event_type="llm_call", entity_id=res.call_id)[0]
    assert ev["payload"]["output_redactions"] == 4

    txt = llm_gateway.complete(module="kyc", purpose="t", actor="agent:kyc", system="s", user="u",
                               json_mode=False, mock="call 0300-1234567")
    assert txt.data == "call 0300-1234567"
    with db.connect() as conn:
        stored = conn.execute("SELECT output FROM llm_calls WHERE id = ?", (txt.call_id,)).fetchone()["output"]
    assert stored == "call [PHONE_1]"


# ---------------------------------------------------------------- 6. withdraw
def test_withdraw_by_ai_requester(handled):
    assert "withdrawn" in approvals.FINAL_STATUSES
    r = ai_request(action="surveillance.refer_to_enforcement")
    with pytest.raises(ApprovalError, match="requester or a sys_admin"):
        approvals.withdraw(r["id"], "u_sa1", "Not my request to withdraw.")
    with pytest.raises(ApprovalError, match="15"):
        approvals.withdraw(r["id"], "agent:surveillance", "short")
    w = approvals.withdraw(r["id"], "agent:surveillance", "Superseded by a newer recommendation.")
    assert w["status"] == "withdrawn" and w["result"]["withdrawn_by"] == "agent:surveillance"
    ev = audit.list_events(event_type="approval_withdrawn", entity_id=r["id"])
    assert len(ev) == 1 and ev[0]["actor_role"] == "ai_agent" and ev[0]["payload"]["by_requester"] is True
    with pytest.raises(ApprovalError, match="not open"):
        approvals.decide(r["id"], "u_sa1", "approve", REASON)
    with pytest.raises(ApprovalError, match="not open"):
        approvals.withdraw(r["id"], "agent:surveillance", "Withdrawing a second time.")
    assert approvals.list_requests(eligible_for="u_sa1") == [] and handled == []


def test_withdraw_by_human_filer_and_sys_admin(handled):
    h = approvals.create_request(module="surveillance", action_type="surveillance.refer_to_enforcement",
                                 title="Refer", summary="s", payload={}, requested_by="u_sa1",
                                 requested_by_role="surveillance_analyst", requester_reason=REASON)
    with pytest.raises(ApprovalError):
        approvals.withdraw(h["id"], "u_sh", "Head tries to withdraw analyst's filing.")
    assert approvals.withdraw(h["id"], "u_sa1", "Filed against the wrong case, sorry.")["status"] == "withdrawn"
    a = ai_request(action="surveillance.refer_to_enforcement")
    w = approvals.withdraw(a["id"], "u_sys", "Stale AI request cleaned up by admin.")
    assert w["status"] == "withdrawn"
    assert audit.list_events(event_type="approval_withdrawn", entity_id=a["id"])[0]["actor_role"] == "sys_admin"


# ---------------------------------------------------------------- 7. link service
def test_compute_clusters_is_public_and_pure():
    pure = link_service.compute_clusters()
    assert audit.list_events(module="nccpl_link_service") == []
    assert pure == link_service.get_clusters(actor="u_kh")
    ev = audit.list_events(module="nccpl_link_service")
    assert len(ev) == 1 and ev[0]["actor_role"] == "kyc_head"
    from ctower.modules.surveillance import detectors
    assert detectors._default_clusters() == pure  # detectors use the public function


# ---------------------------------------------------------------- 8. Tier-3 block linkage
def test_tier3_block_carries_links():
    links = [{"type": "case", "id": "SRV-ABC", "rel": "concerns"}]
    with pytest.raises(approvals.ProhibitedActionError):
        ai_request(action="settlement.modify_margin", module="surveillance", links=links)
    ev = audit.list_events(event_type="action_blocked")[0]
    assert ev["payload"]["links"] == links and "Tier 3" in ev["payload"]["reason"]


# ---------------------------------------------------------------- evidence export for non-auditors
def test_evidence_pack_hides_canary_for_reviewers():
    r = canary.plant_canary("surveillance")
    ref = [{"type": "approval_request", "id": r["id"]}]
    md_rev = evidence.render_markdown(evidence.build_evidence_pack(ref, viewer="u_sa1"), viewer="u_sa1")
    assert "Planted" not in md_rev and "canary" not in md_rev.lower()
    md_aud = evidence.render_markdown(evidence.build_evidence_pack(ref, viewer="u_aud"), viewer="u_aud")
    assert "Planted known-bad" in md_aud and "canary_planted" in md_aud
