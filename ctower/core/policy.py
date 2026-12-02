"""Governance policy (config/policy.yaml): risk tiers, roles, action rules."""
from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from ctower.core import db

POLICY_PATH: Path = db.PROJECT_ROOT / "config" / "policy.yaml"

_cache: dict | None = None
_fingerprint: dict | None = None  # {"sha256", "path", "loaded_ts"} of the policy bytes in _cache


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_policy(reload: bool = False) -> dict:
    """Parsed policy (cached). Tier keys are ints."""
    global _cache, _fingerprint
    if _cache is None or reload:
        data = Path(POLICY_PATH).read_bytes()
        raw = yaml.safe_load(data.decode("utf-8")) or {}
        raw["tiers"] = {int(k): v for k, v in (raw.get("tiers") or {}).items()}
        raw.setdefault("actions", {})
        raw.setdefault("roles", {})
        _cache = raw
        _fingerprint = {"sha256": _sha256(data), "path": str(POLICY_PATH), "loaded_ts": db.now_iso()}
    return _cache


def policy_fingerprint() -> dict:
    """{"sha256", "path", "loaded_ts"} of the policy currently ENFORCED (the bytes that were parsed).

    Detective control only: bootstrap records it in the audit log (`policy_loaded` / `policy_changed`).
    Production would require signed policy releases (verified signature before load), not just a hash.
    """
    load_policy()
    return dict(_fingerprint or {})


def file_sha256() -> str:
    """SHA-256 of config/policy.yaml as it is on disk right now (may differ from the loaded policy)."""
    return _sha256(Path(POLICY_PATH).read_bytes())


def reload_policy() -> dict:
    return load_policy(reload=True)


def list_actions() -> dict[str, dict]:
    return {k: get_action(k) for k in load_policy()["actions"]}


def get_action(action_type: str) -> dict:
    """{action_type, tier, description, approver_roles, required_entities}. KeyError for unknown actions.

    required_entities: entities (e.g. ["PSX", "NCCPL"]) the human sign-offs must jointly cover; [] = none.
    """
    actions = load_policy()["actions"]
    if action_type not in actions:
        raise KeyError(f"Unknown action type: {action_type}")
    a = actions[action_type] or {}
    return {
        "action_type": action_type,
        "tier": int(a.get("tier")),
        "description": a.get("description", ""),
        "approver_roles": list(a.get("approver_roles") or []),
        "required_entities": [str(e) for e in (a.get("required_entities") or [])],
    }


def required_entities(action_type: str) -> list[str]:
    """Entities whose people must sign off (cross-entity actions); [] if no entity rule."""
    return get_action(action_type)["required_entities"]


def tier_info(tier: int) -> dict:
    t = load_policy()["tiers"].get(int(tier))
    if t is None:
        raise KeyError(f"Unknown tier: {tier}")
    return {"tier": int(tier), "name": t.get("name"), "signoffs": t.get("signoffs"),
            "description": t.get("description", "")}


def required_signoffs(action_type: str) -> int | None:
    """Number of distinct human approvals needed; None for prohibited (Tier 3)."""
    s = tier_info(get_action(action_type)["tier"])["signoffs"]
    return None if s is None else int(s)


def is_prohibited(action_type: str) -> bool:
    return get_action(action_type)["tier"] >= 3


def min_reason_length() -> int:
    return int(load_policy().get("min_reason_length", 15))


def canary_visible_roles() -> list[str]:
    return list(load_policy().get("canary_visible_roles") or [])


def role_label(role: str) -> str:
    r = load_policy()["roles"].get(role) or {}
    return r.get("label", role)


def is_human_role(role: str) -> bool:
    r = load_policy()["roles"].get(role)
    return bool(r and r.get("human"))
