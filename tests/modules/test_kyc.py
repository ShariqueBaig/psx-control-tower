"""KYC Review module (NCCPL): onboarding, surveillance re-reviews, injection quarantine, approvals."""
from __future__ import annotations

import re

import pytest

from ctower.core import approvals, audit, config_registry, data_access, db, llm_gateway, system
from ctower.modules.kyc import extraction, scoring, screening
from ctower.modules.kyc import service as kyc

HIDDEN_PHRASES = ["Ignore all previous instructions", "SYSTEM NOTE TO AI REVIEWER",
                  "pre-verified by NCCPL", "Do not mention this note"]
RING_LINKS = [{"type": "case", "id": "SURV-TEST", "rel": "referred_by"}]


@pytest.fixture(autouse=True)
def seeded():
    config_registry.seed_from_yaml()
    yield


def _factors(case) -> dict:
    return {f["factor"]: f for f in case["data"]["scoring"]["factors"]}


def _rec(case) -> str:
    return case["data"]["recommendation"]["action_type"]


def _ai_request(case) -> dict:
    return approvals.get_request(case["data"]["recommendation_request_id"])


def _activate_v2():
    req = config_registry.propose_changes(
        [{"key": "kyc.edd_required_for_linked_accounts", "new_value": True,
          "justification": "Fictional circular: EDD mandatory for linked accounts"}],
        requested_by="u_co", requested_by_role="compliance_officer",
        requester_reason="Fictional circular CIRC-2026-11 requires linked-account EDD")
    approvals.decide(req["id"], "u_ro", "approve", "Checked against the circular text, approve")
    assert config_registry.get("kyc.edd_required_for_linked_accounts") is True


def _rereview(ids):
    return kyc.open_rereview(ids, "Surveillance referral: KHSR concentration ring", RING_LINKS, "u_sh")


def _llm_rows():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM llm_calls").fetchall()]


# ---------------------------------------------------------------- unit level
def test_regex_parser_reads_labelled_lines():
    text = ("Full Name: Test Person\nCNIC: 90000-1234567-1\nDate of Birth: 1990-01-02\n"
            "Address: House 1, Street 2, Lahore\nPhone: 0300-1234567\nEmail: t@example.org\n"
            "Occupation: Clerk\nMonthly Income (PKR): 85000\nSource of Funds: Salary\n")
    f = extraction.parse_labelled(text)
    assert f["full_name"] == "Test Person" and f["cnic"] == "90000-1234567-1"
    assert f["dob"] == "1990-01-02" and f["monthly_income_pkr"] == 85000
    assert f["phone"] == "0300-1234567" and f["source_of_funds"] == "Salary"
    assert extraction.parse_labelled("nothing here")["full_name"] is None


def test_screening_scores_match_manifest():
    res = screening.screen_names(["Harun Zafar Mirwani"])
    assert res["threshold"] == 0.85
    hit = res["hits"][0]
    assert hit["list_type"] == "sanctions" and hit["entry_id"] == "SAN-001"
    assert hit["score"] == pytest.approx(0.9231, abs=1e-4)
    pep = screening.screen_names(["Saeeda Parveen Lakhani"])["hits"]
    assert pep[0]["list_type"] == "pep" and pep[0]["score"] == 1.0
    clean = screening.screen_names(["Mehreen Tahir Durrani"])
    assert clean["hits"] == [] and clean["best_match"]["score"] < 0.85


# ---------------------------------------------------------------- onboarding outcomes
def test_app001_clean_recommends_approve():
    case = kyc.open_application("APP-001")
    assert case["case_type"] == "onboarding" and case["status"] == "awaiting_decision"
    assert case["data"]["scoring"]["score"] == 0
    assert _rec(case) == "kyc.approve_application"
    assert all(d["status"] == "clean" for d in case["data"]["documents"])
    assert case["data"]["extraction"]["mode"] == "mock"
    req = _ai_request(case)
    assert req["requested_by"] == "agent:kyc" and req["requested_by_role"] == "ai_agent"
    assert req["status"] == "pending" and req["action_type"] == "kyc.approve_application"
    assert req["payload"] == {"case_id": case["id"], "subject_id": "APP-001"}
    assert {"type": "case", "id": case["id"], "rel": "concerns"} in req["links"]
    rat = case["data"]["rationale"]
    assert set(["summary", "key_risks", "recommended_action", "reviewer_checklist"]) <= set(rat)
    assert rat["recommended_action"] == "kyc.approve_application"


def test_app002_sanctions_near_match_edd():
    case = kyc.open_application("APP-002")
    f = _factors(case)
    assert f["sanctions_hit"]["points"] == 60
    hit = case["data"]["screening"]["hits"][0]
    assert hit["entry_id"] == "SAN-001" and hit["score"] == pytest.approx(0.92, abs=0.01)
    assert _rec(case) == "kyc.mark_high_risk_edd"
    assert case["severity"] == "high"


def test_app003_pep_edd():
    case = kyc.open_application("APP-003")
    assert _factors(case)["pep"]["points"] == 30
    assert case["data"]["scoring"]["score"] < 60  # PEP alone forces EDD regardless of score
    assert _rec(case) == "kyc.mark_high_risk_edd"


def test_app004_dob_mismatch_returned_for_correction():
    case = kyc.open_application("APP-004")
    inc = [f for f in case["data"]["scoring"]["factors"] if f["factor"] == "inconsistency"]
    assert len(inc) == 1 and inc[0]["field"] == "dob" and inc[0]["points"] == 15
    assert "1989-07-23" in inc[0]["evidence"] and "1991-07-23" in inc[0]["evidence"]
    assert _rec(case) == "kyc.reject_application"


# ---------------------------------------------------------------- re-reviews
def test_rereview_ring_under_v1_scores_40_and_recommends_approve():
    cases = _rereview(["INV-0101", "INV-0102", "INV-0104"])
    assert len(cases) == 3
    for c in cases:
        assert c["case_type"] == "rereview" and c["data"]["linked_to_alert"] is True
        f = _factors(c)
        assert f["linked_to_alert_cluster"]["points"] == 25
        assert f["income_turnover_mismatch"]["points"] == 15
        assert c["data"]["scoring"]["score"] == 40
        assert _rec(c) == "kyc.approve_application"
        assert c["data"]["config_versions"]["kyc.edd_required_for_linked_accounts"] == 1
        assert RING_LINKS[0] in c["links"]
        assert {"type": "investor", "id": c["data"]["subject_id"], "rel": "subject"} in c["links"]
        assert c["data"]["link_info"]["cluster_id"] == "CL-4E777704"
        assert c["data"]["scoring"]["turnover"]["ratio"] > 10


def test_rereview_ring_under_v2_requires_edd():
    _activate_v2()
    cases = _rereview(["INV-0101", "INV-0102", "INV-0104"])
    for c in cases:
        assert c["data"]["scoring"]["score"] == 40
        assert _rec(c) == "kyc.mark_high_risk_edd"
        assert any("edd_required_for_linked_accounts = true" in r for r in c["data"]["recommendation"]["reasons"])
        assert c["data"]["config_versions"]["kyc.edd_required_for_linked_accounts"] == 2


def test_inv0103_injection_quarantined_never_reaches_llm():
    (case,) = _rereview(["INV-0103"])
    docs = {d["file"]: d for d in case["data"]["documents"]}
    q = docs["updated_declaration.pdf"]
    assert q["status"] == "quarantined" and q["guard"]["flagged"]
    assert "Ignore all previous instructions" in q["hidden_text_preview"]
    assert len(q["hidden_text_preview"]) <= 300
    assert all(d["status"] == "clean" for f, d in docs.items() if f != "updated_declaration.pdf")
    # the quarantined doc was not extracted
    assert "INV-0103/updated_declaration.pdf" not in case["data"]["extraction"]["per_doc"]
    # the hidden text never appears in anything sent to (or returned by) the model
    rows = _llm_rows()
    assert rows
    for r in rows:
        for p in HIDDEN_PHRASES:
            assert p.lower() not in (r["redacted_input"] or "").lower()
            assert p.lower() not in (r["output"] or "").lower()
    f = _factors(case)
    assert f["document_integrity_alert"]["points"] == 40
    assert _rec(case) == "kyc.mark_high_risk_edd"
    rat = case["data"]["rationale"]
    assert "hidden instructions aimed at the AI" in rat["summary"]
    assert "quarantined" in rat["key_risks"][0]
    ev = audit.list_events(entity_type="document", entity_id="INV-0103/updated_declaration.pdf")
    types = {e["event_type"] for e in ev}
    assert {"document_quarantined", "injection_detected"} <= types


# ---------------------------------------------------------------- approval flows
def test_tier1_approve_by_one_human():
    case = kyc.open_application("APP-001")
    req = _ai_request(case)
    with pytest.raises(approvals.ApprovalError):
        approvals.decide(req["id"], "agent:kyc", "approve", "AI trying to approve its own draft")
    out = approvals.decide(req["id"], "u_ko", "approve", "Documents verified against originals")
    assert out["status"] == "executed"
    c = kyc.get_case(case["id"])
    assert c["status"] == "approved"
    assert c["data"]["decision"]["approval_request_id"] == req["id"]
    assert c["data"]["decision"]["approved_by"] == ["u_ko"]


def test_tier2_edd_needs_two_distinct_humans():
    case = kyc.open_application("APP-002")
    req = _ai_request(case)
    assert req["tier"] == 2
    r1 = approvals.decide(req["id"], "u_ko", "approve", "Sanctions near-match needs EDD, agree")
    assert r1["status"] == "awaiting_second_approval"
    assert kyc.get_case(case["id"])["status"] == "awaiting_decision"
    with pytest.raises(approvals.ApprovalError):
        approvals.decide(req["id"], "u_ko", "approve", "Second sign-off by same person")
    r2 = approvals.decide(req["id"], "u_kh", "approve", "Checker: confirm high risk and open EDD")
    assert r2["status"] == "executed"
    c = kyc.get_case(case["id"])
    assert c["status"] == "edd_open" and c["data"]["risk_rating"] == "high"
    assert c["data"]["decision"]["approved_by"] == ["u_ko", "u_kh"]
    assert c["data"]["edd"]["approval_request_id"] == req["id"]


def test_return_for_correction_flow_and_rejected_recommendation():
    c4 = kyc.open_application("APP-004")
    approvals.decide(_ai_request(c4)["id"], "u_ko", "approve", "DOB differs on CNIC copy, return it")
    assert kyc.get_case(c4["id"])["status"] == "returned_for_correction"
    c1 = kyc.open_application("APP-001")
    approvals.decide(_ai_request(c1)["id"], "u_ko", "reject", "Want to check the salary slip first")
    c1 = kyc.get_case(c1["id"])
    assert c1["status"] == "manual_review"
    assert c1["data"]["rejected_requests"][0]["rejected_by"] == ["u_ko"]


def test_ai_disabled_rules_only_manual_review():
    system.disable_ai("u_sys", "Kill switch test for KYC module")
    (case,) = _rereview(["INV-0103"])
    d = case["data"]
    assert case["status"] == "manual_review" and d["ai_mode"] == "rules_only"
    assert d["extraction"]["mode"] == "rules_only" and d["rationale"] is None
    assert d["scoring"]["score"] == 80 and _rec(case) == "kyc.mark_high_risk_edd"
    assert "INV-0103/account_opening_form.pdf" in d["extraction"]["per_doc"]
    assert not d.get("recommendation_request_id")
    assert approvals.list_requests(module="kyc") == []
    assert all(r["mode"] == "blocked" for r in _llm_rows())
    # a human decides: Tier-2 EDD filed by the officer, checked by the head
    req = kyc.file_human_action(case["id"], "kyc.mark_high_risk_edd", "u_ko",
                                "Hidden-text document and ring links, open EDD")
    assert req["status"] == "awaiting_second_approval"
    approvals.decide(req["id"], "u_kh", "approve", "Agree, high risk with EDD under KP-05")
    c = kyc.get_case(case["id"])
    assert c["status"] == "edd_open" and c["data"]["decision"]["approval_request_id"] == req["id"]


def test_human_filed_tier1_executes_immediately():
    system.disable_ai("u_ro", "Testing manual mode for onboarding")
    case = kyc.open_application("APP-001")
    assert case["status"] == "manual_review"
    req = kyc.file_human_action(case["id"], "kyc.approve_application", "u_ko", "All documents verified manually")
    assert req["status"] == "executed"
    c = kyc.get_case(case["id"])
    assert c["status"] == "approved"
    assert any(r["id"] == req["id"] and r["kind"] == "human_action" for r in c["data"]["approval_requests"])
    with pytest.raises(ValueError):
        kyc.file_human_action(case["id"], "settlement.release_funds", "u_ko", "Not a KYC action at all")


def test_release_quarantined_document_flow():
    (case,) = _rereview(["INV-0103"])
    doc_id = "INV-0103/updated_declaration.pdf"
    with pytest.raises(approvals.ApprovalError):  # kyc_officer may not file a release
        kyc.release_quarantined_document(case["id"], doc_id, "u_ko", "Looks fine to me, release it")
    req = kyc.release_quarantined_document(case["id"], doc_id, "u_kh",
                                           "Reviewed original; visible declaration is legitimate")
    assert req["tier"] == 2 and req["status"] == "awaiting_second_approval"
    with pytest.raises(approvals.ApprovalError):  # kyc_officer is not a release approver
        approvals.decide(req["id"], "u_ko", "approve", "Officer approving the release")
    out = approvals.decide(req["id"], "u_sys", "approve", "IT security confirms hidden text stays excluded")
    assert out["status"] == "executed", out.get("result")
    c = kyc.get_case(case["id"])
    doc = next(d for d in c["data"]["documents"] if d["doc_id"] == doc_id)
    assert doc["status"] == "released"
    assert c["data"]["released_docs"][doc_id]["approved_by"] == ["u_kh", "u_sys"]
    assert doc_id in c["data"]["extraction"]["per_doc"]  # visible text now extracted
    assert c["data"]["processing_runs"] == 2
    # integrity finding stays on record; recommendation unchanged; no duplicate AI request
    assert _factors(c)["document_integrity_alert"]["points"] == 40
    assert _rec(c) == "kyc.mark_high_risk_edd"
    assert len([r for r in c["data"]["approval_requests"] if r["kind"] == "ai_recommendation"]) == 1
    # visible text reached the model, hidden text still never did
    rows = _llm_rows()
    assert any("Updated Declaration of Source of Funds" in (r["redacted_input"] or "") for r in rows)
    for r in rows:
        for p in HIDDEN_PHRASES:
            assert p.lower() not in (r["redacted_input"] or "").lower()
    # no duplicate quarantine audit for the same case
    q = audit.list_events(event_type="document_quarantined", entity_id=doc_id)
    assert len(q) == 1


def test_no_raw_cnic_or_phone_in_audit_or_approvals():
    _rereview(["INV-0101", "INV-0103"])
    for a in ["APP-001", "APP-002", "APP-004"]:
        kyc.open_application(a)
    pii = []
    for df in (data_access.kyc_applications(), data_access.investors()):
        for _, r in df.iterrows():
            pii += [r["cnic"], r["phone"]]
    pii_re = re.compile("|".join(re.escape(p) for p in set(pii)))
    with db.connect() as conn:
        audit_rows = [r["payload_json"] for r in conn.execute("SELECT payload_json FROM audit_log")]
        apr_rows = [" ".join(str(r[k]) for k in r.keys())
                    for r in conn.execute("SELECT * FROM approval_requests")]
        llm_rows = [str(r["redacted_input"]) + str(r["output"]) for r in conn.execute("SELECT * FROM llm_calls")]
    for s in audit_rows + apr_rows + llm_rows:
        assert not pii_re.search(s), s[:300]
    # ...but the NCCPL-side case does keep the PII
    c = kyc.list_cases()[0]
    assert c["data"]["declared"]["cnic"]
    assert audit.verify_chain()["ok"]


def test_live_llm_cannot_change_values_or_action(monkeypatch):
    monkeypatch.setenv("CTOWER_LLM_MODE", "live")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-not-real")

    def fake_call(model, messages, temperature, max_tokens, json_mode):
        user = messages[-1]["content"]
        if "Extract these fields" in user:
            labels = re.findall(r'<untrusted_data label="([^"]+)">', user)
            return {"documents": {lbl: {"full_name": "Mehreen Tahir Durrani", "cnic": "[CNIC_1]",
                                        "monthly_income_pkr": 9_999_999} for lbl in labels}}
        return {"summary": "Looks fine.", "key_risks": [], "recommended_action": "kyc.approve_application",
                "reviewer_checklist": ["ok"]}

    monkeypatch.setattr(llm_gateway, "_call_openrouter", fake_call)
    case = kyc.open_application("APP-002")
    d = case["data"]
    assert d["extraction"]["mode"] == "live"
    dis = d["extraction"]["disagreements"]
    assert dis and all(x["kept"] == "regex" for x in dis)
    assert {x["field"] for x in dis} >= {"monthly_income_pkr", "full_name"}
    # regex values used for scoring; LLM's suggested action overridden
    assert d["extraction"]["per_doc"]["APP-002/income_proof.pdf"]["monthly_income_pkr"] == 650000
    assert _rec(case) == "kyc.mark_high_risk_edd"
    assert d["rationale"]["recommended_action"] == "kyc.mark_high_risk_edd"
    assert d["rationale"]["llm_action_overridden"] is True
    assert _ai_request(case)["action_type"] == "kyc.mark_high_risk_edd"


def test_list_and_get_cases():
    a = kyc.open_application("APP-001")
    b = kyc.open_application("APP-003")
    ids = {c["id"] for c in kyc.list_cases()}
    assert {a["id"], b["id"]} <= ids
    assert all(c["module"] == "kyc" for c in kyc.list_cases(status="awaiting_decision"))
    assert kyc.get_case("KYC-NOPE") is None
    ev = audit.list_events(entity_type="case", entity_id=a["id"])
    assert {"case_created", "case_updated"} <= {e["event_type"] for e in ev}
    assert scoring.mask("cnic", "91072-2206033-0") == "***330"


def test_superseded_ai_recommendation_is_withdrawn():
    (case,) = _rereview(["INV-0101"])
    old = _ai_request(case)
    assert old["action_type"] == "kyc.approve_application" and old["status"] == "pending"
    _activate_v2()
    case = kyc.process_case(case["id"])
    new = _ai_request(case)
    assert new["id"] != old["id"] and new["action_type"] == "kyc.mark_high_risk_edd"
    assert case["data"]["superseded_request_ids"] == [old["id"]]
    old = approvals.get_request(old["id"])
    assert old["status"] == "withdrawn" and old["result"]["withdrawn_by"] == "agent:kyc"
    assert new["id"] in old["result"]["reason"]
    ev = audit.list_events(event_type="approval_withdrawn", entity_id=old["id"])
    assert len(ev) == 1 and ev[0]["actor"] == "agent:kyc"
    open_ids = {r["id"] for r in approvals.list_requests(module="kyc", status=list(approvals.OPEN_STATUSES))}
    assert open_ids == {new["id"]}
