"""Agents proposing to the risk function's catalogue, and recording signals
(STACK 8): what was the CLI's alone, prepared by an agent and committed in
person, or recorded as a connector would."""

import pytest

from aletheia.model import AletheiaError, Principal
from tests.conftest import agent, person
from tests.test_conditions import STAFFING, VACANCY

DRIVER = {"id": "drv_war", "name": "War in the region", "range": {"low": 0.01, "high": 0.08}}


def by_agent(who: str) -> Principal:
    return Principal(id=who, agent="claude-laptop")


def test_an_agent_drafts_a_driver_and_the_risk_function_commits_it(company):
    s = company.service
    out = s.draft_catalogue_change(by_agent("pat"), "driver", DRIVER, "seen in three reports", "d1")
    # Rita is the only member of the risk function, so it waits for her.
    assert out["approver"] == "rita" and out["status"] == "waiting"
    assert out["link"] == f"http://localhost:8080/approvals#draft-{out['draft_id']}"
    assert out["would_set"]["driver"]["name"] == "War in the region"
    assert "drv_war" not in s.store.read().drivers
    draft = out["draft_id"]

    preview = s.preview_draft(person("rita"), draft)
    assert preview["would_do"]["set"] == "driver"
    assert preview["would_do"]["name"] == "War in the region"
    assert "prior" not in preview["would_do"]

    # Neither the agent, nor its person, nor anyone but the approver commits it.
    with pytest.raises(AletheiaError) as e:
        s.commit_draft(by_agent("rita"), draft)
    assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError):
        s.commit_draft(person("pat"), draft)

    done = s.commit_draft(person("rita"), draft)
    assert done["status"] == "committed" and done["driver_id"] == "drv_war"
    d = s.store.read().drivers["drv_war"]
    assert d.estimated_by == "rita" and d.prior is not None
    assert s.verify()["consistent"]
    # The draft was the agent's; the ledger says so.
    (drafted,) = [
        e
        for e in s.store.entries()
        if e.type == "draft_created" and e.payload["draft"]["id"] == draft
    ]


def test_a_condition_then_its_indicator_go_through_the_same_way(company):
    s = company.service
    cond = s.draft_catalogue_change(
        agent("pat"), "condition", STAFFING | {"scope_id": company.platform}, "rota gaps", "c1"
    )
    # An indicator for a condition not yet committed is refused at once.
    with pytest.raises(AletheiaError) as e:
        s.draft_catalogue_change(agent("pat"), "indicator", VACANCY, "measures it", "i0")
    assert "unknown condition" in e.value.message
    s.commit_draft(person("rita"), cond["draft_id"])
    assert s.store.read().conditions["cond_staffing"].bands == STAFFING["bands"]

    ind = s.draft_catalogue_change(agent("pat"), "indicator", VACANCY, "measures it", "i1")
    rival = s.draft_catalogue_change(
        agent("pat"),
        "indicator",
        VACANCY | {"id": "ind_other", "source_ref": "Other rate"},
        "another view",
        "i2",
    )
    assert s.commit_draft(person("rita"), ind["draft_id"])["indicator_id"] == "ind_vacancy"
    # Checked again when committed: the condition is now measured by another.
    assert (
        "already measured"
        in s.preview_draft(person("rita"), rival["draft_id"])["cannot_be_committed"]
    )
    with pytest.raises(AletheiaError) as e:
        s.commit_draft(person("rita"), rival["draft_id"])
    assert e.value.code == "stale_draft"
    assert s.commit_draft(person("rita"), rival["draft_id"], "decline")["status"] == "declined"
    assert s.verify()["consistent"]


def test_a_bad_draft_is_refused_and_the_approver_must_be_in_the_risk_function(company):
    s = company.service
    for what, spec, word in (
        ("budget", {}, "driver, condition, indicator or harm_class"),
        ("driver", {"id": "x", "name": "x", "prior": {}}, "not set directly"),
        ("condition", STAFFING | {"scope_id": "nowhere"}, "unknown scope"),
        ("condition", STAFFING | {"state": 1}, "indicator"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.draft_catalogue_change(agent("pat"), what, spec, "r", f"bad-{word}")
        assert word in e.value.message, e.value.message
    with pytest.raises(AletheiaError) as e:
        s.draft_catalogue_change(agent("pat"), "driver", DRIVER, "r", "b1", approver="pat")
    assert "not in the risk function" in e.value.message
    # Two members: the caller must say which, unless they are one.
    s.grant_role(person("ceo"), "ravi", "risk_function")
    with pytest.raises(AletheiaError) as e:
        s.draft_catalogue_change(agent("pat"), "driver", DRIVER, "r", "b2")
    assert "name the approver" in e.value.message and "ravi, rita" in e.value.message
    mine = s.draft_catalogue_change(agent("ravi"), "driver", DRIVER, "r", "b3")
    assert mine["approver"] == "ravi"


def test_an_agent_records_signals_on_a_scope_it_can_see(company):
    s = company.service
    signals = [
        {"id": "INC-7", "title": "Failover took 40 minutes in the drill"},
        {"id": "INC-8", "title": "Pager rota has two gaps in March", "kind": "incident"},
    ]
    out = s.record_signals(agent("pat"), company.platform, "drills", signals, "from the wiki", "s1")
    assert out == {"source": "reported:drills", "received": 2, "new": 2}
    again = s.record_signals(agent("pat"), company.platform, "drills", signals, "again", "s2")
    assert again["new"] == 0
    state = s.store.read()
    assert state.signals["reported:drills:INC-7"].scope_id == company.platform
    # Not a scope pat can see; and kept apart from the connectors' own names.
    with pytest.raises(AletheiaError) as e:
        s.record_signals(agent("pat"), company.data, "drills", signals, "r", "s3")
    assert e.value.code == "not_found"
    for bad, word in (
        ([], "at least one"),
        ([{"id": "x"}], "id and a title"),
        ([{"id": str(n), "title": "t"} for n in range(51)], "at most 50"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_signals(agent("pat"), company.platform, "x", bad, "r", f"bad-{word}")
        assert word in e.value.message
    # Planning picks them up like any other signal.
    s.plan_jobs()
    jobs = s.store.read().jobs.values()
    assert any("reported:drills:INC-7" in j.signal_ids for j in jobs)


def test_an_agent_drafts_a_role_grant_and_only_the_company_owner_commits_it(company):
    s = company.service
    # Only the owner's agent or the risk function's prepares one.
    with pytest.raises(AletheiaError) as e:
        s.draft_role_grant(by_agent("pat"), "amy", "audit", "joins audit", "g0")
    assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError) as e:
        s.draft_role_grant(by_agent("ceo"), "amy", "god", "joins audit", "g1")
    assert e.value.code == "invalid_input"
    with pytest.raises(AletheiaError) as e:  # a role held is not drafted again
        s.draft_role_grant(by_agent("ceo"), "rita", "risk_function", "again", "g2")
    assert e.value.code == "conflict"

    out = s.draft_role_grant(by_agent("rita"), "amy", "audit", "joins internal audit", "g3")
    assert out["approver"] == "ceo" and out["status"] == "waiting"
    assert out["roles_before"] == [] and out["roles_after"] == ["audit"]
    assert out["link"].endswith(f"/approvals#draft-{out['draft_id']}")
    assert "amy" not in s.store.read().roles
    [waiting] = [a for a in s.list_my_actions(person("ceo"))["actions"] if a.get("draft_id")]
    assert waiting["kind"] == "role_grant"
    preview = s.preview_draft(person("ceo"), out["draft_id"])
    assert preview["would_do"] == {"give": "amy", "the_role": "audit", "roles_now": []}

    with pytest.raises(AletheiaError) as e:
        s.commit_draft(by_agent("ceo"), out["draft_id"])
    assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError):  # the risk function cannot commit it
        s.commit_draft(person("rita"), out["draft_id"])
    done = s.commit_draft(person("ceo"), out["draft_id"])
    assert done["status"] == "committed" and done["role"] == "audit"
    assert s.store.read().roles["amy"] == ["audit"]
    assert s.verify()["consistent"]


def test_an_agent_drafts_the_diversification_credit_and_the_risk_function_commits_it(company):
    s = company.service
    with pytest.raises(AletheiaError) as e:
        s.draft_diversification(by_agent("ceo"), company.root, 1.5, "too much", "v0")
    assert e.value.code == "invalid_input"
    out = s.draft_diversification(by_agent("ceo"), company.root, 0.5, "measured on drivers", "v1")
    assert out["approver"] == "rita" and out["share_before"] is None
    assert out["would_set"]["share"] == 0.5
    assert company.root not in s.store.read().diversification

    preview = s.preview_draft(person("rita"), out["draft_id"])
    assert preview["would_do"]["scope"] == "Acme"
    assert preview["would_do"]["credit_share_after"] == 0.5

    with pytest.raises(AletheiaError) as e:
        s.commit_draft(by_agent("rita"), out["draft_id"])
    assert e.value.code == "not_permitted_for_tier"
    done = s.commit_draft(person("rita"), out["draft_id"])
    assert done["status"] == "committed" and done["share"] == 0.5
    assert s.store.read().diversification[company.root] == 0.5

    # Clearing it is drafted the same way.
    clear = s.draft_diversification(agent("rita"), company.root, None, "back to none", "v2")
    s.commit_draft(person("rita"), clear["draft_id"])
    assert company.root not in s.store.read().diversification
    assert s.verify()["consistent"]
