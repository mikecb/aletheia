"""Controls, and proposing changes to a risk."""

from datetime import timedelta

import numpy as np
import pytest

from aletheia import inference, simulation
from aletheia.model import AletheiaError, Beliefs, Control, Evidence, Range, Settings
from aletheia.service import Service
from tests.conftest import FREQ, MAG, add_risk, agent, person

S = Settings(trials=40_000)
SECOND_REGION = {
    "name": "Second region",
    "factor": "frequency",
    "reduction": {"low": 0.4, "high": 0.6},
    "reliability": {"low": 0.97, "high": 0.999},
}


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def eal(company, key="outage", who="pat"):
    return int(company.service.get_risk(agent(who), company.risks[key])["eal"])


def accepted(company, control=SECOND_REGION, key="c", risk="outage", **kw):
    """Record a control as Pat's agent and accept it."""
    s = company.service
    out = s.record_control(
        agent("pat"), company.risks[risk], "new control", key, control=control, **kw
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "agreed", f"d-{key}")
    (control,) = [
        c
        for c in s.get_risk(agent("pat"), company.risks[risk])["controls"]
        if c["name"] == out["control"]["name"]
    ]
    return control


def beliefs():
    return Beliefs(
        frequency=inference.fit_gamma(Range(low=0.5, high=3)),
        magnitude=inference.fit_lognormal(Range(low=20_000, high=600_000), 4),
    )


def control(factor="frequency", included=False, **kw):
    reduction, reliability = Range(low=0.4, high=0.6), Range(low=0.9, high=0.99)
    c = Control(
        id="c",
        risk_id="r",
        name="c",
        factor=factor,
        reduction_range=reduction,
        reduction=inference.fit_beta(reduction),
        reliability_range=reliability,
        reliability=Service._reliability_prior(reliability),
        included_in_estimate=included,
        created_by="t",
        created_at="2026-01-01T00:00:00+00:00",
        **kw,
    )
    return c.model_copy(update={"baseline": inference.control_effect(c)})


# --- the arithmetic ---------------------------------------------------------


def test_a_control_removes_about_its_expected_share():
    plain = simulation.simulate_risk("r", beliefs(), [], {}, S)
    c = control()
    share = inference.control_effect(c)
    assert share == pytest.approx(0.5 * 0.95, abs=0.02)
    fewer = simulation.simulate_risk("r", beliefs(), [], {}, S, (c,))
    assert fewer.events.mean() == pytest.approx(plain.events.mean() * (1 - share), rel=0.03)
    assert (fewer.events <= plain.events).all()
    smaller = simulation.simulate_risk("r", beliefs(), [], {}, S, (control("magnitude"),))
    assert np.array_equal(smaller.events, plain.events)  # as often, but cheaper
    assert smaller.loss.mean() == pytest.approx(plain.loss.mean() * (1 - share), rel=0.03)


def test_a_control_already_in_the_estimate_counts_only_when_it_changes():
    plain = simulation.simulate_risk("r", beliefs(), [], {}, S)
    c = control(included=True)
    same = simulation.simulate_risk("r", beliefs(), [], {}, S, (c,))
    assert same.events.mean() == pytest.approx(plain.events.mean(), rel=0.03)
    assert inference.control_multiplier(c) == pytest.approx(1.0)
    failed_drills = Evidence(
        id="e",
        factor="probability",
        observations={"tests": 20, "failures": 16},
        summary="",
        submitted_by="t",
        recorded_at="2026-02-01T00:00:00+00:00",
    )
    failing = c.model_copy(update={"evidence": [failed_drills]})
    worse = simulation.simulate_risk("r", beliefs(), [], {}, S, (failing,))
    assert worse.events.mean() > 1.3 * plain.events.mean()
    assert inference.control_multiplier(failing) > 1.3


# --- recording controls -----------------------------------------------------


def test_a_new_control_lowers_the_risk_once_its_owner_agrees(company):
    s, rid = company.service, company.risks["outage"]
    before = eal(company)
    out = s.record_control(
        agent("ceo"), rid, "Agreed in the architecture review.", "c1", control=SECOND_REGION
    )
    assert out["outcome"] == "proposed" and out["awaiting"] == "pat"
    assert int(out["effect"]["eal"]["after"]) < int(out["effect"]["eal"]["before"])
    assert eal(company) == before and s.get_risk(agent("pat"), rid)["controls"] == []
    (item,) = s.list_my_actions(agent("pat"))["actions"]
    assert item["title"] == "Record control 'Second region' on: Regional outage"
    assert item["control"]["acts_on"] == "frequency"
    assert (
        err(s.decide_proposal, agent("ceo"), out["proposal_id"], "accept", "r", "d0").code
        == "not_permitted_for_tier"
    )
    done = s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "yes", "d1")
    assert done["effect"]["eal"]["after"] == out["effect"]["eal"]["after"]
    (shown,) = s.get_risk(agent("pat"), rid)["controls"]
    assert shown["expected_share_removed"] == pytest.approx(0.49, abs=0.02)
    assert eal(company) == pytest.approx(before * (1 - shown["expected_share_removed"]), rel=0.1)
    # The belief about the risk itself has not moved; the control sits on top of it.
    chain = s.get_estimate_history(agent("pat"), rid, "frequency")["chain"]
    assert len(chain) == 1
    assert s.verify()["consistent"]


def test_test_results_apply_at_once_and_a_failing_control_raises_exposure(company):
    s, rid = company.service, company.risks["outage"]
    c = accepted(company)
    with_control = eal(company)
    out = s.record_control(
        agent("ceo"),
        rid,
        "Failover drill: it did not fail over.",
        "t1",
        control_id=c["control_id"],
        tests={"tests": 6, "failures": 5},
        source={"ref": "drill-2027-01"},
    )
    assert out["outcome"] == "applied"
    assert out["control"]["reliability"]["now"] < 0.9 < c["reliability"]["now"]
    assert out["control"]["reliability"] | {"now": 0} == {
        "stated": {"low": 0.97, "high": 0.999, "most_likely": None, "confidence": 0.9},
        "now": 0,
        "tests_recorded": 6,
        "failures_recorded": 5,
    }
    assert eal(company) > with_control
    assert (
        err(
            s.record_control,
            agent("pat"),
            rid,
            "again",
            "t2",
            control_id=c["control_id"],
            tests={"tests": 6, "failures": 5},
            source={"ref": "drill-2027-01"},
        ).code
        == "conflict"
    )
    s.record_control(
        agent("pat"),
        rid,
        "Fixed and re-tested.",
        "t3",
        control_id=c["control_id"],
        tests={"tests": 200, "failures": 0},
    )
    assert eal(company) < with_control * 1.05


def test_recording_a_control_that_was_always_there_changes_nothing_at_first(company):
    s, rid = company.service, company.risks["outage"]
    before = eal(company)
    c = accepted(company, SECOND_REGION | {"included_in_estimate": True})
    assert c["already_in_the_estimate"] is True
    assert eal(company) == pytest.approx(before, rel=0.06)
    s.record_control(
        agent("pat"),
        rid,
        "It has stopped working.",
        "t1",
        control_id=c["control_id"],
        tests={"tests": 10, "failures": 9},
    )
    assert eal(company) > 1.3 * before


def test_changing_and_removing_a_control_go_to_the_owner(company):
    s, rid = company.service, company.risks["outage"]
    before = eal(company)
    c = accepted(company)
    s.record_control(
        agent("pat"),
        rid,
        "drill",
        "t",
        control_id=c["control_id"],
        tests={"tests": 4, "failures": 0},
    )
    weaker = s.record_control(
        agent("ceo"),
        rid,
        "It covers less than we thought.",
        "c2",
        control_id=c["control_id"],
        control={"reduction": {"low": 0.1, "high": 0.2}},
    )
    assert weaker["outcome"] == "proposed" and weaker["control"]["name"] == "Second region"
    with_control = eal(company)
    s.decide_proposal(agent("pat"), weaker["proposal_id"], "accept", "ok", "d2")
    assert with_control < eal(company) < before
    (shown,) = s.get_risk(agent("pat"), rid)["controls"]
    assert shown["reliability"]["tests_recorded"] == 4  # its test history is kept

    gone = s.record_control(
        agent("pat"), rid, "Decommissioned.", "c3", control_id=c["control_id"], remove=True
    )
    (item,) = s.list_my_actions(agent("pat"))["actions"]
    assert item["title"].startswith("Remove control 'Second region'")
    s.decide_proposal(agent("pat"), gone["proposal_id"], "accept", "ok", "d3")
    assert eal(company) == before and s.get_risk(agent("pat"), rid)["controls"] == []
    assert (
        err(
            s.record_control,
            agent("pat"),
            rid,
            "x",
            "t9",
            control_id=c["control_id"],
            tests={"tests": 1, "failures": 0},
        ).code
        == "not_found"
    )


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({}, "give one of"),
        ({"control": SECOND_REGION, "remove": True}, "give one of"),
        ({"tests": {"tests": 3, "failures": 0}}, "which control"),
        ({"remove": True}, "which control"),
        ({"control": {"factor": "frequency", "reduction": {"low": 0.1, "high": 0.2}}}, "name"),
        ({"control": SECOND_REGION | {"factor": "morale"}}, "factor is"),
        ({"control": SECOND_REGION | {"factor": "vulnerability"}}, "no vulnerability factor"),
        ({"control": SECOND_REGION | {"reduction": {"low": 0.5, "high": 1.5}}}, "between 0 and 1"),
        ({"control": SECOND_REGION | {"reduction": None}}, "reduction"),
        ({"control": SECOND_REGION | {"strength": 9}}, "unknown field"),
        ({"control": "a firewall"}, "an object"),
    ],
)
def test_malformed_controls_are_refused(company, kw, needle):
    s = company.service
    e = err(s.record_control, agent("pat"), company.risks["outage"], "r", "k", **kw)
    assert e.code == "invalid_input" and needle in e.message
    assert company.store.read().controls == {} and company.store.read().proposals.keys() <= set(
        p for p, v in company.store.read().proposals.items() if v.status != "pending"
    )


def test_bad_test_results_and_other_refusals(company):
    s, rid = company.service, company.risks["outage"]
    c = accepted(company)
    for bad in (
        {"tests": 0, "failures": 0},
        {"tests": 3, "failures": 4},
        {"tests": 2.5, "failures": 1},
        {"tests": 3},
    ):
        assert (
            err(
                s.record_control,
                agent("pat"),
                rid,
                "r",
                f"t{bad}",
                control_id=c["control_id"],
                tests=bad,
            ).code
            == "invalid_input"
        )
    assert (
        err(s.record_control, agent("dee"), rid, "r", "x", control=SECOND_REGION).code
        == "not_found"
    )
    assert (
        err(
            s.record_control,
            agent("pat"),
            company.risks["supplier"],
            "r",
            "y",
            control_id=c["control_id"],
            tests={"tests": 1, "failures": 0},
        ).code
        == "not_found"
    )
    intangible = add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="integrity",
        frequency={"low": 0.001, "high": 0.02},
    )
    assert (
        "intangible"
        in err(
            s.record_control,
            agent("pat"),
            intangible,
            "r",
            "z",
            control=SECOND_REGION | {"factor": "magnitude"},
        ).message
    )


def test_observations_made_behind_a_control_are_scaled(company):
    s, rid = company.service, company.risks["outage"]
    start = company.store.read().risks[rid].priors.frequency
    c = accepted(company)
    share = c["expected_share_removed"]
    company.store.clock.now += timedelta(days=60)
    s.tick()
    step = s.get_estimate_history(agent("pat"), rid, "frequency")["chain"][-1]
    years = step["observations"]["years"]
    # A quiet period behind a control that removes half the events is worth
    # half as much evidence about how often the risk itself arises.
    assert step["scaled_for_controls_by"] == pytest.approx(1 - share, abs=1e-3)
    assert step["belief"]["rate"] == pytest.approx(start.rate + years * (1 - share), rel=1e-3)
    # A loss that got through a control on its size was a bigger loss without it.
    damper = accepted(
        company,
        {
            "name": "Insurance excess cap",
            "factor": "magnitude",
            "reduction": {"low": 0.4, "high": 0.6},
        },
        key="m",
    )
    s.report_loss_event(
        person("pat"),
        "loss",
        company.store.clock.now.date().isoformat(),
        "Outage",
        "seen",
        "l",
        risk_id=rid,
        cost=100_000,
    )
    cost = s.get_estimate_history(agent("pat"), rid, "magnitude")["chain"][-1]
    assert cost["observations"] == {"costs": [100_000]}
    assert cost["scaled_for_controls_by"] == pytest.approx(
        1 - damper["expected_share_removed"], abs=1e-3
    )
    assert s.verify()["consistent"]


def test_controls_in_what_ifs_and_decisions(company):
    s, rid = company.service, company.risks["outage"]
    before = s.get_scope(agent("pat"))
    out = s.what_if(
        agent("pat"),
        company.platform,
        [{"type": "add_control", "risk_id": rid, "control": SECOND_REGION}],
    )
    assert int(out["scopes"][0]["after"]["eal"]) < int(before["eal"])
    assert s.get_scope(agent("pat")) == before and company.store.read().controls == {}

    proposed = s.propose_decision(
        agent("pat"),
        company.platform,
        "Build a second region",
        [{"type": "add_control", "risk_id": rid, "control": SECOND_REGION}],
        "resilience",
        "p",
        expected_gain={"low": 0, "high": 200_000},
    )
    predicted = proposed["effect"][0]["eal"]["after"]
    taken = s.decide_decision(agent("pat"), proposed["decision_id"], "take", "go", "t")
    assert len(taken["controls_added"]) == 1
    assert s.get_scope(agent("pat"))["eal"] == predicted  # exactly as shown beforehand
    (cid,) = taken["controls_added"]

    undo = s.what_if(
        agent("pat"), company.platform, [{"type": "remove_control", "control_id": cid}]
    )
    assert undo["scopes"][0]["after"]["eal"] == before["eal"]
    removal = s.propose_decision(
        agent("pat"),
        company.platform,
        "Close the second region",
        [{"type": "remove_control", "control_id": cid}],
        "cost",
        "p2",
    )
    s.decide_decision(agent("pat"), removal["decision_id"], "take", "go", "t2")
    assert s.get_scope(agent("pat"))["eal"] == before["eal"]
    for bad in (
        [{"type": "remove_control", "control_id": "ctl_none"}],
        [{"type": "add_control", "risk_id": company.risks["leak"], "control": SECOND_REGION}],
    ):
        assert err(
            s.propose_decision, agent("pat"), company.platform, "x", bad, "r", "bad"
        ).code in ("not_found", "invalid_input")


def test_which_agents_may_record_controls(company):
    s, rid = company.service, company.risks["outage"]
    c = accepted(company)
    updater = s.start_job(s.create_job("update", company.platform, "q")["job_id"])
    finder = s.start_job(s.create_job("discovery", company.platform, "q")["job_id"])
    tested = s.record_control(
        updater,
        rid,
        "From the drill report.",
        "t",
        control_id=c["control_id"],
        tests={"tests": 3, "failures": 1},
    )
    assert tested["outcome"] == "applied"
    suggested = s.record_control(
        updater,
        rid,
        "Mentioned in the runbook.",
        "c",
        control={"name": "Runbook", "factor": "magnitude", "reduction": {"low": 0.05, "high": 0.2}},
    )
    assert suggested["outcome"] == "proposed"  # the owner decides, not the agent
    assert (
        err(s.decide_proposal, updater, suggested["proposal_id"], "accept", "r", "d").code
        == "not_permitted_for_tier"
    )
    assert (
        err(s.record_control, finder, rid, "r", "x", control=SECOND_REGION).code
        == "not_permitted_for_tier"
    )


def test_control_changes_are_explained(company):
    s, rid = company.service, company.risks["outage"]
    start = company.store.clock().isoformat()
    c = accepted(company)
    s.record_control(
        agent("pat"),
        rid,
        "drill",
        "t",
        control_id=c["control_id"],
        tests={"tests": 5, "failures": 4},
    )
    why = s.explain_change(agent("pat"), company.platform, start)
    assert [(e["cause"], e["what"]) for e in why["events"]] == [
        ("decisions", "control changed: Second region"),
        ("new_information", "control tested"),
    ]
    assert int(why["events"][0]["eal_change"]) < 0 < int(why["events"][1]["eal_change"])


# --- changes to a risk ------------------------------------------------------


def test_a_risk_can_be_changed_or_retired_by_proposal(company):
    s, rid = company.service, company.risks["outage"]
    before = s.get_scope(agent("pat"))
    out = s.propose_risk_change(
        agent("ceo"),
        rid,
        "It also depends on the economy.",
        "c1",
        changes={
            "description": "Loss of the primary region.",
            "drivers": [{"driver_id": "drv_recession", "frequency_multiplier": 2.0}],
        },
    )
    assert out["outcome"] == "proposed" and out["awaiting"] == "pat"
    assert int(out["effect"]["eal"]["after"]) > int(out["effect"]["eal"]["before"])
    assert s.get_scope(agent("pat")) == before
    (item,) = s.list_my_actions(agent("pat"))["actions"]
    assert item["title"] == "Change: Regional outage" and "drivers" in item["change"]
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "fair", "d1")
    risk = s.get_risk(agent("pat"), rid)
    assert risk["untrusted_description"] == "Loss of the primary region."
    assert risk["drivers"] == [
        {
            "driver_id": "drv_recession",
            "frequency_multiplier": 2.0,
            "requires": False,
            "severity_multiplier": None,
            "strikes": None,
        }
    ]
    assert s.get_scope(agent("pat"))["eal"] == out["effect"]["eal"]["after"]

    retire = s.propose_risk_change(agent("pat"), rid, "We left that region.", "c2", retire=True)
    rejected = s.propose_risk_change(agent("pat"), rid, "typo", "c3", changes={"title": "Outage"})
    s.decide_proposal(agent("pat"), rejected["proposal_id"], "reject", "no", "d2")
    s.decide_proposal(agent("pat"), retire["proposal_id"], "accept", "yes", "d3")
    assert [r["title"] for r in s.list_risks(agent("pat"), company.platform)["risks"]] == [
        "Supplier compromise"
    ]
    assert int(s.get_scope(agent("pat"))["eal"]) < int(before["eal"])
    assert err(s.propose_risk_change, agent("pat"), rid, "r", "c4", retire=True).code == "conflict"
    assert (
        err(
            s.submit_evidence,
            agent("pat"),
            rid,
            "observed",
            "x",
            [{"factor": "frequency", "observations": {"events": 1, "years": 1}}],
            "r",
            "e",
        ).code
        == "conflict"
    )
    assert s.verify()["consistent"]


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({}, "one of them"),
        ({"changes": {"title": "x"}, "retire": True}, "one of them"),
        ({"changes": {"frequency": FREQ}}, "challenge_estimate"),
        ({"changes": {"magnitude": MAG}}, "challenge_estimate"),
        ({"changes": {"scope_id": "elsewhere"}}, "moved with its scope"),
        (
            {"changes": {"drivers": [{"driver_id": "drv_none", "frequency_multiplier": 2}]}},
            "unknown driver",
        ),
        ({"changes": {"apportionment": {"a": 0.4, "b": 0.4}}}, "sum to 1"),
        ({"changes": {"arises_from": None}}, "arises_from"),
    ],
)
def test_malformed_risk_changes_are_refused(company, kw, needle):
    e = err(
        company.service.propose_risk_change, agent("pat"), company.risks["outage"], "r", "k", **kw
    )
    assert e.code == "invalid_input" and needle in e.message
