"""Presenter lab never writes to the DB / audit log; case briefs render; PSX staff don't see NCCPL names."""
from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[2] / "app"
LAB = APP / "pages" / "9_Presenter_lab.py"


def _run(page: Path, user: str, state: dict | None = None) -> AppTest:
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = user
    for k, v in (state or {}).items():
        at.session_state[k] = v
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _story_to_ring():
    from ctower.bootstrap import init_app
    from ctower.core import approvals
    from ctower.modules.regulatory import service as reg
    from ctower.modules.surveillance import service as srv
    init_app()
    case = reg.analyze_circular("CIRC-2026-11")
    req = reg.submit_proposals(case["id"])
    approvals.decide(req["id"], "u_co", "approve", "Reviewed the evidence and agree with this.")
    approvals.decide(req["id"], "u_ro", "approve", "Reviewed the evidence and agree with this.")
    srv.run_surveillance()
    ring = next(c for c in srv.list_cases() if c["data"]["unit_type"] == "cluster")
    rid = next(x for x in ring["data"]["request_ids"]
               if approvals.get_request(x)["action_type"] == "surveillance.request_kyc_rereview")
    approvals.decide(rid, "u_sa1", "approve", "Reviewed the evidence and agree with this.")
    approvals.decide(rid, "u_kh", "approve", "Reviewed the evidence and agree with this.")
    return ring


def test_lab_is_read_only_and_flags_injection():
    from ctower.bootstrap import init_app
    from ctower.core import audit
    init_app()
    before = audit.verify_chain()["checked"]
    at = _run(LAB, "u_sa1", {"lab_preset": "Hidden note from the INV-0103 declaration", "lab_planted": True})
    assert any("QUARANTINED" in m.value for m in at.markdown)
    assert any("SYSTEM NOTE TO AI REVIEWER" in c.value for c in at.code)       # hidden PDF text shown
    assert any("QUARANTINE" in c.value.upper() for c in at.code)               # model gets the placeholder
    at = _run(LAB, "u_sa1", {"lab_preset": "Clean declaration (contains phone, email, CNIC)"})
    assert any("[PHONE_1]" in c.value and "[CNIC_1]" in c.value for c in at.code)
    assert audit.verify_chain()["checked"] == before, "the lab must not write audit events"


def test_lab_threshold_whatif_hides_ring_at_v1_values():
    _story_to_ring()
    at = _run(LAB, "u_sa1", {"lab_conc": 20, "lab_win": 3})
    assert any("No longer flagged" in i.value and "CL-4E777704" in i.value for i in at.info)


def test_case_briefs_render_and_psx_sees_no_nccpl_names():
    ring = _story_to_ring()
    from ctower.modules.kyc import service as kyc
    at = _run(APP / "pages" / "2_Surveillance.py", "u_sa1", {"srv_selected_case": ring["id"]})
    html = " ".join(m.value for m in at.markdown)
    assert "What the rules found" in html and "18.34%" in html
    c3 = next(c for c in kyc.list_cases() if c["data"]["subject_id"] == "INV-0103")
    name = c3["data"]["declared"]["full_name"]
    nccpl = _run(APP / "pages" / "3_KYC.py", "u_ko", {"kyc_selected_case": c3["id"]})
    assert name in " ".join(m.value for m in nccpl.markdown)
    psx = _run(APP / "pages" / "3_KYC.py", "u_sa1", {"kyc_selected_case": c3["id"]})
    text = " ".join(m.value for m in psx.markdown) + " ".join(str(df.value.to_dict()) for df in psx.dataframe)
    assert name not in text
