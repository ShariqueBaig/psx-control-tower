from ctower.core import audit, data_access, link_service

RING = ["INV-0101", "INV-0102", "INV-0103", "INV-0104"]
PII = {"full_name", "cnic", "phone", "email", "address", "dob", "uin", "name"}


def setup_module(_):
    data_access.clear_cache()


def test_ring_cluster_with_both_reasons():
    clusters = link_service.get_clusters()
    ring = [c for c in clusters if c["members"] == RING]
    assert len(ring) == 1
    assert ring[0]["reasons"] == ["shared_address", "shared_phone"]
    assert ring[0]["cluster_id"].startswith("CL-")


def test_benign_pair_found_and_only_two_clusters():
    clusters = link_service.get_clusters()
    pair = [c for c in clusters if c["members"] == ["INV-0060", "INV-0061"]]
    assert len(pair) == 1 and pair[0]["reasons"] == ["shared_address"]
    assert len(clusters) == 2


def test_cluster_ids_stable_and_cluster_of():
    a = link_service.get_clusters()
    b = link_service.get_clusters(actor="u_sa1")
    assert [c["cluster_id"] for c in a] == [c["cluster_id"] for c in b]
    c = link_service.cluster_of("INV-0104")
    assert c is not None and c["members"] == RING
    assert link_service.cluster_of("INV-0005") is None


def test_no_pii_in_output():
    for c in link_service.get_clusters() + [link_service.cluster_of("INV-0101")]:
        assert set(c) == {"cluster_id", "members", "reasons"}
        assert not (set(c) & PII)
        for m in c["members"]:
            assert m.startswith("INV-")
        for r in c["reasons"]:
            assert r in {"shared_phone", "shared_address", "shared_email"}


def test_audit_event_written():
    link_service.get_clusters(actor="agent:surveillance")
    link_service.cluster_of("INV-0101", actor="u_sa1")
    ev = audit.list_events(module="nccpl_link_service", event_type="data_access")
    assert len(ev) == 2
    human, agent = ev[0], ev[1]  # newest first
    assert agent["actor"] == "agent:surveillance" and agent["actor_role"] == "ai_agent"
    assert agent["payload"]["clusters_returned"] == 2
    assert agent["payload"]["fields_shared"] == ["cluster_id", "members", "reasons"]
    assert "purpose" in agent["payload"]
    assert human["actor_role"] == "surveillance_analyst" and human["entity_id"] == "INV-0101"
    assert audit.verify_chain()["ok"]
