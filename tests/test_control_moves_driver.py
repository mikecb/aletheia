"""A control that moves a shared driver (DESIGN 10.6)."""

from datetime import UTC, datetime

import numpy as np
import pytest

from aletheia import exposure as exp
from aletheia import inference, simulation
from aletheia.model import (
    AletheiaError,
    Condition,
    ConditionDriver,
    ControlCondition,
    Driver,
    DriverEffect,
    DriverLink,
    Evidence,
    Range,
    Risk,
    RiskSpec,
    Scope,
    Settings,
)
from aletheia.state import RegisterState
from tests.conftest import add_risk, agent
from tests.test_conditions import condition
from tests.test_controls import SECOND_REGION, control
from tests.test_horizon import arrival, present

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _state(multiplier: float | None, trials: int = 200_000, included=False) -> RegisterState:
    """One driver at 30% a year, a risk that depends on it, and a control on
    that risk that moves the driver."""
    state = RegisterState(as_of=NOW, settings=Settings(trials=trials))
    state.scopes["s"] = Scope(id="s", name="s", parent_id=None, owner="o")
    state.drivers["d"] = Driver(id="d", name="Arrival", probability=0.3)
    spec = RiskSpec(
        scope_id="s",
        title="r",
        origin="exogenous",
        frequency=Range(low=0.5, high=3),
        magnitude=Range(low=20_000, high=600_000),
        drivers=[DriverLink(driver_id="d", frequency_multiplier=4)],
    )
    state.risks["r"] = Risk(
        id="r", spec=spec, priors=inference.priors_from_spec(spec, state.settings), created_at=NOW
    )
    if multiplier is not None:
        state.controls["c"] = control(
            included=included,
            moves_drivers=[DriverEffect(driver_id="d", odds_multiplier=multiplier)],
            in_place_since=NOW,
        )
    return state


def test_a_control_multiplies_the_drivers_odds_in_the_years_it_works():
    state = _state(0.25)
    world = exp.World(state)
    on = world.driver("d")
    works = simulation.control_works(state.controls["c"], state.settings)
    assert 0.85 < works.mean() < 0.999
    # Where it works the odds are a quarter: 0.3/0.7 x 0.25, about 9.7%.
    assert on[works].mean() == pytest.approx(0.0968, abs=0.004)
    # Where it fails the driver is exactly as it was.
    plain = exp.World(_state(None)).driver("d")
    assert np.array_equal(on[~works], plain[~works])
    assert on[~works].mean() == pytest.approx(0.3, abs=0.02)
    # The same draw against lower odds: it never brings the driver on.
    assert not (on & ~plain).any()


def test_a_multiplier_of_one_moves_nothing():
    """The false-positive rate of the link: a control that says it leaves the
    driver alone changes no trial, and neither the risk's trials."""
    with_it, without = _state(1.0, 20_000), _state(None, 20_000)
    assert np.array_equal(exp.World(with_it).driver("d"), exp.World(without).driver("d"))
    # The control still acts on its own risk, so compare against the same
    # control with nothing to move.
    without.controls["c"] = with_it.controls["c"].model_copy(update={"moves_drivers": []})
    a, b = exp.Trials(with_it).risk("r"), exp.Trials(without).risk("r")
    assert np.array_equal(a.events, b.events)


def test_it_reaches_the_risk_through_the_driver_in_the_same_trials():
    state = _state(0.1, 50_000)
    bare = _state(None, 50_000)
    bare.controls["c"] = state.controls["c"].model_copy(update={"moves_drivers": []})
    moved, fixed = exp.Trials(state).risk("r"), exp.Trials(bare).risk("r")
    assert moved.events.mean() < 0.75 * fixed.events.mean()
    assert np.all(moved.events <= fixed.events)
    # A control that brings the driver on does the opposite.
    raised = exp.Trials(_state(5.0, 50_000)).risk("r")
    assert raised.events.mean() > fixed.events.mean()


def test_a_control_already_there_when_the_driver_was_estimated_moves_it_only_as_it_changes():
    state = _state(0.25, 200_000, included=True)
    assert exp.World(state).driver("d").mean() == pytest.approx(0.3, abs=0.01)
    # Once its tests show it failing, the driver it held back is likelier.
    c = state.controls["c"]
    tests = Evidence(
        id="e",
        factor="frequency",
        observations={"tests": 40, "failures": 30},
        summary="tests",
        submitted_by="t",
        recorded_at=NOW,
    )
    state.controls["c"] = c.model_copy(update={"evidence": [tests]})
    assert exp.World(state).driver("d").mean() > 0.4


def test_a_circle_is_found_and_described():
    state = _state(0.5, 1_000)
    assert exp.circle(state) is None
    state.conditions["k"] = Condition(
        id="k",
        name="Stretched",
        scope_id="s",
        bands=["usual", "bad"],
        chances=[0.8, 0.2],
        control_odds={"bad": 0.5},
        follows=[ConditionDriver(driver_id="d", odds_multiplier=2)],
        created_by="t",
        created_at=NOW,
    )
    assert exp.circle(state) is None
    state.controls["c"] = state.controls["c"].model_copy(
        update={"conditions": [ControlCondition(condition_id="k")]}
    )
    assert exp.circle(state) == (
        "driver Arrival depends on control c depends on condition Stretched "
        "depends on driver Arrival"
    )
    with pytest.raises(AletheiaError, match="depends on itself"):
        exp.World(state).driver("d")


# --- through the service ------------------------------------------------------

PACING = SECOND_REGION | {"name": "Pacing agreement"}


def _eal(company, risk="supplier", who="pat"):
    return int(company.service.get_risk(agent(who), company.risks[risk])["eal"])


def test_a_control_that_holds_a_driver_back_lowers_every_risk_behind_it(company):
    s = company.service
    before = _eal(company)
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "it works on the recession itself",
        "pace",
        control=PACING
        | {"moves_drivers": [{"driver_id": "drv_recession", "odds_multiplier": 0.3}]},
    )
    # Lowering a driver raises nobody's risk: the owner alone decides.
    assert out["also_awaiting"] == []
    (moved,) = out["effect_on_drivers"]
    assert moved["name"] == "Recession" and moved["odds_multiplier"] == 0.3
    assert moved["probability_in_a_year"]["after"] < moved["probability_in_a_year"]["before"]
    assert [r["risk_id"] for r in moved["risks"]] == [company.risks["supplier"]]
    assert _eal(company) == before
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:pace")
    assert _eal(company) < before

    risk = s.get_risk(agent("pat"), company.risks["supplier"])
    assert risk["drivers_moved_by_controls"] == [
        {
            "control": "Pacing agreement",
            "control_id": risk["drivers_moved_by_controls"][0]["control_id"],
            "on_risk": "Regional outage",
            "owner": "pat",
            "driver_id": "drv_recession",
            "driver": "Recession",
            "odds_multiplier": 0.3,
            "planned_for": None,
        }
    ]
    assert s.get_risk(agent("dee"), company.risks["leak"])["drivers_moved_by_controls"] == []
    (driver,) = [d for d in s.list_drivers(agent("pat"))["drivers"] if d["name"] == "Recession"]
    assert driver["probability_in_a_year"] < driver["probability_in_a_year_without_them"]
    assert driver["probability_in_a_year_without_them"] == pytest.approx(0.15, abs=0.02)
    assert driver["moved_by_controls"][0]["control"] == "Pacing agreement"
    (shown,) = [c for c in s.get_risk(agent("pat"), company.risks["outage"])["controls"]]
    assert shown["moves_drivers"] == [
        {"driver_id": "drv_recession", "odds_multiplier": 0.3, "name": "Recession"}
    ]
    # Removing it puts the driver back.
    gone = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "ended",
        "unpace",
        control_id=shown["control_id"],
        remove=True,
    )
    s.decide_proposal(agent("pat"), gone["proposal_id"], "accept", "ok", "ok:unpace")
    assert _eal(company) == before
    assert s.verify()["consistent"]


def test_raising_a_driver_needs_the_owners_of_what_depends_on_it(company):
    s = company.service
    theirs = add_risk(
        s,
        "dee",
        company.data,
        "Customers default",
        origin="exogenous",
        arises_from=None,
        drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 2.0}],
    )
    before = int(s.get_risk(agent("dee"), theirs)["eal"])
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "the cost of the defence",
        "raise",
        control=PACING | {"moves_drivers": [{"driver_id": "drv_recession", "odds_multiplier": 3}]},
    )
    assert out["also_awaiting"] == [{"scope": "Data", "owner": "dee"}]
    (moved,) = out["effect_on_drivers"]
    # Pat is shown that a risk of Dee's depends on it, not what it is.
    assert {"risk_id": theirs, "owner": "dee"} in moved["risks"]
    assert any(x.get("note") for x in moved["scopes"])
    part = s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:raise")
    assert part["status"] == "pending"
    assert int(s.get_risk(agent("dee"), theirs)["eal"]) == before
    s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "agreed", "ok:dee")
    assert int(s.get_risk(agent("dee"), theirs)["eal"]) > before


def test_malformed_moves_and_circles_are_refused(company):
    s = company.service

    def record(moves, key, **extra):
        return s.record_control(
            agent("pat"),
            company.risks["outage"],
            "x",
            key,
            control=PACING | {"moves_drivers": moves} | extra,
        )

    with pytest.raises(AletheiaError, match="unknown driver 'drv_nope'"):
        record([{"driver_id": "drv_nope", "odds_multiplier": 2}], "a")
    with pytest.raises(AletheiaError, match="names a driver twice"):
        record([{"driver_id": "drv_recession", "odds_multiplier": 2}] * 2, "b")
    with pytest.raises(AletheiaError, match="moves_drivers"):
        record([{"driver_id": "drv_recession", "odds_multiplier": 0}], "c")
    # A control weakened by a condition that follows the driver it moves.
    condition(
        company,
        control_odds={"stretched": 0.5},
        follows=[{"driver_id": "drv_recession", "odds_multiplier": 2}],
    )
    with pytest.raises(AletheiaError, match="depends on"):
        record(
            [{"driver_id": "drv_recession", "odds_multiplier": 0.5}],
            "d",
            conditions=[{"condition_id": "cond_staffing"}],
        )
    # And the other way round: the control first, then the condition.
    condition(company, key="unfollow", follows=[])
    out = record(
        [{"driver_id": "drv_recession", "odds_multiplier": 0.5}],
        "e",
        conditions=[{"condition_id": "cond_staffing"}],
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:e")
    with pytest.raises(AletheiaError, match="depends on"):
        condition(
            company, key="refollow", follows=[{"driver_id": "drv_recession", "odds_multiplier": 2}]
        )


def test_pacing_slows_an_arrival_over_the_horizon_from_when_it_is_in_place(company):
    s = company.service
    arrival(company, persistent=True)
    unpaced = present(company)
    planned_for = (company.store.clock.now.replace(year=company.store.clock.now.year + 2)).date()
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "a pause, from the year after next",
        "pace",
        control=PACING
        | {
            "planned_for": planned_for.isoformat(),
            "moves_drivers": [{"driver_id": "drv_arrival", "odds_multiplier": 0.2}],
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:pace")
    view = s.get_horizon(agent("pat"), company.platform)
    (driver,) = [d for d in view["drivers"] if d["driver_id"] == "drv_arrival"]
    paced = {int(y): p for y, p in driver["present_in_year"].items()}
    # Nothing in the first year, when the plan is not yet in place; less by
    # the fifth and tenth.
    assert paced[1] == unpaced[1]
    assert paced[5] < unpaced[5] - 0.05 and paced[10] < unpaced[10] - 0.05
    assert paced[1] < paced[5] < paced[10]
