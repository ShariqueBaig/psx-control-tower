import pytest

from ctower.core import approvals, audit, config_registry as cr

REASON = "Matches the circular, thresholds verified."
K1 = "surveillance.concentration_threshold_pct"
K2 = "surveillance.pre_announcement_window_days"


def test_seed_idempotent():
    keys = cr.seed_from_yaml()
    assert K1 in keys and len(keys) == 8
    assert cr.seed_from_yaml() == []
    assert len(audit.list_events(event_type="config_seeded")) == 8
    assert cr.get(K1) == 20
    assert cr.get("kyc.edd_required_for_linked_accounts") is False
    assert cr.active_versions()[K1] == 1
    assert cr.get_all_active()[K1]["source_ref"] == "SP-04"
    with pytest.raises(KeyError):
        cr.get("no.such.key")


def test_unknown_key_rejected():
    cr.seed_from_yaml()
    with pytest.raises(ValueError):
        cr.propose_changes([{"key": "no.such.key", "new_value": 1, "justification": "x"}],
                           requested_by="agent:regulatory", requested_by_role="ai_agent")
    assert approvals.list_requests() == []
    assert all(r["status"] != "proposed" for r in cr.history())


def propose():
    return cr.propose_changes(
        [{"key": K1, "new_value": 10, "justification": "Circular clause 3"},
         {"key": K2, "new_value": 5, "justification": "Circular clause 4"},
         {"key": "surveillance.low_free_float_pct", "new_value": 25, "justification": "unchanged"}],
        requested_by="agent:regulatory", requested_by_role="ai_agent", source_ref="CIRC-2026-01",
        links=[{"type": "circular", "id": "CIRC-2026-01", "rel": "derived_from"}])


def test_propose_and_activate():
    cr.seed_from_yaml()
    req = propose()
    assert req["action_type"] == "config.change_bundle" and req["status"] == "pending"
    changes = req["payload"]["changes"]
    assert [c["key"] for c in changes] == [K1, K2]  # no-op skipped
    assert changes[0]["old_value"] == 20 and changes[0]["version"] == 2
    ids = {l["id"] for l in req["links"]}
    assert {f"{K1}@v2", f"{K2}@v2", "CIRC-2026-01"} <= ids
    assert cr.get(K1) == 20  # not active yet
    approvals.decide(req["id"], "u_co", "approve", REASON)
    assert cr.get(K1) == 20
    r = approvals.decide(req["id"], "u_ro", "approve", REASON)
    assert r["status"] == "executed"
    assert cr.get(K1) == 10 and cr.get(K2) == 5
    assert cr.active_versions()[K1] == 2
    hist = {h["version"]: h["status"] for h in cr.history(K1)}
    assert hist == {1: "superseded", 2: "active"}
    ev = audit.list_events(event_type="config_activated", entity_type="config", entity_id=K1)
    assert len(ev) == 1
    assert audit.verify_chain()["ok"]


def test_propose_and_reject():
    cr.seed_from_yaml()
    req = propose()
    r = approvals.decide(req["id"], "u_co", "reject", "Circular not yet in force; hold.")
    assert r["status"] == "rejected"
    assert cr.get(K1) == 20
    assert {h["version"]: h["status"] for h in cr.history(K1)} == {1: "active", 2: "rejected"}
    assert len(audit.list_events(event_type="config_rejected")) == 2


def test_all_noop_raises():
    cr.seed_from_yaml()
    with pytest.raises(ValueError):
        cr.propose_changes([{"key": K1, "new_value": 20, "justification": "same"}],
                           requested_by="agent:regulatory", requested_by_role="ai_agent")
