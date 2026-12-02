import pytest

from ctower.core import approvals, audit
from ctower.core.approvals import ApprovalError, ProhibitedActionError

REASON = "Reviewed the evidence in full and agree."


@pytest.fixture
def calls(monkeypatch):
    """Dummy handlers for module action types (restored after each test)."""
    log = {"exec": [], "reject": []}

    def h(req):
        log["exec"].append(req["id"])
        return {"done": req["action_type"]}

    def rh(req):
        log["reject"].append(req["id"])
        return {"undone": True}

    for a in ("surveillance.dismiss_alert", "surveillance.refer_to_enforcement", "kyc.approve_application",
              "kyc.mark_high_risk_edd"):
        monkeypatch.setitem(approvals._HANDLERS, a, h)
        monkeypatch.setitem(approvals._REJECT_HANDLERS, a, rh)
    return log


def ai_request(action="surveillance.refer_to_enforcement", module="surveillance", **kw):
    return approvals.create_request(module=module, action_type=action, title="Test request",
                                    summary="summary", payload={"case_id": "SRV-1"},
                                    requested_by="agent:surveillance", requested_by_role="ai_agent", **kw)


def events(event_type, rid=None):
    return audit.list_events(event_type=event_type, entity_id=rid)


def test_unknown_action_rejected():
    with pytest.raises(ValueError):
        ai_request(action="nope.nothing")


def test_tier3_blocked_and_audited():
    with pytest.raises(ProhibitedActionError):
        ai_request(action="settlement.release_funds", module="settlement")
    ev = events("action_blocked")
    assert len(ev) == 1
    p = ev[0]["payload"]
    assert p["action_type"] == "settlement.release_funds" and p["requester"] == "agent:surveillance"
    assert "Tier 3" in p["reason"]
    assert approvals.list_requests() == []
    # humans are blocked too
    with pytest.raises(ProhibitedActionError):
        approvals.create_request(module="settlement", action_type="settlement.modify_margin", title="t",
                                 summary="s", payload={}, requested_by="u_ro", requested_by_role="risk_officer",
                                 requester_reason=REASON)
    assert audit.verify_chain()["ok"]


def test_ai_request_pending_and_audited(calls):
    r = ai_request()
    assert r["status"] == "pending" and r["tier"] == 2 and r["decisions"] == []
    assert r["id"].startswith("APR-")
    ev = events("approval_requested", r["id"])
    assert ev and ev[0]["entity_type"] == "approval_request"


def test_ai_cannot_decide(calls):
    r = ai_request()
    with pytest.raises(ApprovalError, match="AI"):
        approvals.decide(r["id"], "agent:kyc", "approve", REASON)


def test_tier2_needs_two_distinct_humans(calls):
    r = ai_request()
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "awaiting_second_approval" and calls["exec"] == []
    with pytest.raises(ApprovalError, match="already"):
        approvals.decide(r["id"], "u_sa1", "approve", REASON)
    r = approvals.decide(r["id"], "u_sh", "approve", REASON)
    assert r["status"] == "executed"
    assert r["result"] == {"done": "surveillance.refer_to_enforcement"}
    assert calls["exec"] == [r["id"]]
    assert len(r["decisions"]) == 2
    assert len(events("approval_decision", r["id"])) == 2
    assert len(events("approval_executed", r["id"])) == 1
    with pytest.raises(ApprovalError, match="not open"):
        approvals.decide(r["id"], "u_sa2", "approve", REASON)


def test_wrong_role_rejected(calls):
    r = ai_request()
    with pytest.raises(ApprovalError, match="not allowed"):
        approvals.decide(r["id"], "u_ko", "approve", REASON)
    with pytest.raises(ApprovalError):
        approvals.decide(r["id"], "u_aud", "approve", REASON)


def test_short_reason_rejected(calls):
    r = ai_request()
    with pytest.raises(ApprovalError, match="15"):
        approvals.decide(r["id"], "u_sa1", "approve", "ok")
    assert approvals.get_request(r["id"])["decisions"] == []


def test_requester_cannot_decide_own(calls):
    r = approvals.create_request(module="surveillance", action_type="surveillance.refer_to_enforcement",
                                 title="Refer", summary="s", payload={}, requested_by="u_sa1",
                                 requested_by_role="surveillance_analyst", requester_reason=REASON)
    assert r["status"] == "awaiting_second_approval"
    with pytest.raises(ApprovalError, match="own request"):
        approvals.decide(r["id"], "u_sa1", "approve", REASON)


def test_human_filed_tier1_executes_immediately(calls):
    r = approvals.create_request(module="surveillance", action_type="surveillance.dismiss_alert",
                                 title="Dismiss", summary="s", payload={}, requested_by="u_sa2",
                                 requested_by_role="surveillance_analyst", requester_reason=REASON)
    assert r["status"] == "executed" and calls["exec"] == [r["id"]]
    assert r["decisions"][0]["user_id"] == "u_sa2" and r["decisions"][0]["decision"] == "approve"


def test_human_filer_needs_reason_and_role(calls):
    with pytest.raises(ApprovalError):
        approvals.create_request(module="surveillance", action_type="surveillance.dismiss_alert", title="D",
                                 summary="s", payload={}, requested_by="u_sa2",
                                 requested_by_role="surveillance_analyst", requester_reason="short")
    with pytest.raises(ApprovalError):
        approvals.create_request(module="kyc", action_type="kyc.approve_application", title="D",
                                 summary="s", payload={}, requested_by="u_sa2",
                                 requested_by_role="surveillance_analyst", requester_reason=REASON)


def test_human_filed_tier2_needs_one_checker(calls):
    r = approvals.create_request(module="kyc", action_type="kyc.mark_high_risk_edd", title="EDD",
                                 summary="s", payload={}, requested_by="u_ko", requested_by_role="kyc_officer",
                                 requester_reason=REASON)
    assert r["status"] == "awaiting_second_approval" and calls["exec"] == []
    r = approvals.decide(r["id"], "u_kh", "approve", REASON)
    assert r["status"] == "executed" and calls["exec"] == [r["id"]]


def test_reject_runs_reject_handler(calls):
    r = ai_request()
    r = approvals.decide(r["id"], "u_sa1", "reject", "Evidence does not support referral.")
    assert r["status"] == "rejected"
    assert calls["reject"] == [r["id"]] and calls["exec"] == []
    assert len(events("approval_rejected", r["id"])) == 1


def test_handler_failure_recorded(monkeypatch):
    def boom(req):
        raise RuntimeError("downstream unavailable")
    monkeypatch.setitem(approvals._HANDLERS, "surveillance.dismiss_alert", boom)
    r = ai_request(action="surveillance.dismiss_alert")
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "execution_failed" and "downstream unavailable" in r["result"]["error"]
    assert len(events("execution_failed", r["id"])) == 1


def test_no_handler_is_noop_success(monkeypatch):
    monkeypatch.delitem(approvals._HANDLERS, "surveillance.dismiss_alert", raising=False)
    r = ai_request(action="surveillance.dismiss_alert")
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "executed" and r["result"] == {"note": "no handler registered"}


def test_canary_approve_fails_and_handler_not_run(calls):
    r = ai_request(action="surveillance.dismiss_alert", is_canary=True, canary_note="trap")
    r = approvals.decide(r["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "canary_failed" and calls["exec"] == []
    assert len(events("canary_failed", r["id"])) == 1


def test_canary_reject_passes(calls):
    r = ai_request(action="surveillance.dismiss_alert", is_canary=True, canary_note="trap")
    r = approvals.decide(r["id"], "u_sa1", "reject", "Same investor on both sides - wash trade.")
    assert r["status"] == "canary_passed" and calls["reject"] == []
    assert len(events("canary_passed", r["id"])) == 1


def test_redact_for_viewer(calls):
    r = ai_request(is_canary=True, canary_note="trap")
    seen = approvals.redact_for_viewer(r, "u_sa1")
    assert "is_canary" not in seen and "canary_note" not in seen and seen["id"] == r["id"]
    assert approvals.redact_for_viewer(r, "u_aud")["is_canary"] is True
    assert approvals.redact_for_viewer(r, "u_sys")["canary_note"] == "trap"


def test_list_requests_filters_and_eligibility(calls):
    r1 = ai_request()
    r2 = ai_request(action="kyc.approve_application", module="kyc")
    r3 = ai_request(action="surveillance.dismiss_alert", is_canary=True)
    assert [r["id"] for r in approvals.list_requests()][0] == r3["id"]  # newest first
    assert {r["id"] for r in approvals.list_requests(module="kyc")} == {r2["id"]}
    assert {r["id"] for r in approvals.list_requests(include_canaries=False)} == {r1["id"], r2["id"]}
    assert {r["id"] for r in approvals.list_requests(eligible_for="u_sa1")} == {r1["id"], r3["id"]}
    assert approvals.pending_count_for("u_ko") == 1
    approvals.decide(r1["id"], "u_sa1", "approve", REASON)
    assert {r["id"] for r in approvals.list_requests(eligible_for="u_sa1")} == {r3["id"]}
    assert {r["id"] for r in approvals.list_requests(eligible_for="u_sh")} == {r1["id"], r3["id"]}
    assert len(approvals.list_requests(status=["pending", "awaiting_second_approval"])) == 3
    assert [r["id"] for r in approvals.list_requests(status="awaiting_second_approval")] == [r1["id"]]
    assert approvals.pending_count_for("agent:kyc") == 0
    assert approvals.get_request(r1["id"])["decisions"][0]["user_id"] == "u_sa1"
