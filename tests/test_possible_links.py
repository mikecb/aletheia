"""Prompts for links that may be missing: risks that depend on one system
and share no cause (DESIGN 10.12)."""

import pytest

from aletheia.model import AletheiaError
from aletheia.state import fold
from tests.conftest import agent, person
from tests.test_nomos_catalog import catalog  # noqa: F401
from tests.test_nomos_feeds import publisher  # noqa: F401


def change(company, risk, key, who="pat", **changes):
    s = company.service
    out = s.propose_risk_change(
        agent(who), company.risks[risk], "per the catalog", key, changes=changes
    )
    return s.decide_proposal(agent(who), out["proposal_id"], "accept", "ok", f"{key}-ok")


def prompts(company, who="rita"):
    actions = company.service.list_my_actions(agent(who))["actions"]
    return [a for a in actions if a["type"] == "review_possible_link"]


def test_risks_on_one_system_that_share_no_cause_are_offered(company, catalog):  # noqa: F811
    s = company.service
    outage, supplier, leak = (company.risks[k] for k in ("outage", "supplier", "leak"))
    change(company, "outage", "a", systems=["sys_A"])
    assert prompts(company) == []  # one risk on it
    change(company, "supplier", "b", systems=["sys_A"])
    (item,) = prompts(company)
    assert (item["system_id"], item["title"]) == ("sys_A", "Payments")
    (pair,) = item["pairs"]
    assert pair["risk_ids"] == sorted([outage, supplier]) and item["pairs_not_shown"] == 0
    assert {r["depends_through"] for r in pair["risks"]} == {"system"}
    assert prompts(company, "pat") == []  # the risk function's question

    # A third risk on it, in another scope: every pair that shares nothing.
    change(company, "leak", "c", who="dee", systems=["sys_A"])
    (item,) = prompts(company)
    assert len(item["pairs"]) == 3

    # One raising the other settles a pair.
    change(company, "outage", "d", raises=[{"risk_id": supplier, "frequency_multiplier": 2.0}])
    (item,) = prompts(company)
    assert sorted([outage, supplier]) not in [p["risk_ids"] for p in item["pairs"]]
    assert len(item["pairs"]) == 2

    # So does a cause both are linked to, and so does saying there is none.
    change(
        company, "leak", "e", who="dee",
        drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 1.5}],
    )  # fmt: skip
    (item,) = prompts(company)
    assert [p["risk_ids"] for p in item["pairs"]] == [sorted([outage, leak])]
    for who, bad, why, code in (
        ("pat", [outage, leak], "unrelated", "not_permitted_for_tier"),
        ("rita", [outage], "unrelated", "invalid_input"),
        ("rita", [outage, outage], "unrelated", "invalid_input"),
        ("rita", [outage, leak], " ", "invalid_input"),
        ("rita", [outage, "risk_nobody"], "unrelated", "not_found"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.mark_risks_independent(agent(who), bad, why, f"bad:{who}:{bad}:{why}")
        assert e.value.code == code
    out = s.mark_risks_independent(
        person("rita"), [leak, outage], "a region down and a leak have no common cause", "ind"
    )
    assert out["risk_ids"] == sorted([outage, leak]) and out["marked_independent"] is True
    assert prompts(company) == []
    s.mark_risks_independent(person("rita"), [outage, leak], "again", "ind-2")  # once
    assert fold(company.store.entries()).independent_risks == ["|".join(sorted([outage, leak]))]
    assert s.verify()["consistent"]


def test_a_control_on_the_system_counts_as_depending_on_it(company, catalog):  # noqa: F811
    s = company.service
    change(company, "outage", "a", systems=["sys_B"])
    out = s.record_control(
        agent("pat"), company.risks["supplier"], "a control on the ledger", "c1",
        control={"name": "Ledger reconciliation", "factor": "frequency", "systems": ["sys_B"],
                 "reduction": {"low": 0.2, "high": 0.4},
                 "reliability": {"low": 0.8, "high": 0.95}},
    )  # fmt: skip
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "c1-ok")
    (item,) = prompts(company)
    ways = {r["risk_id"]: r["depends_through"] for r in item["pairs"][0]["risks"]}
    assert ways == {company.risks["outage"]: "system", company.risks["supplier"]: "control"}
