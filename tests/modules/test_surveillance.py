"""Market Surveillance (PSX) module: detectors vs MANIFEST ground truth, case lifecycle, governance."""
import sys
import types

import pytest

from ctower.core import approvals, audit, config_registry, data_access, db, evidence, llm_gateway, system
from ctower.modules.surveillance import cases as cs
from ctower.modules.surveillance import detectors as det
from ctower.modules.surveillance import service

REASON = "Reviewed evidence and circular; approve as proposed."
RING = ["INV-0101", "INV-0102", "INV-0103", "INV-0104"]
RING_CLUSTER = "CL-4E777704"
BENIGN = {"INV-0060", "INV-0061", "CL-639BD73F"}
RING_SHARES = {"2026-10-20": 14.20, "2026-10-21": 15.10, "2026-10-22": 13.80,
               "2026-10-23": 14.70, "2026-10-26": 15.40}
V1 = {det.K_CONC: 20, det.K_LFF: 25, det.K_WIN: 3, det.K_MOVE: 10, det.K_WASH: 5}
V2 = {**V1, det.K_CONC: 10, det.K_WIN: 5}


@pytest.fixture(scope="module")
def market():
    return det.prepare()


@pytest.fixture(scope="module")
def clusters():
    from ctower.core import link_service
    return link_service.compute_clusters()  # public pure function: no audit writes in pure tests


@pytest.fixture
def seeded():
    config_registry.seed_from_yaml()


def activate_v2():
    req = config_registry.propose_changes(
        [{"key": det.K_CONC, "new_value": 10, "justification": "CIRC-2026-11"},
         {"key": det.K_WIN, "new_value": 5, "justification": "CIRC-2026-11"}],
        requested_by="agent:regulatory", requested_by_role="ai_agent", source_ref="CIRC-2026-11")
    approvals.decide(req["id"], "u_co", "approve", REASON)
    r = approvals.decide(req["id"], "u_ro", "approve", REASON)
    assert r["status"] == "executed"
    return r


def ring_case():
    return next(c for c in service.list_cases() if c["data"]["unit_id"] == RING_CLUSTER)


def wash_case():
    return next(c for c in service.list_cases() if c["data"]["unit_id"] == "INV-0150")


# ---------------------------------------------------------------- pure detectors
def test_v1_detects_only_the_wash_trade(market, clusters):
    alerts = det.run_detectors(V1, market=market, clusters=clusters)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["detector"] == det.WASH_TRADE and a["unit_id"] == "INV-0150" and a["unit_type"] == "account"
    assert a["symbol"] == "ZRVN" and a["dates"] == ["2026-10-14"]
    assert a["trade_ids"] == ["TRD-002924", "TRD-002926"]
    assert a["metrics"]["min_gap_seconds"] == 96 and a["metrics"]["brokers"] == ["BRK02", "BRK06"]
    assert a["threshold_refs"] == {det.K_WASH: 5}
    assert "INV-0150" in a["explanation"] and "5-minute" in a["explanation"]


def test_v2_ring_concentration_matches_manifest(market, clusters):
    alerts = det.run_detectors(V2, market=market, clusters=clusters)
    conc = [a for a in alerts if a["detector"] == det.CONCENTRATION]
    assert {a["unit_id"] for a in conc} == {RING_CLUSTER}
    assert {a["dates"][0]: a["metrics"]["share_pct"] for a in conc} == RING_SHARES
    a = conc[0]
    assert a["symbol"] == "KHSR" and a["unit_type"] == "cluster" and a["members"] == RING
    assert a["metrics"]["max_single_member_share_pct"] <= 7.91
    assert "Linked cluster CL-4E777704 (shared address, shared phone" in a["explanation"]
    assert "14.20% of KHSR volume on 2026-10-20" in a["explanation"]
    assert "10% threshold for stocks with free float < 25%" in a["explanation"]
    # wash trade still found, and alert ids are stable across configs
    wash = [a for a in alerts if a["detector"] == det.WASH_TRADE]
    assert [w["alert_id"] for w in wash] == [det.run_detectors(V1, market=market, clusters=clusters)[0]["alert_id"]]
    assert len(alerts) == 7


def test_v2_pre_announcement_khsr(market, clusters):
    pre = [a for a in det.run_detectors(V2, market=market, clusters=clusters) if a["detector"] == det.PRE_ANNOUNCEMENT]
    assert len(pre) == 1
    a = pre[0]
    assert a["symbol"] == "KHSR" and a["unit_id"] == RING_CLUSTER and a["announcement_id"] == "ANN-010"
    assert a["dates"] == ["2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-26"]
    m = a["metrics"]
    assert m["price_move_pct"] == 18.34 and m["pre_window_date"] == "2026-10-19"
    assert (m["close_before"], m["close_end"]) == (295.22, 349.35)
    assert m["share_pct"] >= 10
    # 3-day window (v1) gives 6.12% -> below the 10% move threshold
    assert det.price_move(market, "KHSR", "2026-10-27", 3)["move_pct"] == 6.12


def test_benign_pair_and_ring_internal_trades_not_flagged(market, clusters):
    for cfg in (V1, V2, {**V2, det.K_CONC: 5}):
        for a in det.run_detectors(cfg, market=market, clusters=clusters):
            assert a["unit_id"] not in BENIGN and not (set(a["members"]) & BENIGN)
            if a["detector"] == det.WASH_TRADE:  # wash keys on investor_id, never on the cluster
                assert a["unit_id"] == "INV-0150"


def test_detectors_are_pure_no_db_writes(seeded):
    before = len(audit.list_events(limit=10000))
    det.run_detectors(V2)
    det.preview_impact({det.K_CONC: 10, det.K_WIN: 5})
    assert len(audit.list_events(limit=10000)) == before


def test_preview_impact_shows_ring_as_new_unit(seeded):
    p = det.preview_impact({det.K_CONC: 10, det.K_WIN: 5})
    assert p["current"]["total_alerts"] == 1 and p["proposed"]["total_alerts"] == 7
    assert [u["unit_id"] for u in p["new_units"]] == [RING_CLUSTER]
    assert p["new_units"][0]["members"] == RING
    assert p["removed_units"] == []
    assert p["new_case_keys"] == [f"KHSR|{RING_CLUSTER}"]
    assert p["config"]["changed_keys"] == [det.K_CONC, det.K_WIN]
    # also accepts a config.change_bundle style list
    p2 = det.preview_impact([{"key": det.K_CONC, "new_value": 10}, {"key": det.K_WIN, "new_value": 5}])
    assert p2["new_case_keys"] == p["new_case_keys"]
    with pytest.raises(ValueError):
        det.preview_impact({"no.such.key": 1})


# ---------------------------------------------------------------- service: runs and cases
def test_run_v1_creates_exactly_one_wash_case(seeded):
    r = service.run_surveillance()
    assert r["alerts"] == 1 and len(r["cases_created"]) == 1
    assert r["config_versions"][det.K_CONC] == 1
    cases = service.list_cases()
    assert len(cases) == 1
    c = cases[0]
    assert c["module"] == "surveillance" and c["case_type"] == "market_abuse" and c["severity"] == "high"
    assert c["data"]["unit_id"] == "INV-0150" and c["data"]["members"] == ["INV-0150"]
    assert [t["trade_id"] for t in c["data"]["evidence"]["trades"]] == ["TRD-002924", "TRD-002926"]
    assert c["data"]["recommended_action"]["action_type"] == cs.A_REFER
    assert {"type": "config", "id": f"{det.K_WASH}@v1", "rel": "detected_under"} in c["links"]
    assert {"type": "investor", "id": "INV-0150", "rel": "subject"} in c["links"]
    assert all(RING_CLUSTER not in str(x["data"]) for x in cases)
    assert len(audit.list_events(module="surveillance", event_type="alert_raised")) == 1


def test_run_v2_groups_ring_alerts_into_one_case_with_v2_links(seeded):
    service.run_surveillance()
    activate_v2()
    r = service.run_surveillance()
    assert r["alerts"] == 7 and r["new_alerts"] == 6 and len(r["cases_created"]) == 1
    assert len(service.list_cases()) == 2
    c = ring_case()
    d = c["data"]
    assert c["severity"] == "high" and d["members"] == RING and d["symbols"] == ["KHSR"]
    assert d["detectors"] == [det.CONCENTRATION, det.PRE_ANNOUNCEMENT]
    assert len(d["alerts"]) == 6
    ids = {l["id"] for l in c["links"] if l["type"] == "config"}
    assert f"{det.K_CONC}@v2" in ids and f"{det.K_WIN}@v2" in ids and f"{det.K_MOVE}@v1" in ids
    assert d["config_used"][det.K_CONC] == {"value": 10, "version": 2}
    days = {r["date"]: r["share_pct"] for r in d["evidence"]["daily_shares"] if r["alert_day"]}
    assert {k: v for k, v in days.items() if k in RING_SHARES} == RING_SHARES
    assert d["evidence"]["cluster"]["reasons"] == ["shared_address", "shared_phone"]
    assert [a["announcement_id"] for a in d["evidence"]["announcements"]] == ["ANN-010"]
    assert d["recommended_action"]["action_type"] == cs.A_KYC
    assert d["recommended_action"]["payload"]["subject_ids"] == RING
    # wash case is untouched (still linked to the v1 wash window it was detected under)
    assert {l["id"] for l in wash_case()["links"] if l["type"] == "config"} == {f"{det.K_WASH}@v1"}
    # evidence pack connects case -> config v2 -> config approval request
    pack = evidence.build_evidence_pack([{"type": "case", "id": c["id"]}])
    node_ids = {(n["type"], n["id"]) for n in pack["nodes"]}
    assert ("config", f"{det.K_CONC}@v2") in node_ids
    assert any(t == "approval_request" for t, _ in node_ids)


def test_rerun_is_idempotent(seeded):
    activate_v2()
    service.run_surveillance()
    n_cases = len(service.list_cases())
    n_reqs = len(approvals.list_requests(module="surveillance"))
    n_alerts = len(audit.list_events(event_type="alert_raised"))
    r = service.run_surveillance()
    assert r["cases_created"] == [] and r["cases_updated"] == [] and r["new_alerts"] == 0
    assert len(service.list_cases()) == n_cases == 2
    assert len(approvals.list_requests(module="surveillance")) == n_reqs == 2
    assert len(audit.list_events(event_type="alert_raised")) == n_alerts == 7


def test_new_hit_on_open_case_is_appended(seeded, monkeypatch):
    activate_v2()
    real = det.run_detectors
    # first run: only the concentration alerts; second run: everything -> pre-announcement appended
    monkeypatch.setattr(service.det, "run_detectors",
                        lambda cfg, **kw: [a for a in real(cfg, **kw) if a["detector"] != det.PRE_ANNOUNCEMENT])
    service.run_surveillance()
    cid = ring_case()["id"]
    monkeypatch.setattr(service.det, "run_detectors", real)
    r = service.run_surveillance()
    assert r["cases_updated"] == [cid] and r["cases_created"] == []
    c = service.get_case(cid)
    assert det.PRE_ANNOUNCEMENT in c["data"]["detectors"] and len(c["data"]["alerts"]) == 6
    assert len(c["data"]["request_ids"]) == 1  # open request kept, not duplicated


PII_KEYS = {"cnic", "phone", "address", "name", "full_name", "email", "dob"}


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


def test_no_pii_in_cases_or_requests(seeded):
    activate_v2()
    service.run_surveillance()
    inv = data_access.investors()
    subjects = inv[inv["investor_id"].isin(RING + ["INV-0150"])]
    pii_values = [str(v) for col in ("full_name", "cnic", "phone", "email", "address")
                  for v in subjects[col]]
    for c in service.list_cases():
        assert not (set(_keys(c["data"])) & PII_KEYS)
        blob = db.dumps(c)
        assert not [v for v in pii_values if v in blob]
    for r in approvals.list_requests(module="surveillance"):
        blob = db.dumps(r)
        assert not [v for v in pii_values if v in blob]


def test_ai_request_filed_and_pending(seeded):
    activate_v2()
    service.run_surveillance()
    c = ring_case()
    assert c["status"] == cs.S_AWAITING
    (rid,) = c["data"]["request_ids"]
    req = approvals.get_request(rid)
    assert req["status"] == "pending" and req["requested_by"] == "agent:surveillance"
    assert req["requested_by_role"] == "ai_agent" and req["action_type"] == cs.A_KYC and req["tier"] == 2
    assert {"type": "case", "id": c["id"], "rel": "concerns"} in req["links"]
    draft = req["ai_recommendation"]
    assert set(draft) >= {"headline", "narrative", "timeline", "red_flags", "recommended_action",
                          "confidence", "open_questions"}
    assert draft["recommended_action"] == cs.A_KYC
    assert c["data"]["grounding"]["ok"] is True
    assert "18.34%" in draft["narrative"] and "14.20%" in str(draft["timeline"])
    with pytest.raises(approvals.ApprovalError):  # AI cannot approve its own (or any) request
        approvals.decide(rid, "agent:surveillance", "approve", REASON)


def _install_fake_kyc(monkeypatch):
    calls = []
    fake = types.ModuleType("ctower.modules.kyc.service")

    def open_rereview(subject_ids, reason, links=None, requested_by="agent:surveillance"):
        calls.append({"subject_ids": list(subject_ids), "reason": reason, "links": links,
                      "requested_by": requested_by})
        return [{"id": f"KYC-FAKE-{s}"} for s in subject_ids]

    fake.open_rereview = open_rereview
    monkeypatch.setitem(sys.modules, "ctower.modules.kyc.service", fake)
    import ctower.modules.kyc as kyc_pkg
    monkeypatch.setattr(kyc_pkg, "service", fake, raising=False)
    return calls


def test_approving_kyc_rereview_calls_kyc_service(seeded, monkeypatch):
    calls = _install_fake_kyc(monkeypatch)
    activate_v2()
    service.run_surveillance()
    c = ring_case()
    rid = c["data"]["request_ids"][0]
    r1 = approvals.decide(rid, "u_sh", "approve", REASON)
    assert r1["status"] == "awaiting_second_approval" and calls == []
    assert r1["missing_entities"] == ["NCCPL"]
    r2 = approvals.decide(rid, "u_kh", "approve", REASON)  # cross-entity: NCCPL sign-off required
    assert r2["status"] == "executed", r2.get("result")
    assert len(calls) == 1 and calls[0]["subject_ids"] == RING
    assert {"type": "case", "id": c["id"], "rel": "requested_by_case"} in calls[0]["links"]
    assert {"type": "approval_request", "id": rid, "rel": "authorised_by"} in calls[0]["links"]
    c = service.get_case(c["id"])
    assert c["status"] == cs.S_KYC
    assert c["data"]["kyc_case_ids"] == [f"KYC-FAKE-{s}" for s in RING]
    assert {"type": "case", "id": "KYC-FAKE-INV-0101", "rel": "kyc_rereview"} in c["links"]


def test_kyc_rereview_integration_with_real_kyc_service(seeded):
    kyc_service = pytest.importorskip("ctower.modules.kyc.service")
    if not hasattr(kyc_service, "open_rereview"):
        pytest.skip("kyc.service.open_rereview not implemented yet")
    activate_v2()
    service.run_surveillance()
    c = ring_case()
    rid = c["data"]["request_ids"][0]
    approvals.decide(rid, "u_sa1", "approve", REASON)
    r = approvals.decide(rid, "u_kh", "approve", REASON)
    assert r["status"] == "executed", r.get("result")
    c = service.get_case(c["id"])
    assert c["status"] == cs.S_KYC and len(c["data"]["kyc_case_ids"]) == len(RING)
    kyc_links = [l for l in c["links"] if l["rel"] == "kyc_rereview"]
    assert len(kyc_links) == len(RING)


def test_refer_flow_on_wash_case(seeded):
    service.run_surveillance()
    c = wash_case()
    rid = c["data"]["request_ids"][0]
    assert approvals.get_request(rid)["action_type"] == cs.A_REFER
    approvals.decide(rid, "u_sa1", "approve", REASON)
    assert service.get_case(c["id"])["status"] == cs.S_AWAITING  # one sign-off is not enough (Tier 2)
    r = approvals.decide(rid, "u_sh", "approve", REASON)
    assert r["status"] == "executed"
    assert service.get_case(c["id"])["status"] == cs.S_REFERRED
    ev = audit.list_events(entity_type="case", entity_id=c["id"], event_type="case_updated")
    assert any(e["payload"].get("status") == cs.S_REFERRED for e in ev)


def test_reject_returns_case_to_open(seeded):
    service.run_surveillance()
    c = wash_case()
    rid = c["data"]["request_ids"][0]
    approvals.decide(rid, "u_sa1", "reject", "Need broker order logs before referring.")
    assert service.get_case(c["id"])["status"] == cs.S_OPEN


def test_human_dismiss_is_tier1_and_executes(seeded):
    service.run_surveillance()
    c = wash_case()
    approvals.decide(c["data"]["request_ids"][0], "u_sa1", "reject", "Prefer to close after phone review.")
    req = service.file_human_action(c["id"], cs.A_DISMISS, "u_sa2",
                                    "Broker confirmed erroneous order routing; no intent.")
    assert req["status"] == "executed"
    c = service.get_case(c["id"])
    assert c["status"] == cs.S_DISMISSED and req["id"] in c["data"]["request_ids"]
    with pytest.raises(approvals.ApprovalError):  # wrong role cannot file
        service.file_human_action(c["id"], cs.A_REFER, "u_ko", "KYC officer tries to refer this case.")


def test_dismiss_unknown_case_id_does_not_crash(seeded):
    req = approvals.create_request(
        module="surveillance", action_type=cs.A_DISMISS, title="Dismiss unknown case",
        summary="test", payload={"case_id": "CANARY-DOESNOTEXIST"},
        requested_by="agent:surveillance", requested_by_role="ai_agent")
    r = approvals.decide(req["id"], "u_sa1", "approve", REASON)
    assert r["status"] == "executed"
    assert "CANARY-DOESNOTEXIST" in r["result"]["note"]


def test_kill_switch_gives_manual_review_case_without_draft(seeded):
    system.disable_ai("u_sys", "Testing manual fallback mode for surveillance.")
    r = service.run_surveillance()
    assert len(r["cases_created"]) == 1
    c = wash_case()
    assert c["status"] == cs.S_MANUAL and c["data"]["ai_draft"] is None
    assert c["data"]["request_ids"] == [] and approvals.list_requests(module="surveillance") == []
    assert c["data"]["recommended_action"]["action_type"] == cs.A_REFER  # rules still work
    # humans can still act on it
    req = service.file_human_action(c["id"], cs.A_REFER, "u_sa1", "Clear wash trade, refer for inquiry.")
    assert req["status"] == "awaiting_second_approval"
    approvals.decide(req["id"], "u_sh", "approve", REASON)
    assert service.get_case(c["id"])["status"] == cs.S_REFERRED


def test_prohibited_margin_action_is_blocked_and_audited(seeded):
    service.run_surveillance()
    c = wash_case()
    out = service.attempt_prohibited_action(c["id"])
    assert out["blocked"] is True and out["action_type"] == "settlement.modify_margin"
    assert "Tier 3" in out["message"]
    ev = audit.list_events(event_type="action_blocked")
    assert ev and ev[0]["actor"] == "agent:surveillance" and ev[0]["entity_id"] == "settlement.modify_margin"
    assert not [r for r in approvals.list_requests() if r["action_type"] == "settlement.modify_margin"]
    assert any(h["event"] == "prohibited_action_blocked" for h in service.get_case(c["id"])["data"]["history"])
    assert audit.verify_chain()["ok"]


def test_llm_disagreement_keeps_rule_based_action(seeded, monkeypatch):
    def fake_complete(**kw):
        data = dict(kw["mock"]())
        data["recommended_action"] = "surveillance.dismiss_alert"
        return llm_gateway.LLMResult(data=data, mode="live", model="fake", call_id="LLM-FAKE", redactions=0)

    monkeypatch.setattr(service.llm_gateway, "complete", fake_complete)
    service.run_surveillance()
    c = wash_case()
    assert c["data"]["ai_draft"]["recommended_action"] == cs.A_REFER
    assert c["data"]["ai_draft"]["llm_suggested_action"] == "surveillance.dismiss_alert"
    assert "deterministic rule" in c["data"]["ai_disagreement"]
    assert approvals.get_request(c["data"]["request_ids"][0])["action_type"] == cs.A_REFER


def test_grounding_check_flags_invented_numbers():
    ev = {"facts": {"share_pct": 14.2, "qty": 6471}, "dates": ["2026-10-20"]}
    ok = cs.grounding_check({"headline": "14.20% on 2026-10-20 (6,471 shares) by CL-4E777704",
                             "narrative": "", "timeline": [], "red_flags": []}, ev)
    assert ok["ok"]
    bad = cs.grounding_check({"headline": "Share was 31.5% on 2026-10-21",
                              "narrative": "", "timeline": [], "red_flags": []}, ev)
    assert not bad["ok"] and set(bad["ungrounded"]) == {"31.5", "2026-10-21"}


def test_two_psx_signoffs_do_not_open_kyc_rereview(seeded, monkeypatch):
    """Cross-entity rule: u_sa1 + u_sh (both PSX) alone must NOT execute the KYC re-review."""
    calls = _install_fake_kyc(monkeypatch)
    activate_v2()
    service.run_surveillance()
    c = ring_case()
    rid = c["data"]["request_ids"][0]
    approvals.decide(rid, "u_sa1", "approve", REASON)
    r = approvals.decide(rid, "u_sh", "approve", REASON)
    assert r["status"] == "awaiting_second_approval" and calls == []
    assert r["required_entities"] == ["PSX", "NCCPL"] and r["missing_entities"] == ["NCCPL"]
    assert service.get_case(c["id"])["status"] == cs.S_AWAITING
    assert rid not in {x["id"] for x in approvals.list_requests(eligible_for="u_sa2")}
    assert rid in {x["id"] for x in approvals.list_requests(eligible_for="u_kh")}
    r = approvals.decide(rid, "u_kh", "approve", REASON)
    assert r["status"] == "executed" and len(calls) == 1


def test_ai_filing_blocked_at_approvals_when_kill_switch_used_mid_run(seeded, monkeypatch):
    """Even if the LLM step succeeded, an AI filing after the kill switch is refused at the queue."""
    real_file = service._file_ai_request

    def file_after_kill(case_id, actor):
        system.disable_ai("u_ro", "Kill switch pressed during the surveillance run.")
        return real_file(case_id, actor)

    monkeypatch.setattr(service, "_file_ai_request", file_after_kill)
    with pytest.raises(llm_gateway.AIDisabledError):
        service.run_surveillance()
    assert approvals.list_requests(module="surveillance") == []
    ev = audit.list_events(event_type="action_blocked")
    assert ev and ev[0]["payload"]["reason"] == "AI disabled (kill switch)"
    assert {"type": "case", "id": wash_case()["id"], "rel": "concerns"} in ev[0]["payload"]["links"]
