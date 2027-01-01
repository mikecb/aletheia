"""A link asked for as two chances, and a range on its strength
(DESIGN 10.12)."""

import numpy as np
import pytest

from aletheia import exposure as exp
from aletheia.model import AletheiaError, DriverInfluence, DriverLink
from tests.conftest import add_risk, agent, person


def test_a_link_said_as_two_frequencies_is_their_ratio():
    link = DriverLink(driver_id="d", frequency_with=1.5, frequency_without=0.5)
    assert link.frequency_multiplier == pytest.approx(3.0)
    assert DriverLink(
        driver_id="d", frequency_multiplier=3.0, frequency_with=3, frequency_without=1
    )
    ranged = DriverLink(driver_id="d", multiplier_range={"low": 2, "high": 8})
    assert ranged.frequency_multiplier == pytest.approx(4.0)  # the middle, as a ratio
    for bad in (
        {"frequency_with": 2.0},
        {"frequency_multiplier": 5.0, "frequency_with": 3, "frequency_without": 1},
        {"frequency_multiplier": 9.0, "multiplier_range": {"low": 2, "high": 8}},
        {"multiplier_range": {"low": 0, "high": 8}},
    ):
        with pytest.raises(ValueError):
            DriverLink(driver_id="d", **bad)


def test_an_influence_said_as_two_chances_is_the_ratio_of_their_odds():
    said = DriverInfluence(driver_id="d", chance_with=0.5, chance_without=0.2)
    assert said.odds_multiplier == pytest.approx(4.0)  # 1 to 1 against 1 to 4
    for bad in (
        {},
        {"chance_with": 0.5},
        {"odds_multiplier": 2, "chance_with": 0.5, "chance_without": 0.2},
    ):
        with pytest.raises(ValueError):
            DriverInfluence(driver_id="d", **bad)


def test_what_was_said_is_kept_and_the_product_is_shown_back(company):
    s = company.service
    s.set_driver(person("rita"), {"id": "drv_war", "name": "A war", "probability": 0.05}, "t", "w")
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "probability": 0.15,
         "influenced_by": [{"driver_id": "drv_war", "chance_with": 0.6, "chance_without": 0.15}]},
        "t", "r",
    )  # fmt: skip
    view = s.get_driver(agent("pat"), "drv_recession")
    (by,) = view["influenced_by"]
    assert by["chance_with"] == 0.6 and by["chance_without"] == 0.15
    assert by["odds_multiplier"] == pytest.approx(8.5)
    # Every influence present: the chance said for that year.
    assert view["chance_with_every_influence"] == pytest.approx(0.6, abs=1e-6)
    # Present in about 0.6 of the years the war is.
    t = exp.Trials(company.store.read())
    assert t.driver("drv_recession")[t.driver("drv_war")].mean() == pytest.approx(0.6, abs=0.12)

    rid = add_risk(
        s, "pat", company.platform, "Customers default", origin="exogenous", arises_from=None,
        frequency={"low": 0.5, "high": 2},
        drivers=[
            {"driver_id": "drv_recession", "frequency_with": 3, "frequency_without": 1},
            {"driver_id": "drv_war", "frequency_multiplier": 4},
        ],
    )  # fmt: skip
    risk = s.get_risk(agent("pat"), rid)
    first, second = risk["drivers"]
    assert (first["frequency_with"], first["frequency_without"]) == (3, 1)
    assert first["frequency_multiplier"] == pytest.approx(3) and "frequency_with" not in second
    both = risk["with_every_driver_present"]
    assert both["drivers"] == 2 and both["times_as_frequent"] == 12
    assert both["events_per_year"] > 6  # twelve times an estimate of about one a year
    plain = company.risks["outage"]
    assert s.get_risk(agent("pat"), plain)["with_every_driver_present"] is None


def test_a_range_on_the_strength_is_drawn_once_for_a_future(company):
    s = company.service
    s.set_driver(person("rita"), {"id": "drv_on", "name": "On", "probability": 0.5}, "t", "on")

    def risk(title, **link):
        return add_risk(
            s, "pat", company.platform, title, origin="exogenous", arises_from=None,
            drivers=[{"driver_id": "drv_on"} | link],
        )  # fmt: skip

    sure = risk("Sure of it", frequency_multiplier=4)
    unsure = risk("Unsure of it", frequency_multiplier=4, multiplier_range={"low": 1.5, "high": 10})
    state = company.store.read()
    t = exp.Trials(state, company.store)
    on = t.driver("drv_on")
    a, b = t.risk(sure), t.risk(unsure)
    # Nothing changes in the years the driver is absent.
    state.risks[unsure].spec.drivers[0].multiplier_range = None
    same = exp.Trials(state).risk(unsure)
    assert (b.events[~on] == same.events[~on]).all() and (b.events[on] != same.events[on]).any()
    # About as many events on average, and more spread among the years it is present.
    assert b.events[on].mean() == pytest.approx(same.events[on].mean(), rel=0.25)
    assert np.var(b.events[on]) > np.var(same.events[on])
    assert a.events is not None
    view = s.get_risk(agent("pat"), unsure)["drivers"][0]
    assert view["multiplier_range"] == {
        "low": 1.5,
        "high": 10,
        "most_likely": None,
        "confidence": 0.9,
    }
    assert s.get_horizon(agent("pat"), company.platform) and s.verify()["consistent"]
    with pytest.raises(AletheiaError):
        risk("Bad", frequency_multiplier=40, multiplier_range={"low": 1.5, "high": 10})


def test_what_a_condition_follows_and_what_a_control_moves_may_be_said_as_two_chances():
    from aletheia.model import ConditionDriver, DriverEffect

    follow = ConditionDriver(driver_id="d", chance_with=0.5, chance_without=0.2)
    assert follow.odds_multiplier == pytest.approx(4)
    moved = DriverEffect(driver_id="d", chance_with=0.1, chance_without=0.25)
    assert moved.odds_multiplier == pytest.approx(1 / 3)
    assert DriverEffect(driver_id="d", odds_multiplier=0.3).as_said() == {}
    unsure = ConditionDriver(driver_id="d", multiplier_range={"low": 2, "high": 8})
    assert unsure.odds_multiplier == pytest.approx(4)
    for kind in (ConditionDriver, DriverEffect):
        for bad in (
            {},
            {"chance_with": 0.5},
            {"odds_multiplier": 2, "chance_with": 0.5, "chance_without": 0.2},
            {"odds_multiplier": 20, "multiplier_range": {"low": 2, "high": 8}},
        ):
            with pytest.raises(ValueError):
                kind(driver_id="d", **bad)


def test_a_condition_follows_a_driver_as_the_two_chances_say(company):
    from tests.test_conditions import condition

    s = company.service
    s.set_driver(person("rita"), {"id": "drv_on", "name": "On", "probability": 0.5}, "t", "on")
    # Out of its first band in 0.3 of years without the driver, as its chances say.
    said = {"driver_id": "drv_on", "chance_with": 0.6, "chance_without": 0.3}
    condition(company, follows=[said])
    view = s.get_condition(agent("pat"), "cond_staffing")
    (f,) = view["follows"]
    assert (f["chance_with"], f["chance_without"]) == (0.6, 0.3)
    assert f["odds_multiplier"] == pytest.approx(3.5)
    assert 1 - f["chances_when_present"]["normal"] == pytest.approx(0.6, abs=1e-6)
    world = exp.World(company.store.read())
    out, on = world.band("cond_staffing") > 0, world.driver("drv_on")
    assert out[on].mean() == pytest.approx(0.6, abs=0.05)
    assert out[~on].mean() == pytest.approx(0.3, abs=0.05)
    (followed,) = s.get_driver(agent("pat"), "drv_on")["conditions_following_it"]
    assert followed["chance_with"] == 0.6

    # Unsure of the strength: the same years without the driver, others with it.
    condition(company, key="c2", follows=[said | {"multiplier_range": {"low": 1.2, "high": 10}}])
    wider = exp.World(company.store.read())
    again = wider.band("cond_staffing") > 0
    assert (again[~on] == out[~on]).all() and (again[on] != out[on]).any()
    assert s.get_horizon(agent("pat"), company.platform) and s.verify()["consistent"]


def test_a_control_moves_a_driver_as_the_two_chances_say(company):
    from tests.test_control_moves_driver import PACING

    s = company.service
    effect = {"driver_id": "drv_recession", "chance_with": 0.05, "chance_without": 0.15}
    out = s.record_control(
        agent("pat"), company.risks["outage"], "it works on the recession itself", "pace",
        control=PACING | {"moves_drivers": [effect | {"multiplier_range": {"low": 0.1, "high": 0.7}}]},
    )  # fmt: skip
    (moved,) = out["effect_on_drivers"]
    assert moved["odds_multiplier"] == pytest.approx((0.05 / 0.95) / (0.15 / 0.85))
    assert (moved["chance_with"], moved["chance_without"]) == (0.05, 0.15)
    assert moved["probability_in_a_year"]["after"] < moved["probability_in_a_year"]["before"]
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:pace")
    (by,) = s.get_risk(agent("pat"), company.risks["supplier"])["drivers_moved_by_controls"]
    assert by["chance_with"] == 0.05 and by["multiplier_range"]["high"] == 0.7
    (c,) = s.get_risk(agent("pat"), company.risks["outage"])["controls"]
    assert c["moves_drivers"][0]["chance_without"] == 0.15
    assert s.get_horizon(agent("pat"), company.platform) and s.verify()["consistent"]
