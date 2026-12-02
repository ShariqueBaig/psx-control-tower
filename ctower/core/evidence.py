"""Regulator-ready evidence packs: follow links between cases, approval requests and config versions,
collect every related human decision and audit event, and verify the audit hash chain."""
from __future__ import annotations

from collections import deque
from typing import Any

from ctower.core import approvals, audit, db, policy, users

MAX_NODES = 200
LEAF_TYPES = {"circular", "document", "investor"}
CANARY_EVENTS = {"canary_planted", "canary_failed", "canary_passed"}


def _sees_canaries(viewer: str | None) -> bool:
    """viewer=None keeps the legacy behaviour (full pack); otherwise only canary-visible roles."""
    return viewer is None or users.role_of(viewer) in policy.canary_visible_roles()


# ---------------------------------------------------------------- node loaders
def _load_case(conn, cid: str) -> dict | None:
    r = conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone()
    return db.row_to_dict(r, ["data", "links"]) if r else None


def _split_config_id(cfg_id: str) -> tuple[str, int | None]:
    if "@v" in cfg_id:
        key, _, ver = cfg_id.rpartition("@v")
        try:
            return key, int(ver)
        except ValueError:
            return cfg_id, None
    return cfg_id, None


def _load_config(conn, cfg_id: str) -> dict | None:
    key, ver = _split_config_id(cfg_id)
    if ver is None:
        r = conn.execute("SELECT * FROM config_values WHERE key = ? AND status = 'active'"
                         " ORDER BY version DESC LIMIT 1", (key,)).fetchone()
    else:
        r = conn.execute("SELECT * FROM config_values WHERE key = ? AND version = ?", (key, ver)).fetchone()
    return db.row_to_dict(r, ["value"]) if r else None


def _reverse_links(conn, node_id: str) -> list[tuple[str, str, str]]:
    """(type, id, rel) of cases / approval requests whose links point at node_id."""
    needle = f'"id":{db.dumps(node_id)}'
    out = []
    for table, typ in (("cases", "case"), ("approval_requests", "approval_request")):
        for r in conn.execute(f"SELECT id, links_json FROM {table} WHERE instr(links_json, ?) > 0",
                              (needle,)).fetchall():
            rel = next((l.get("rel", "") for l in (db.loads(r["links_json"]) or [])
                        if isinstance(l, dict) and l.get("id") == node_id), "")
            out.append((typ, r["id"], rel))
    return out


def _clip(s: Any, n: int = 160) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- build
def build_evidence_pack(root_refs: list[dict], viewer: str | None = None) -> dict:
    """viewer (optional user id): if given and the role may not see canaries, canary markers/notes
    are stripped from approval-request records and canary_* audit events are omitted."""
    show_canary = _sees_canaries(viewer)
    roots = [{"type": r["type"], "id": str(r["id"])} for r in root_refs]
    queue: deque[tuple[str, str]] = deque((r["type"], r["id"]) for r in roots)
    seen: set[tuple[str, str]] = set(queue)
    nodes: list[dict] = []
    edges: list[dict] = []
    edge_keys: set[tuple] = set()
    decisions: dict[str, list[dict]] = {}
    entity_refs: list[tuple[str, str]] = []
    truncated = False

    def add_edge(src: tuple[str, str], dst: tuple[str, str], rel: str) -> None:
        k = (src, dst, rel)
        if k not in edge_keys:
            edge_keys.add(k)
            edges.append({"from": {"type": src[0], "id": src[1]}, "to": {"type": dst[0], "id": dst[1]}, "rel": rel})

    def enqueue(ref: tuple[str, str]) -> None:
        nonlocal truncated
        if ref in seen:
            return
        if len(seen) >= MAX_NODES:
            truncated = True
            return
        seen.add(ref)
        queue.append(ref)

    with db.connect() as conn:
        while queue:
            typ, nid = queue.popleft()
            node: dict[str, Any] = {"type": typ, "id": nid, "found": True}
            forward: list[dict] = []
            if typ == "case":
                c = _load_case(conn, nid)
                if c:
                    node.update(title=c["title"], status=c["status"], module=c["module"],
                                summary=f"{c['case_type']} case — {c['title']} [{c['status']}]"
                                        + (f", severity {c['severity']}" if c.get("severity") else ""),
                                record=c)
                    forward = c.get("links") or []
                else:
                    node["found"] = False
                entity_refs.append(("case", nid))
            elif typ == "approval_request":
                req = approvals.get_request(nid)
                if req and not show_canary:
                    req = approvals.redact_for_viewer(req, viewer)
                if req:
                    node.update(title=req["title"], status=req["status"], module=req["module"],
                                summary=f"{req['action_type']} (Tier {req['tier']}) — {req['title']} "
                                        f"[{req['status']}], filed by {users.display_name(req['requested_by'])}",
                                record=req)
                    decisions[nid] = req["decisions"]
                    forward = req.get("links") or []
                else:
                    node["found"] = False
                entity_refs.append(("approval_request", nid))
            elif typ == "config":
                row = _load_config(conn, nid)
                key, _ = _split_config_id(nid)
                if row:
                    node.update(title=f"{row['key']} v{row['version']}", status=row["status"],
                                summary=f"{row['key']} v{row['version']} = {row['value']!r} [{row['status']}]",
                                record=row)
                    if row.get("approval_request_id"):
                        forward = [{"type": "approval_request", "id": row["approval_request_id"],
                                    "rel": "approved_via" if row["status"] in ("active", "superseded")
                                    else "proposed_in"}]
                else:
                    node["found"] = False
                entity_refs.append(("config", key))
            else:  # circular / document / investor / other → leaf
                node.update(summary=f"{typ} {nid}", leaf=True)
                entity_refs.append((typ, nid))
            nodes.append(node)

            for link in forward:
                if not isinstance(link, dict) or "type" not in link or "id" not in link:
                    continue
                dst = (link["type"], str(link["id"]))
                add_edge((typ, nid), dst, link.get("rel", ""))
                enqueue(dst)
            for rtyp, rid, rel in _reverse_links(conn, nid):
                add_edge((rtyp, rid), (typ, nid), rel)
                enqueue((rtyp, rid))

    # audit events (deduped by seq, sorted)
    events_by_seq: dict[int, dict] = {}
    unique_refs = list(dict.fromkeys(entity_refs))
    for i in range(0, len(unique_refs), 200):  # keep SQL parameter count bounded
        for ev in audit.events_for_entities(unique_refs[i:i + 200]):
            events_by_seq[ev["seq"]] = ev
    events = [events_by_seq[s] for s in sorted(events_by_seq)]
    if not show_canary:
        events = [e for e in events if e["event_type"] not in CANARY_EVENTS]

    return {
        "generated_ts": db.now_iso(),
        "roots": roots,
        "nodes": nodes,
        "edges": edges,
        "truncated": truncated,
        "decisions": decisions,
        "audit_events": events,
        "chain_verification": audit.verify_chain(),
    }


# ---------------------------------------------------------------- markdown
def _md(s: Any) -> str:
    return _clip(s, 300).replace("|", "\\|").replace("\n", " ")


def _event_detail(ev: dict) -> str:
    p = ev.get("payload") or {}
    parts = []
    for k in ("decision", "action_type", "title", "reason", "key", "old_value", "new_value", "version",
              "justification", "ai_enabled", "kind", "error"):
        if k in p and p[k] not in (None, "", []):
            parts.append(f"{k}={p[k]}")
    if "result" in p and p["result"]:
        parts.append(f"result={db.dumps(p['result'])}")
    return "; ".join(parts) if parts else (db.dumps(p) if p else "")


def render_markdown(pack: dict, viewer: str | None = None) -> str:
    """viewer (optional user id): if given and the role may not see canaries, canary notes and
    canary_* audit events are left out of the export."""
    show_canary = _sees_canaries(viewer)
    cv = pack.get("chain_verification") or {}
    lines = ["# Evidence Pack — Rule-to-Enforcement Control Tower", "",
             f"*Generated:* {pack.get('generated_ts')}  ",
             "*Data:* synthetic / fictional demo data only.", ""]
    lines += ["## Audit chain integrity", ""]
    if cv.get("ok"):
        lines.append(f"**VERIFIED** — {cv.get('checked')} audit records checked; SHA-256 hash chain intact.")
    else:
        lines.append(f"**FAILED** — first bad record seq {cv.get('first_bad_seq')}: {cv.get('reason')} "
                     f"({cv.get('checked')} records checked).")
    lines += ["", "## Scope", "", "Root items: " + ", ".join(f"`{r['type']}:{r['id']}`" for r in pack.get("roots", [])),
              ""]
    if pack.get("truncated"):
        lines += [f"> Note: graph truncated at {MAX_NODES} items.", ""]

    lines += ["## Linked items", "", "| Type | ID | Summary |", "|---|---|---|"]
    for n in pack.get("nodes", []):
        summ = n.get("summary", "") if n.get("found", True) else "(not found)"
        lines.append(f"| {n['type']} | `{_md(n['id'])}` | {_md(summ)} |")
    lines.append("")

    if pack.get("edges"):
        lines += ["## Relationships", ""]
        for e in pack["edges"]:
            lines.append(f"- `{e['from']['type']}:{e['from']['id']}` —{e['rel'] or 'links'}→ "
                         f"`{e['to']['type']}:{e['to']['id']}`")
        lines.append("")

    reqs = [n for n in pack.get("nodes", []) if n["type"] == "approval_request" and n.get("record")]
    if reqs:
        lines += ["## Approval requests and human decisions", ""]
        for n in reqs:
            r = n["record"]
            lines += [f"### {r['id']} — {_md(r['title'])}", "",
                      f"- Action: `{r['action_type']}` (Tier {r['tier']}); status **{r['status']}**",
                      f"- Filed by: {users.display_name(r['requested_by'])} ({r['requested_by_role']}) "
                      f"at {r['created_ts']}"]
            if r.get("summary"):
                lines.append(f"- Summary: {_md(r['summary'])}")
            if r.get("ai_recommendation"):
                lines.append(f"- AI recommendation (advisory only): {_md(db.dumps(r['ai_recommendation']))}")
            if r.get("is_canary") and show_canary:
                lines.append(f"- Canary (planted control test): {_md(r.get('canary_note'))}")
            if r.get("result") is not None:
                lines.append(f"- Result: {_md(db.dumps(r['result']))}")
            decs = pack.get("decisions", {}).get(r["id"], [])
            if decs:
                lines += ["", "| Time | Who | Role | Decision | Reason |", "|---|---|---|---|---|"]
                for d in decs:
                    lines.append(f"| {d['ts']} | {_md(users.display_name(d['user_id']))} | {d['role']} | "
                                 f"{d['decision']} | {_md(d['reason'])} |")
            else:
                lines += ["", "_No human decisions recorded yet._"]
            lines.append("")

    lines += ["## Timeline (audit log)", "",
              "| Seq | Time (UTC) | Who | Role | Event | Entity | Details / reason |",
              "|---|---|---|---|---|---|---|"]
    for ev in pack.get("audit_events", []):
        if not show_canary and ev.get("event_type") in CANARY_EVENTS:
            continue
        ent = f"{ev.get('entity_type') or ''}:{ev.get('entity_id') or ''}"
        lines.append(f"| {ev['seq']} | {ev['ts']} | {_md(users.display_name(ev['actor']))} | {ev['actor_role']} | "
                     f"{ev['event_type']} | `{_md(ent)}` | {_md(_event_detail(ev))} |")
    lines += ["", "---",
              "AI agents in this system can analyse and draft only; every effect above was executed after the "
              "required human approvals recorded here. Tier-3 (money/settlement/margin) actions are blocked.", ""]
    return "\n".join(lines)
