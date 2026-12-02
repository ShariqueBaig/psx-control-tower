"""NCCPL-side link service: the data broker PSX surveillance uses to learn which accounts are linked.

Cross-entity minimisation (PLAN principle 11): it returns only cluster ids, member investor ids
and reason codes - never names, CNICs, phones, addresses or e-mails. Every call is audited as
`data_access` (module `nccpl_link_service`).

Clusters = union-find over investors sharing a phone, address or e-mail (size >= 2 only).
"""
from __future__ import annotations

import hashlib
from collections import defaultdict

from ctower.core import audit, data_access, users

MODULE = "nccpl_link_service"
FIELDS_SHARED = ["cluster_id", "members", "reasons"]
_LINK_FIELDS = {"phone": "shared_phone", "address": "shared_address", "email": "shared_email"}


def _norm(field: str, value) -> str:
    s = str(value or "").strip().lower()
    if field == "phone":
        return "".join(ch for ch in s if ch.isdigit())
    return " ".join(s.split())


def _cluster_id(members: list[str]) -> str:
    return "CL-" + hashlib.sha256(",".join(sorted(members)).encode("utf-8")).hexdigest()[:8].upper()


def compute_clusters() -> list[dict]:
    """Pure computation of all linked-account clusters (no audit write, no PII).

    For internal/pure callers (e.g. detectors' default). Data access on behalf of a user or agent
    must go through get_clusters() / cluster_of(), which audit the access.
    """
    inv = data_access.investors()
    ids = list(inv["investor_id"])
    parent = {i: i for i in ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edges: list[tuple[str, str, str]] = []  # (a, b, reason)
    for field, reason in _LINK_FIELDS.items():
        groups: dict[str, list[str]] = defaultdict(list)
        for iid, val in zip(inv["investor_id"], inv[field]):
            key = _norm(field, val)
            if key:
                groups[key].append(iid)
        for members in groups.values():
            for other in members[1:]:
                edges.append((members[0], other, reason))
                parent[find(other)] = find(members[0])

    comps: dict[str, list[str]] = defaultdict(list)
    for i in ids:
        comps[find(i)].append(i)
    reasons: dict[str, set[str]] = defaultdict(set)
    for a, _, reason in edges:
        reasons[find(a)].add(reason)

    out = []
    for root, members in comps.items():
        if len(members) < 2:
            continue
        members = sorted(members)
        out.append({"cluster_id": _cluster_id(members), "members": members,
                    "reasons": sorted(reasons[root])})
    out.sort(key=lambda c: c["members"][0])
    return out


# Backward-compatible private alias (older callers / tests).
_compute_clusters = compute_clusters


def _actor_role(actor: str) -> str:
    return users.role_of(actor) or "system"


def _audit(actor: str, purpose: str, n: int, entity_type=None, entity_id=None) -> None:
    audit.append(actor, _actor_role(actor), MODULE, "data_access", entity_type, entity_id,
                 {"purpose": purpose, "clusters_returned": n, "fields_shared": list(FIELDS_SHARED)})


def get_clusters(actor: str = "agent:surveillance", purpose: str = "surveillance_link_lookup") -> list[dict]:
    """All linked-account clusters: [{"cluster_id", "members", "reasons"}]. No PII."""
    clusters = compute_clusters()
    _audit(actor, purpose, len(clusters))
    return clusters


def cluster_of(investor_id: str, actor: str = "agent:surveillance",
               purpose: str = "surveillance_link_lookup") -> dict | None:
    """The cluster containing investor_id, or None if the account is not linked to any other."""
    found = next((c for c in compute_clusters() if investor_id in c["members"]), None)
    _audit(actor, purpose, 1 if found else 0, "investor", investor_id)
    return found
