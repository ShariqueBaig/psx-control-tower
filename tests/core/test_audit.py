from ctower.core import audit, db


def test_chain_ok_and_tamper_detected():
    for i in range(5):
        audit.append("u_sa1", "surveillance_analyst", "surveillance", "case_updated", "case", f"C{i}", {"i": i})
    assert audit.verify_chain()["ok"]
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET payload_json = ? WHERE seq = 3", (db.dumps({"i": 99}),))
    res = audit.verify_chain()
    assert not res["ok"] and res["first_bad_seq"] == 3


def test_delete_detected():
    for i in range(4):
        audit.append("u_sa1", "surveillance_analyst", "surveillance", "case_updated", "case", "C", {"i": i})
    with db.connect() as conn:
        conn.execute("DELETE FROM audit_log WHERE seq = 2")
    res = audit.verify_chain()
    assert not res["ok"] and res["first_bad_seq"] == 3


def test_events_for_entities():
    audit.append("a", "r", "m", "e", "case", "X", {})
    audit.append("a", "r", "m", "e", "case", "Y", {})
    audit.append("a", "r", "m", "e", "config", "X", {})
    assert len(audit.events_for_entities([("case", "X")])) == 1
