"""Demo users (simulated login) and AI agent actors.

Production note: identities and roles would come from SSO/MFA + directory RBAC.
"""
from __future__ import annotations

AI_ROLE = "ai_agent"

DEMO_USERS: dict[str, dict] = {
    "u_sa1": {"name": "Ayesha Khan", "role": "surveillance_analyst", "entity": "PSX", "title": "Surveillance Analyst"},
    "u_sa2": {"name": "Bilal Ahmed", "role": "surveillance_analyst", "entity": "PSX", "title": "Surveillance Analyst"},
    "u_sh": {"name": "Farah Siddiqui", "role": "surveillance_head", "entity": "PSX", "title": "Head of Surveillance"},
    "u_ko": {"name": "Usman Tariq", "role": "kyc_officer", "entity": "NCCPL", "title": "KYC Officer"},
    "u_kh": {"name": "Zainab Malik", "role": "kyc_head", "entity": "NCCPL", "title": "Head of KYC Compliance"},
    "u_co": {"name": "Hamza Qureshi", "role": "compliance_officer", "entity": "PSX", "title": "Regulatory Compliance Officer"},
    "u_ro": {"name": "Maryam Javed", "role": "risk_officer", "entity": "NCCPL", "title": "Chief Risk Officer"},
    "u_sys": {"name": "Imran Shah", "role": "sys_admin", "entity": "Both", "title": "IT Security / System Admin"},
    "u_aud": {"name": "Sara Nadeem", "role": "auditor", "entity": "Both", "title": "Internal Auditor (read-only)"},
}

AGENT_ACTORS = {"agent:surveillance", "agent:kyc", "agent:regulatory"}

AGENT_USERS: dict[str, dict] = {
    "agent:surveillance": {"name": "AI Surveillance Agent", "role": AI_ROLE, "entity": "PSX", "title": "AI agent (draft only)"},
    "agent:kyc": {"name": "AI KYC Agent", "role": AI_ROLE, "entity": "NCCPL", "title": "AI agent (draft only)"},
    "agent:regulatory": {"name": "AI Regulatory Agent", "role": AI_ROLE, "entity": "Both", "title": "AI agent (draft only)"},
}


def is_agent(actor: str | None) -> bool:
    return bool(actor) and str(actor).startswith("agent:")


def get_user(uid: str | None) -> dict | None:
    """Human or AI actor record (with 'id'); None if unknown."""
    if uid is None:
        return None
    rec = DEMO_USERS.get(uid) or AGENT_USERS.get(uid)
    if rec is None:
        return None
    return {"id": uid, **rec}


def list_users(include_agents: bool = False) -> list[dict]:
    users = [{"id": uid, **rec} for uid, rec in DEMO_USERS.items()]
    if include_agents:
        users += [{"id": uid, **rec} for uid, rec in AGENT_USERS.items()]
    return users


def is_human(uid: str | None) -> bool:
    return uid in DEMO_USERS


def role_of(actor: str | None) -> str | None:
    """Role of a user / agent actor; 'ai_agent' for any agent:* actor; None if unknown."""
    u = get_user(actor)
    if u:
        return u["role"]
    if is_agent(actor):
        return AI_ROLE
    return None


def display_name(actor: str | None) -> str:
    u = get_user(actor)
    return u["name"] if u else str(actor)
