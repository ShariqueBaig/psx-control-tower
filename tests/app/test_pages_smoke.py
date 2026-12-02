"""Smoke tests for the Streamlit UI: every page renders for several roles, before and after the full story."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
PAGES = [APP / "Home.py"] + sorted((APP / "pages").glob("*.py"))
ROLES = ["u_sa1", "u_kh", "u_aud", "u_sys"]
REASON = "Reviewed the evidence and agree with this."


def _render(page: Path, user: str) -> AppTest:
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = user
    at.run()
    return at


def _assert_ok(at: AppTest, page: Path, user: str) -> None:
    assert not at.exception, f"{page.name} as {user}: {[e.value for e in at.exception]}"


def _story() -> dict:
    from ctower.bootstrap import init_app
    from ctower.core import approvals, config_registry
    from ctower.modules.kyc import service as kyc
    from ctower.modules.regulatory import service as reg
    from ctower.modules.surveillance import service as srv

    init_app()
    case = reg.analyze_circular("CIRC-2026-11")
    req = reg.submit_proposals(case["id"])
    approvals.decide(req["id"], "u_co", "approve", REASON)
    r = approvals.decide(req["id"], "u_ro", "approve", REASON)
    assert r["status"] == "executed"
    assert config_registry.get("surveillance.concentration_threshold_pct") == 10

    srv.run_surveillance()
    ring = next(c for c in srv.list_cases() if c["data"]["unit_type"] == "cluster")
    rid = next(x for x in ring["data"]["request_ids"]
               if approvals.get_request(x)["action_type"] == "surveillance.request_kyc_rereview")
    approvals.decide(rid, "u_sh", "approve", REASON)
    r = approvals.decide(rid, "u_kh", "approve", REASON)
    assert r["status"] == "executed", r
    kyc_cases = kyc.list_cases()
    assert len(kyc_cases) == 4
    return {"ring": ring["id"], "kyc": [c["id"] for c in kyc_cases], "reg": case["id"]}


def test_db_env_is_honoured(tmp_path):
    from ctower.core import db
    assert Path(os.environ["CTOWER_DB"]).parent == tmp_path
    assert db.get_db_path() == Path(os.environ["CTOWER_DB"])


@pytest.mark.parametrize("user", ROLES)
@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem.encode("ascii", "ignore").decode() or p.stem)
def test_page_renders_empty_db(page, user):
    at = _render(page, user)
    _assert_ok(at, page, user)


def test_full_story_then_every_page_renders():
    _story()
    for page in PAGES:
        for user in ROLES:
            at = _render(page, user)
            _assert_ok(at, page, user)


def test_home_story_tracker_reflects_progress():
    _story()
    at = _render(APP / "Home.py", "u_aud")
    _assert_ok(at, APP / "Home.py", "u_aud")
    html = " ".join(m.value for m in at.markdown)
    assert html.count("✓ done") >= 3


def test_canary_hidden_from_reviewers_visible_to_auditor():
    from ctower.bootstrap import init_app
    from ctower.core import approvals, canary
    init_app()
    req = canary.plant_canary("surveillance")
    approvals.decide(req["id"], "u_sa1", "approve", "Looks fine to me, approve.")
    page = next(p for p in PAGES if "Approvals" in p.name)

    at = _render(page, "u_sa2")
    _assert_ok(at, page, "u_sa2")
    text = " ".join(str(getattr(e, "value", "")) for e in list(at.markdown) + list(at.caption) + list(at.warning))
    assert "CANARY" not in text.upper()
    assert "canary" not in " ".join(str(df.value.to_dict()) for df in at.dataframe).lower()

    at = _render(page, "u_aud")
    _assert_ok(at, page, "u_aud")
    text = " ".join(str(getattr(e, "value", "")) for e in list(at.markdown) + list(at.warning))
    assert "CANARY" in text.upper()


def test_surveillance_case_detail_and_block_banner():
    ids = _story()
    page = next(p for p in PAGES if "Surveillance" in p.name)
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = "u_sa1"
    at.session_state["srv_selected_case"] = ids["ring"]
    at.run()
    _assert_ok(at, page, "u_sa1")
    btn = next(b for b in at.button if "margin" in str(b.label))
    btn.click().run()
    _assert_ok(at, page, "u_sa1")
    assert any("BLOCKED" in m.value for m in at.markdown)

    from ctower.core import audit
    assert audit.list_events(event_type="action_blocked")


def test_kyc_quarantine_visible_on_page():
    _story()
    from ctower.modules.kyc import service as kyc
    c3 = next(c for c in kyc.list_cases() if c["data"]["subject_id"] == "INV-0103")
    page = next(p for p in PAGES if "KYC" in p.name)
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = "u_ko"
    at.session_state["kyc_selected_case"] = c3["id"]
    at.run()
    _assert_ok(at, page, "u_ko")
    assert any("QUARANTINED" in e.value for e in at.error)
    assert any("naive AI pipeline" in c.value for c in at.caption)


def test_regulatory_injected_upload_shows_integrity_alert():
    from ctower.bootstrap import init_app
    init_app()
    page = next(p for p in PAGES if "Regulatory" in p.name)
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = "u_co"
    at.run()
    btn = next(b for b in at.button if "tampered" in str(b.label))
    btn.click().run()
    _assert_ok(at, page, "u_co")
    assert any("INTEGRITY ALERT" in e.value for e in at.error)
    assert any("Ignore all previous instructions" in c.value for c in at.code)


def test_approval_refusal_shows_policy_rule():
    from ctower.bootstrap import init_app
    from ctower.core import approvals
    from ctower.modules.regulatory import service as reg
    init_app()
    case = reg.analyze_circular("CIRC-2026-11")
    req = reg.submit_proposals(case["id"], user_id="u_co", reason="Quotes verified against the circular.")
    page = next(p for p in PAGES if "Approvals" in p.name)
    at = AppTest.from_file(str(page), default_timeout=120)
    at.session_state["acting_as"] = "u_co"
    at.run()
    _assert_ok(at, page, "u_co")
    # u_co filed it: the pre-check warns, and trying anyway is refused by the core
    assert any("requester cannot approve" in w.value.lower() for w in at.warning)
    form_key = f"all_{req['id']}__reason"
    at.text_area(key=form_key).input("I would like to approve my own request.")
    approve = next(b for b in at.button if "Approve" in str(b.label) and req["id"] in str(b.form_id or ""))
    approve.click().run()
    _assert_ok(at, page, "u_co")
    assert any("Refused by policy" in e.value for e in at.error)
    assert approvals.get_request(req["id"])["status"] == "awaiting_second_approval"


def test_kill_switch_run_surveillance_shows_warning_not_crash():
    from ctower.bootstrap import init_app
    from ctower.core import system
    init_app()
    system.disable_ai("u_sys", "Suspected model manipulation; investigating.")
    page = next(p for p in PAGES if "Surveillance" in p.name)
    at = _render(page, "u_sa1")
    btn = next(b for b in at.button if "Run surveillance" in str(b.label))
    btn.click().run()
    _assert_ok(at, page, "u_sa1")
    for p in PAGES:
        _assert_ok(_render(p, "u_ro"), p, "u_ro")


def test_cross_entity_badge_and_withdrawn_request_render():
    ids = _story()
    from ctower.core import approvals
    from ctower.modules.surveillance import service as srv
    wash = next(c for c in srv.list_cases() if c["data"]["unit_type"] == "account")
    req = srv.file_human_action(wash["id"], "surveillance.request_kyc_rereview", "u_sa1",
                                "Account needs a KYC look before referral.")
    page = next(p for p in PAGES if "Approvals" in p.name)
    at = _render(page, "u_sa2")
    _assert_ok(at, page, "u_sa2")
    assert any("NCCPL" in m.value for m in at.markdown)
    if hasattr(approvals, "withdraw"):
        approvals.withdraw(req["id"], "u_sys", "Superseded by a new request, withdrawing.")
        for user in ("u_sys", "u_sa2"):
            _assert_ok(_render(page, user), page, user)
    assert ids["ring"]
