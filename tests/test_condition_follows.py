"""A condition inside the company that follows a driver (DESIGN 10.7)."""

from datetime import UTC, datetime

import numpy as np
import pytest

from aletheia import exposure as exp
from aletheia import simulation
from aletheia.model import AletheiaError, Condition, ConditionDriver, Driver, Settings
from aletheia.state import RegisterState
from tests.conftest import agent, person
from tests.test_conditions import STAFFING, condition, outage_eal, weakened_control

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _condition(**extra) -> Condition:
    return Condition(
        id="c",
        name="Tests are gamed",
        scope_id="s",
        bands=["usual", "gamed", "blind"],
        chances=[0.7, 0.2, 0.1],
        created_by="rita",
        created_at=NOW,
        **extra,
    )


def _state(multiplier: float | None, trials: int = 200_000, **driver) -> RegisterState:
    follows = [ConditionDriver(driver_id="d", odds_multiplier=multiplier)] if multiplier else []
    return RegisterState(
        as_of=NOW,
        settings=Settings(trials=trials),
        drivers={"d": Driver(**({"id": "d", "name": "Powerful AI", "probability": 0.3} | driver))},
        conditions={"c": _condition(follows=follows)},
    )


def test_a_driver_shifts_the_bands_by_the_stated_odds_and_only_when_present():
    plain, following = exp.World(_state(None)), exp.World(_state(3.0))
    present = following.driver("d")
    before, after = plain.band("c"), following.band("c")
    # Without the driver the draw is exactly what it was.
    assert np.array_equal(before[~present], after[~present])
    # With it, the odds of each band after the first are three times what
    # they were: 0.7, 0.6, 0.3 over 1.6.
    shares = np.bincount(after[present], minlength=3) / present.sum()
    assert shares == pytest.approx([0.7 / 1.6, 0.6 / 1.6, 0.3 / 1.6], abs=0.01)
    # The same draw against shifted chances: no trial moves to a better band.
    assert np.all(after >= before)


def test_a_multiplier_of_one_changes_nothing_and_a_smaller_one_improves():
    plain = exp.World(_state(None, 20_000)).band("c")
    assert np.array_equal(exp.World(_state(1.0, 20_000)).band("c"), plain)
    assert np.all(exp.World(_state(0.2, 20_000)).band("c") <= plain)


def test_no_shift_without_the_driver_at_any_rate():
    """With a driver that is never present, a condition that follows it is
    out of its usual band exactly as often as one that follows nothing: the
    false-positive rate of the link is zero."""
    plain = exp.World(_state(None, 50_000)).band("c")
    never = exp.World(_state(10.0, 50_000, probability=0.0)).band("c")
    assert np.array_equal(plain, never)


def test_a_measured_condition_is_in_its_measured_band_this_year_whatever_the_driver():
    state = _state(5.0, 5_000)
    state.conditions["c"].state = 0
    assert not exp.World(state).band("c").any()


def test_over_a_horizon_a_condition_follows_a_driver_that_arrives_and_stays():
    state = _state(6.0, 40_000, probability=0.1, persistent=True)
    world, out_of_usual, present = None, [], []
    for year in range(1, 9):
        world = exp.World(state, year, world)
        world.settle(["d"])
        present.append(world.driver("d").mean())
        out_of_usual.append((world.band("c") > 0).mean())
    assert present == sorted(present) and present[-1] > 0.5
    assert out_of_usual[-1] > out_of_usual[0] + 0.15
    # In the last year, far likelier where it has arrived than where it has not.
    arrived = world.driver("d")
    assert (world.band("c")[arrived] > 0).mean() > (world.band("c")[~arrived] > 0).mean() + 0.2


def test_the_signature_changes_with_what_it_follows():
    drivers = _state(None).drivers
    a = simulation.condition_signature(_condition(), drivers)
    b = simulation.condition_signature(
        _condition(follows=[ConditionDriver(driver_id="d", odds_multiplier=2)]), drivers
    )
    c = simulation.condition_signature(
        _condition(follows=[ConditionDriver(driver_id="d", odds_multiplier=3)]), drivers
    )
    assert a != b != c


def test_following_names_a_known_driver_once(company):
    with pytest.raises(AletheiaError, match="unknown driver 'drv_nope' in follows"):
        condition(company, follows=[{"driver_id": "drv_nope", "odds_multiplier": 2}])
    twice = [{"driver_id": "drv_recession", "odds_multiplier": 2}] * 2
    with pytest.raises(AletheiaError, match="follows names each driver once"):
        condition(company, key="twice", follows=twice)
    with pytest.raises(AletheiaError):
        condition(
            company, key="zero", follows=[{"driver_id": "drv_recession", "odds_multiplier": 0}]
        )


def test_controls_fail_in_the_years_the_driver_is_present(company):
    """A control weakened by a condition is worth less once the condition
    follows a driver, and the views say why."""
    s = company.service
    condition(company, control_odds={"stretched": 0.2, "critical": 0.05})
    weakened_control(company, [{"condition_id": "cond_staffing"}])
    before = outage_eal(company)
    condition(
        company, key="follows", follows=[{"driver_id": "drv_recession", "odds_multiplier": 8}]
    )
    assert outage_eal(company) > before

    view = s.get_condition(agent("pat"), "cond_staffing")
    (follow,) = view["follows"]
    assert follow["name"] == "Recession" and follow["odds_multiplier"] == 8
    assert follow["chances_when_present"]["normal"] == pytest.approx(0.7 / 3.1, abs=1e-3)
    assert view["chances_this_year"]["normal"] < 0.7
    assert sum(view["chances_this_year"].values()) == pytest.approx(1, abs=1e-3)
    (driver,) = [d for d in s.list_drivers(agent("pat"))["drivers"] if d["name"] == "Recession"]
    assert driver["conditions_following_it"] == [
        {"condition_id": "cond_staffing", "name": STAFFING["name"], "odds_multiplier": 8}
    ]
    # Revising something else keeps what it follows; an empty list clears it.
    condition(company, key="stays", stays=0.4)
    assert s.get_condition(agent("pat"), "cond_staffing")["follows"]
    condition(company, key="clear", follows=[])
    assert "follows" not in s.get_condition(agent("pat"), "cond_staffing")
    assert outage_eal(company) == before


def test_an_agent_prepares_what_a_condition_follows(company):
    s = company.service
    condition(company)
    draft = s.draft_catalogue_change(
        agent("pat"),
        "condition",
        {"id": "cond_staffing", "follows": [{"driver_id": "drv_recession", "odds_multiplier": 2}]},
        "staff leave in a recession",
        "d1",
    )
    s.commit_draft(person("rita"), draft["draft_id"])
    assert s.get_condition(agent("pat"), "cond_staffing")["follows"][0]["odds_multiplier"] == 2
