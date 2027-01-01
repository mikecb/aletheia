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
