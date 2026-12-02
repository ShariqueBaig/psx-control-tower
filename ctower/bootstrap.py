"""App bootstrap: create schema, seed governed config, register action handlers, record the policy hash.

Importing the module service files registers their approval handlers with ctower.core.approvals.
"""
from __future__ import annotations

import importlib
import os

from dotenv import load_dotenv

from ctower.core import db
from ctower.core.db import PROJECT_ROOT

_MODULES = [
    "ctower.core.config_registry",
    "ctower.core.system",
    "ctower.modules.surveillance.service",
    "ctower.modules.kyc.service",
    "ctower.modules.regulatory.service",
]

POLICY_MODULE = "system"
POLICY_ENTITY = ("policy", "config/policy.yaml")

_initialised = False
# (db path, policy sha256) pairs already recorded by this process: `policy_loaded` is written once
# per process per database, and again whenever the policy hash changes.
_policy_recorded: set[tuple[str, str]] = set()


def record_policy_fingerprint() -> dict:
    """Detective change control for config/policy.yaml.

    - If the file on disk no longer matches the loaded policy, reload it (what is enforced is what is
      recorded).
    - Audit `policy_loaded` {sha256, path, loaded_ts} once per process (per DB) or when the hash changes.
    - If the hash differs from the last `policy_loaded` in the audit log, also audit `policy_changed`
      {old_sha256, new_sha256}.

    This only DETECTS changes after the fact. Production would require signed policy releases
    (policy change approved through Tier-2 change control, signed, and the signature verified
    before load), so an unapproved policy could never be loaded in the first place.
    Returns the fingerprint.
    """
    from ctower.core import audit, policy

    fp = policy.policy_fingerprint()
    if policy.file_sha256() != fp["sha256"]:
        policy.reload_policy()
        fp = policy.policy_fingerprint()
    key = (str(db.get_db_path()), fp["sha256"])
    if key in _policy_recorded:
        return fp
    last = audit.list_events(event_type="policy_loaded", limit=1)
    old = (last[0].get("payload") or {}).get("sha256") if last else None
    if old and old != fp["sha256"]:
        audit.append("system", "system", POLICY_MODULE, "policy_changed", *POLICY_ENTITY,
                     {"old_sha256": old, "new_sha256": fp["sha256"], "path": fp["path"],
                      "note": "Policy file differs from the last recorded version (detective control)."})
    audit.append("system", "system", POLICY_MODULE, "policy_loaded", *POLICY_ENTITY,
                 {"sha256": fp["sha256"], "path": fp["path"], "loaded_ts": fp["loaded_ts"]})
    _policy_recorded.add(key)
    return fp


_SECRET_KEYS = (
    "OPENROUTER_API_KEY",
    "CTOWER_LLM_MODE",
    "CTOWER_MODEL_PRIMARY",
    "CTOWER_MODEL_FALLBACK",
    "CTOWER_DB",
)


def _load_streamlit_secrets() -> None:
    """Populate os.environ from Streamlit Cloud st.secrets when not already set."""
    try:
        import streamlit as st

        secrets = st.secrets
        for key in _SECRET_KEYS:
            if (os.environ.get(key) or "").strip():
                continue
            val = secrets.get(key)
            if val is not None and str(val).strip():
                os.environ[key] = str(val).strip()
    except Exception:
        pass


def init_app(reset: bool = False) -> None:
    global _initialised
    load_dotenv(PROJECT_ROOT / ".env")
    _load_streamlit_secrets()
    if reset:
        db.reset_db()
        _policy_recorded.clear()
    else:
        db.init_db()
    for name in _MODULES:
        importlib.import_module(name)
    from ctower.core import config_registry
    config_registry.seed_from_yaml()
    record_policy_fingerprint()
    _initialised = True
