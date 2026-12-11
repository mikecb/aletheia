"""Harm classes defined by the risk function (DESIGN 5.5)."""

from __future__ import annotations

import pytest

from aletheia.model import AletheiaError
from tests.conftest import add_risk, agent, person

M = 1_000_000
FREEDOM = {
    "id": "loss_of_freedom",
    "name": "Loss of freedom",
    "description": "Power concentrated beyond recall.",
    "irreversible": True,
}


def _define(s, spec=FREEDOM, key="hc"):
    return s.set_harm_class(person("rita"), spec, "the stress test needs it", key)


def _classes(s):
    return {c["id"]: c for c in s.list_harm_classes(agent("pat"))["harm_classes"]}


def test_three_classes_are_defined_from_the_start(company):
    classes = _classes(company.service)
    assert list(classes) == ["life_and_safety", "licence_to_operate", "integrity"]
    assert all(c["status"] == "active" and c["active_risks"] == 0 for c in classes.values())


def test_a_risk_names_only_a_defined_class(company):
    s = company.service
    with pytest.raises(AletheiaError, match="unknown harm class 'loss_of_freedom'"):
        add_risk(s, "pat", company.platform, "Seizure of power", harm_class="loss_of_freedom")
    assert _define(s)["outcome"] == "defined"
    rid = add_risk(s, "pat", company.platform, "Seizure of power", harm_class="loss_of_freedom")
    risk = s.get_risk(agent("pat"), rid)
    assert risk["harm_class"] == "loss_of_freedom"
    # The class says its harm usually cannot be undone, so the risk does too.
    assert risk["irreversible"] is True
    assert _classes(s)["loss_of_freedom"]["active_risks"] == 1
    scope = s.get_scope(agent("pat"), company.platform)
    (row,) = scope["intangible_risks"]
    assert (row["harm_class"], row["harm_class_name"]) == ("loss_of_freedom", "Loss of freedom")


def test_a_risk_may_say_otherwise_than_its_class(company):
    s = company.service
    _define(s)
    rid = add_risk(
        s,
        "pat",
        company.platform,
        "A reversible one",
        harm_class="loss_of_freedom",
        irreversible=False,
    )
    assert s.get_risk(agent("pat"), rid)["irreversible"] is False


def test_only_the_risk_function_defines_a_class_and_in_person(company):
    s = company.service
    with pytest.raises(AletheiaError, match="only the risk function"):
        s.set_harm_class(person("pat"), FREEDOM, "why", "k1")
    with pytest.raises(AletheiaError, match="only a signed-in person"):
        s.set_harm_class(agent("rita"), FREEDOM, "why", "k2")
    with pytest.raises(AletheiaError, match="harm_class"):
        _define(s, FREEDOM | {"id": "Loss of Freedom"}, "k3")
    with pytest.raises(AletheiaError, match="another harm class is named"):
        _define(s, FREEDOM | {"name": "integrity"}, "k4")


def test_an_agent_prepares_a_class_for_the_risk_function_to_commit(company):
    s = company.service
    draft = s.draft_catalogue_change(agent("pat"), "harm_class", FREEDOM, "needed", "d1")
    assert draft["approver"] == "rita"
    assert "loss_of_freedom" not in _classes(s)
    s.commit_draft(person("rita"), draft["draft_id"])
    assert _classes(s)["loss_of_freedom"]["irreversible"] is True


def test_limits_are_held_for_defined_classes(company):
    s = company.service
    limits = {"eal": 100 * M, "tail": 400 * M, "intangible": {"loss_of_freedom": 0.01}}
    with pytest.raises(AletheiaError, match="'loss_of_freedom' is not one"):
        s.draft_budget_allocation(agent("ceo"), company.root, "why", "b1", limits=limits)
    _define(s)
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "why",
        "b2",
        limits=limits | {"irreversible": {"loss_of_freedom": 0.05}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    add_risk(s, "pat", company.platform, "Seizure of power", harm_class="loss_of_freedom")
    status = s.get_scope(agent("ceo"), company.root)["limits"]
    assert status["intangible:loss_of_freedom"]["limit"] == 0.01
    assert "irreversible:loss_of_freedom" in status
    (row,) = s.get_horizon(agent("ceo"), company.root)["harm_classes"]
    assert row["harm_class_name"] == "Loss of freedom"
    assert row["ten_year_limit_on_what_cannot_be_undone"] == 0.05


def test_a_class_in_use_is_retired_only_once_its_risks_and_limits_have_moved(company):
    s = company.service
    _define(s)
    rid = add_risk(s, "pat", company.platform, "Seizure of power", harm_class="loss_of_freedom")
    retire = {"id": "loss_of_freedom", "status": "retired"}
    with pytest.raises(AletheiaError, match="1 active risk is in Loss of freedom"):
        _define(s, retire, "r1")
    # Revising what it says is always possible, and keeps the rest.
    revised = _define(s, {"id": "loss_of_freedom", "description": "Reworded."}, "r2")
    assert revised["outcome"] == "revised"
    assert _classes(s)["loss_of_freedom"]["name"] == "Loss of freedom"
    prop = s.propose_risk_change(
        agent("pat"), rid, "moved to integrity", "m1", changes={"harm_class": "integrity"}
    )
    if prop.get("proposal_id"):
        s.decide_proposal(agent("pat"), prop["proposal_id"], "accept", "ok", "m2")
    assert s.get_risk(agent("pat"), rid)["harm_class"] == "integrity"
    assert _define(s, retire, "r3")["outcome"] == "retired"
    assert _classes(s)["loss_of_freedom"]["status"] == "retired"
    with pytest.raises(AletheiaError, match="unknown harm class"):
        add_risk(s, "pat", company.platform, "Another", harm_class="loss_of_freedom")
    # A retired class no longer has a measure of its own.
    assert "loss_of_freedom" not in {
        r["harm_class"] for r in s.get_scope(agent("pat"), company.platform)["intangible_risks"]
    }


def test_a_class_with_a_limit_held_is_not_retired(company):
    s = company.service
    _define(s)
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "why",
        "b1",
        limits={"eal": 100 * M, "tail": 400 * M, "intangible": {"loss_of_freedom": 0.01}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    with pytest.raises(AletheiaError, match="limits are held for Loss of freedom by Acme"):
        _define(s, {"id": "loss_of_freedom", "status": "retired"}, "r1")
