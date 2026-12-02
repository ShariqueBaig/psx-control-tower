"""Reset must work while another connection holds the DB (Windows cannot delete an open file)."""
from __future__ import annotations

from ctower.core import audit, db


def test_reset_with_open_connection_empties_db():
    db.init_db()
    audit.append("u_sys", "sys_admin", "system", "kill_switch_toggled", payload={"enabled": False})
    assert audit.verify_chain()["checked"] >= 1

    holder = db.connect()  # simulates another session / process keeping the file open
    try:
        holder.execute("SELECT COUNT(*) FROM audit_log").fetchone()
        db.reset_db()
    finally:
        holder.close()

    assert audit.list_events() == []
    assert audit.verify_chain()["ok"]
    # schema is back and usable
    audit.append("u_sys", "sys_admin", "system", "kill_switch_toggled", payload={"enabled": True})
    assert audit.verify_chain()["checked"] == 1
