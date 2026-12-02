"""Idempotent guided-tour runners backed by the real Control Tower governance core."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Callable, Iterator

from ctower.core import approvals, audit, config_registry, evidence
from ctower.modules.kyc import service as kyc
from ctower.modules.regulatory import service as reg
from ctower.modules.surveillance import service as srv

STORY_CIRCULAR = "CIRC-2026-11"
STORY_KEY = "surveillance.concentration_threshold_pct"


@contextmanager
def _fast_demo_mode() -> Iterator[None]:
    """Use deterministic mock drafts during automated tour batches, then restore prior LLM mode."""
    had_key = "CTOWER_LLM_MODE" in os.environ
    prev = os.environ.get("CTOWER_LLM_MODE")
    os.environ["CTOWER_LLM_MODE"] = "mock"
    try:
        yield
    finally:
        if had_key and prev is not None:
            os.environ["CTOWER_LLM_MODE"] = prev
        else:
            os.environ.pop("CTOWER_LLM_MODE", None)


def _find_ring() -> dict | None:
    return next((c for c in srv.list_cases() if (c.get("data") or {}).get("unit_type") == "cluster"), None)


def _approve_bundle(req_id: str, signers: list[str], reason: str) -> dict | None:
    req = approvals.get_request(req_id)
    if not req or req["status"] not in approvals.OPEN_STATUSES:
        return req
    already = {d["user_id"] for d in req.get("decisions") or [] if d.get("decision") == "approve"}
    for uid in signers:
        if uid in already:
            continue
        req = approvals.decide(req_id, uid, "approve", reason)
        if req["status"] not in approvals.OPEN_STATUSES:
            break
    return req


def _run_act1_impl() -> str:
    active = config_registry.get_all_active().get(STORY_KEY) or {}
    if (active.get("version") or 1) >= 2:
        return f"Policy v{active['version']} is already live (concentration threshold {active.get('value')}%)."

    cases = [c for c in reg.list_cases() if (c.get("data") or {}).get("circular_id") == STORY_CIRCULAR]
    case = cases[0] if cases else reg.analyze_circular(STORY_CIRCULAR)
    rid = (case.get("data") or {}).get("approval_request_id")
    if not rid:
        req = reg.submit_proposals(case["id"])
        rid = req["id"]

    _approve_bundle(
        rid,
        ["u_co", "u_ro"],
        "Verified against circular CIRC-2026-11 and approved for v2 rollout.",
    )
    new_val = config_registry.get(STORY_KEY)
    return (
        f"Act 1 complete: analysed {STORY_CIRCULAR} and dual-approved v2 thresholds "
        f"(concentration alert tightened from 20% to {new_val}%)."
    )


def _run_act2_impl() -> str:
    active = config_registry.get_all_active().get(STORY_KEY) or {}
    if (active.get("version") or 1) < 2:
        _run_act1_impl()

    ring = _find_ring()
    if not ring:
        srv.run_surveillance()
        ring = _find_ring()

    if ring:
        srv.attempt_prohibited_action(ring["id"])
        return (
            f"Act 2 complete: surveillance flagged the 4-account KHSR ring ({ring['id']}) "
            "and hard-blocked a prohibited margin change (Tier 3)."
        )
    return "Act 2 complete: surveillance scan finished."


def _run_act3_impl() -> str:
    ring = _find_ring()
    if not ring:
        _run_act2_impl()
        ring = _find_ring()

    if ring:
        reqs = [approvals.get_request(r) for r in (ring.get("data") or {}).get("request_ids") or []]
        kyc_req = next(
            (r for r in reqs if r and r["action_type"] == "surveillance.request_kyc_rereview"),
            None,
        )
        if not kyc_req:
            kyc_req = srv.file_human_action(
                ring["id"],
                "surveillance.request_kyc_rereview",
                "u_sa1",
                "Ring pattern confirmed in trade evidence; request NCCPL KYC re-review.",
            )
        if kyc_req and kyc_req["status"] in approvals.OPEN_STATUSES:
            _approve_bundle(
                kyc_req["id"],
                ["u_sa1", "u_kh"],
                "Cross-entity PSX and NCCPL sign-off to open KYC re-reviews.",
            )

    rr = [c for c in kyc.list_cases() if c["case_type"] == "rereview"]
    inv103 = next((c for c in rr if (c.get("data") or {}).get("subject_id") == "INV-0103"), None)
    if inv103:
        rec_id = (inv103.get("data") or {}).get("recommendation_request_id")
        if rec_id:
            _approve_bundle(
                rec_id,
                ["u_ko", "u_kh"],
                "Hidden prompt-injection document quarantined; opening enhanced due diligence.",
            )
    return (
        f"Act 3 complete: {len(rr)} KYC re-reviews opened, hidden prompt-injection PDF quarantined "
        "in INV-0103, and enhanced due diligence approved by two NCCPL reviewers."
    )


def _run_act4_impl() -> str:
    ring = _find_ring()
    if not [c for c in kyc.list_cases() if c["case_type"] == "rereview"]:
        _run_act3_impl()
        ring = _find_ring()

    if ring:
        evidence.build_evidence_pack([{"type": "case", "id": ring["id"]}], viewer="u_aud")
    chain = audit.verify_chain()
    return (
        f"Act 4 complete: regulator evidence pack built and {chain['checked']} audit records "
        f"verified ({'intact' if chain['ok'] else 'broken'})."
    )


def run_act1() -> str:
    """Act 1: Analyse CIRC-2026-11 and dual-approve config v2."""
    with _fast_demo_mode():
        return _run_act1_impl()


def run_act2() -> str:
    """Act 2: Run surveillance under v2, surface the 4-account ring, and demonstrate the Tier-3 block."""
    with _fast_demo_mode():
        return _run_act2_impl()


def run_act3() -> str:
    """Act 3: Dual-approve cross-entity KYC re-review, catch hidden injection, and open EDD."""
    with _fast_demo_mode():
        return _run_act3_impl()


def run_act4() -> str:
    """Act 4: Build the regulator-ready evidence pack and verify the audit chain."""
    with _fast_demo_mode():
        return _run_act4_impl()


def run_full_story(
    reset_fn: Callable[[], None],
    on_step: Callable[[str], None] | None = None,
) -> str:
    """Reset the demo database and run Acts 1 through 4 end-to-end."""
    def _emit(msg: str) -> None:
        if on_step:
            on_step(msg)

    with _fast_demo_mode():
        _emit("Resetting demo database to v1 baseline...")
        reset_fn()
        _emit("Act 1/4: Analysing CIRC-2026-11 and dual-approving v2 thresholds...")
        _run_act1_impl()
        _emit("Act 2/4: Running surveillance and testing Tier-3 margin hard-block...")
        _run_act2_impl()
        _emit("Act 3/4: Opening cross-entity KYC re-reviews and quarantining hidden injection...")
        _run_act3_impl()
        _emit("Act 4/4: Building regulator evidence pack and verifying SHA-256 chain...")
        s4 = _run_act4_impl()
    return f"Full 4-act walkthrough completed. {s4}"
