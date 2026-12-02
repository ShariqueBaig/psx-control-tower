from ctower.core import approvals, audit, config_registry as cr, db, evidence

REASON = "Verified against the circular text."
K1 = "surveillance.concentration_threshold_pct"


def _insert_case(cid, links):
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute("INSERT INTO cases(id, module, case_type, status, title, severity, data_json, links_json,"
                     " created_ts, updated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (cid, "surveillance", "CONCENTRATION", "open", "Ring trading in KHSR", "high",
                      db.dumps({"x": 1}), db.dumps(links), now, now))
    audit.append("agent:surveillance", "ai_agent", "surveillance", "case_created", "case", cid, {"title": "ring"})


def _chain():
    cr.seed_from_yaml()
    req = cr.propose_changes([{"key": K1, "new_value": 10, "justification": "clause 3"}],
                             requested_by="agent:regulatory", requested_by_role="ai_agent",
                             source_ref="CIRC-1", links=[{"type": "circular", "id": "CIRC-1", "rel": "derived_from"}])
    approvals.decide(req["id"], "u_co", "approve", REASON)
    approvals.decide(req["id"], "u_ro", "approve", REASON)
    _insert_case("SRV-0001", [{"type": "config", "id": f"{K1}@v2", "rel": "detected_under"},
                              {"type": "investor", "id": "INV-0101", "rel": "subject"}])
    rec = approvals.create_request(module="surveillance", action_type="surveillance.refer_to_enforcement",
                                   title="Refer ring", summary="s", payload={"case_id": "SRV-0001"},
                                   requested_by="agent:surveillance", requested_by_role="ai_agent",
                                   links=[{"type": "case", "id": "SRV-0001", "rel": "recommends_for"}])
    return req, rec


def test_pack_follows_case_request_config_chain():
    cfg_req, rec = _chain()
    pack = evidence.build_evidence_pack([{"type": "case", "id": "SRV-0001"}])
    ids = {(n["type"], n["id"]) for n in pack["nodes"]}
    assert ("case", "SRV-0001") in ids
    assert ("approval_request", rec["id"]) in ids          # reverse link
    assert ("config", f"{K1}@v2") in ids                    # forward link
    assert ("approval_request", cfg_req["id"]) in ids      # config row → its approval
    assert ("circular", "CIRC-1") in ids and ("investor", "INV-0101") in ids
    assert len(pack["decisions"][cfg_req["id"]]) == 2
    types = {e["event_type"] for e in pack["audit_events"]}
    assert {"config_seeded", "config_activated", "approval_decision", "case_created", "approval_requested"} <= types
    seqs = [e["seq"] for e in pack["audit_events"]]
    assert seqs == sorted(set(seqs))
    assert pack["chain_verification"]["ok"]

    md = evidence.render_markdown(pack)
    assert "VERIFIED" in md and "Hamza Qureshi" in md and "Maryam Javed" in md
    assert "Timeline" in md and REASON in md


def test_pack_reports_tampering():
    _chain()
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET actor = 'u_aud' WHERE seq = 2")
    pack = evidence.build_evidence_pack([{"type": "config", "id": f"{K1}@v2"}])
    assert not pack["chain_verification"]["ok"]
    assert "FAILED" in evidence.render_markdown(pack)


def test_pack_unknown_root():
    pack = evidence.build_evidence_pack([{"type": "case", "id": "SRV-404"}])
    assert pack["nodes"][0]["found"] is False
    assert evidence.render_markdown(pack)
