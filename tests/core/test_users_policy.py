import pytest

from ctower.core import policy, users


def test_demo_users_and_agents():
    assert users.get_user("u_sa1")["name"] == "Ayesha Khan"
    assert users.get_user("u_aud")["role"] == "auditor"
    assert len(users.DEMO_USERS) == 9
    a = users.get_user("agent:surveillance")
    assert a["role"] == "ai_agent" and "AI" in a["name"]
    assert users.is_agent("agent:kyc") and not users.is_agent("u_ko")
    assert users.role_of("agent:regulatory") == "ai_agent"
    assert users.role_of("u_ro") == "risk_officer"
    assert users.get_user("nobody") is None
    assert all(not users.is_agent(u["id"]) for u in users.list_users())


def test_policy_lookup():
    assert policy.required_signoffs("config.change_bundle") == 2
    assert policy.required_signoffs("surveillance.dismiss_alert") == 1
    assert policy.is_prohibited("settlement.release_funds")
    assert not policy.is_prohibited("kyc.mark_high_risk_edd")
    assert policy.required_signoffs("settlement.modify_margin") is None
    assert policy.tier_info(2)["signoffs"] == 2
    assert policy.min_reason_length() == 15
    assert set(policy.canary_visible_roles()) == {"auditor", "sys_admin"}
    with pytest.raises(KeyError):
        policy.get_action("does.not_exist")
    assert policy.load_policy(reload=True)["actions"]
