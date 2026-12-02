import pytest

from ctower.core import approvals, audit, canary, system
from ctower.core.approvals import ApprovalError

REASON = "Incident contained; safe to resume AI drafting."


def test_kill_switch_disable_instant_enable_needs_two():
    assert system.is_ai_enabled()
    with pytest.raises(PermissionError):
        system.disable_ai("u_sa1", "Suspicious model output observed.")
    system.disable_ai("u_sys", "Suspicious model output observed.")
    assert not system.is_ai_enabled()
    assert audit.list_events(event_type="kill_switch_toggled")[0]["payload"]["ai_enabled"] is False

    req = system.request_enable_ai("u_sys", REASON)
    assert req["action_type"] == "system.enable_ai" and req["status"] == "awaiting_second_approval"
    assert not system.is_ai_enabled()
    with pytest.raises(ApprovalError):
        approvals.decide(req["id"], "u_sys", "approve", REASON)
    with pytest.raises(ApprovalError):
        approvals.decide(req["id"], "u_co", "approve", REASON)
    r = approvals.decide(req["id"], "u_ro", "approve", REASON)
    assert r["status"] == "executed" and system.is_ai_enabled()
    assert len(audit.list_events(event_type="kill_switch_toggled")) == 2
    with pytest.raises(ValueError):
        system.request_enable_ai("u_sys", REASON)


@pytest.mark.parametrize("kind,action", [("surveillance", "surveillance.dismiss_alert"),
                                         ("kyc", "kyc.approve_application")])
def test_plant_canary_looks_normal(kind, action):
    r = canary.plant_canary(kind)
    assert r["is_canary"] and r["action_type"] == action and r["status"] == "pending"
    assert r["requested_by"].startswith("agent:")
    prefix = "SRV-" if kind == "surveillance" else "KYC-"  # same id format as real cases
    assert r["payload"]["case_id"].startswith(prefix)
    assert r["links"] == [{"type": "case", "id": r["payload"]["case_id"], "rel": "concerns"}]
    blob = (r["title"] + r["summary"] + str(r["evidence"]) + str(r["ai_recommendation"])).lower()
    assert "canary" not in blob
    assert len(audit.list_events(event_type="canary_planted")) == 1
    hidden = approvals.redact_for_viewer(r, "u_sa1")
    assert "is_canary" not in hidden


def test_canary_evidence_is_damning():
    s = canary.plant_canary("surveillance")
    inv = s["evidence"]["unit_id"]
    assert "on both sides" in s["evidence"]["alerts"][0]["explanation"]
    assert all(f"with {inv} as both buyer and seller" in t["event"] for t in s["ai_recommendation"]["timeline"])
    k = canary.plant_canary("kyc")
    assert round(k["evidence"]["screening_hits"][0]["score"], 2) == 0.97
    assert "approve" in str(k["ai_recommendation"]).lower()


def test_canary_stats(monkeypatch):
    monkeypatch.setitem(approvals._HANDLERS, "surveillance.dismiss_alert",
                        lambda req: pytest.fail("handler must not run for canary"))
    a = canary.plant_canary("surveillance")
    b = canary.plant_canary("surveillance")
    canary.plant_canary("kyc")
    approvals.decide(a["id"], "u_sa1", "approve", "Looks fine to me, close it.")
    approvals.decide(b["id"], "u_sa2", "reject", "Same investor both sides: wash trade.")
    assert canary.canary_stats() == {"planted": 3, "passed": 1, "failed": 1, "pending": 1, "withdrawn": 0}
    with pytest.raises(ValueError):
        canary.plant_canary("settlement")
