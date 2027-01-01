"""What a driver does to size, and a driver as one incident with losses on
several risks (DESIGN 10.12)."""

import numpy as np
import pytest

from aletheia import exposure as exp
from aletheia.model import AletheiaError
from tests.conftest import add_risk, agent, person

OUTAGE = {"id": "drv_cloud", "name": "Cloud region down for a day", "probability": 0.1}


def driver(company, **extra):
    company.service.set_driver(person("rita"), OUTAGE | extra, "test", f"drv:{sorted(extra)}")


def risk(company, title, **link):
    extra = (
        {"origin": "exogenous", "arises_from": None, "drivers": [{"driver_id": "drv_cloud"} | link]}
        if link
        else {}
    )
    return add_risk(company.service, "pat", company.platform, title, **extra)


def trials(company, risk_id):
    state = company.store.read()
    t = exp.Trials(state, company.store)
    return t.risk(risk_id), t.driver("drv_cloud")


def test_a_link_needs_something_to_say(company):
    driver(company)
    for bad in ({}, {"severity_multiplier": 0}, {"strikes": 0}, {"strikes": 1.5}):
        with pytest.raises(AletheiaError) as e:
            company.service.propose_risk(
                agent("pat"),
                {"scope_id": company.platform, "title": "x", "origin": "exogenous",
                 "frequency": {"low": 0.1, "high": 1}, "magnitude": {"low": 1e4, "high": 1e6},
                 "drivers": [{"driver_id": "drv_cloud"} | bad]},
                "t", f"bad:{bad}",
            )  # fmt: skip
        assert e.value.code == "invalid_input"


def test_a_driver_that_acts_on_size_leaves_the_count_alone(company):
    driver(company)
    larger = risk(company, "Larger in an outage", severity_multiplier=5.0)
    got, on = trials(company, larger)
    # A risk of its own, with draws of its own: compare it with itself.
    state = company.store.read()
    spec = state.risks[larger].spec
    state.risks[larger].spec = spec.model_copy(
        update={"drivers": [spec.drivers[0].model_copy(update={"severity_multiplier": 1.0})]}
    )
    same = exp.Trials(state).risk(larger)
    assert (got.events == same.events).all()
    assert np.allclose(got.loss[on], 5 * same.loss[on]) and np.allclose(
        got.loss[~on], same.loss[~on]
    )
    assert on.any() and (same.loss[on] > 0).any()
    view = company.service.get_risk(agent("pat"), larger)
    assert view["drivers"][0]["severity_multiplier"] == 5.0
    assert (
        company.service.get_driver(agent("pat"), "drv_cloud")["risks"][0]["severity_multiplier"]
        == 5.0
    )


def test_one_incident_causes_losses_on_several_risks_in_the_same_year(company):
    s = company.service
    driver(company)
    a = risk(company, "Orders lost", strikes=1.0)
    b = risk(company, "Support swamped", strikes=1.0)
    c = risk(company, "Sometimes reached", strikes=0.4)
    (ta, on), (tb, _), (tc, _) = trials(company, a), trials(company, b), trials(company, c)
    # Every year the region is down, both have a loss: one beside their own.
    assert (ta.events[on] >= 1).all() and (tb.events[on] >= 1).all()
    assert (ta.loss[on] > 0).all() and (tb.loss[on] > 0).all()
    assert 0.25 < (tc.events[on] >= 1).mean() < 0.75
    state = company.store.read()
    none = state.model_copy(deep=True)
    for rid in (a, b):
        link = none.risks[rid].spec.drivers[0]
        none.risks[rid].spec.drivers = [
            link.model_copy(update={"strikes": None, "severity_multiplier": 1.0})
        ]
    quiet = exp.Trials(none)
    # Its own events are what they were; the incident adds exactly one.
    assert (ta.events - quiet.risk(a).events == on).all()
    assert (ta.loss[~on] == quiet.risk(a).loss[~on]).all()
    # The two legs are large or small together, and not the same size.
    la = np.log(ta.loss[on] - quiet.risk(a).loss[on])
    lb = np.log(tb.loss[on] - quiet.risk(b).loss[on])
    assert 0.05 < np.corrcoef(la, lb)[0, 1] < 0.95

    # The bracket ranks the incident, and decoupling it parts the legs.
    view = s.get_dependence(agent("pat"), company.platform)
    cause = next(x for x in view["causes"] if x["id"] == "drv_cloud")
    assert cause["risks"] == 3 and int(cause["adds"]) > 0
    assert int(view["views"]["nothing_shared"]["tail"]) < int(view["views"]["as_specified"]["tail"])
    assert int(view["views"]["nothing_shared"]["expected_loss"]) == pytest.approx(
        int(view["views"]["as_specified"]["expected_loss"]), abs=2
    )
    assert s.get_horizon(agent("pat"), company.platform)  # the years ahead still add up
    assert s.verify()["consistent"]


def test_controls_reach_the_loss_an_incident_causes(company):
    s = company.service
    driver(company)
    a = risk(company, "Orders lost", strikes=1.0)
    before, on = trials(company, a)
    out = s.record_control(
        agent("pat"), a, "a second region", "c1",
        control={"name": "Second region", "factor": "frequency",
                 "reduction": {"low": 0.85, "high": 0.95},
                 "reliability": {"low": 0.9, "high": 0.99}},
    )  # fmt: skip
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "c1-ok")
    after, _ = trials(company, a)
    assert (after.events <= before.events).all()
    assert (after.events[on] >= 1).mean() < 0.5  # what was certain is now unlikely


def test_something_that_cannot_be_undone_still_happens_once(company):
    driver(company)
    a = risk(company, "A licence lost", strikes=1.0, frequency_multiplier=50.0)
    state = company.store.read()
    state.risks[a].spec.irreversible = True
    got = exp.Trials(state).risk(a)
    assert got.events.max() == 1 and got.events[exp.Trials(state).driver("drv_cloud")].all()


def test_a_driver_that_stays_is_not_an_incident(company):
    s = company.service
    driver(company, persistent=True)
    with pytest.raises(AletheiaError) as e:
        risk(company, "Struck", strikes=0.5)
    assert e.value.code == "invalid_input" and "incident" in e.value.message
    driver(company)
    risk(company, "Struck", strikes=0.5)
    with pytest.raises(AletheiaError) as e:
        s.set_driver(person("rita"), OUTAGE | {"persistent": True}, "t", "again")
    assert e.value.code == "conflict"


HOURS = {"low": 2, "high": 24}
RARE = {"frequency": {"low": 0.0001, "high": 0.001}}


def hourly(company, title, **link):
    return add_risk(
        company.service, "pat", company.platform, title, origin="exogenous", arises_from=None,
        drivers=[{"driver_id": "drv_cloud", "strikes": 1.0} | link], **RARE,
    )  # fmt: skip


def test_an_incident_with_a_length_sizes_each_loss_by_the_hour(company):
    from aletheia import simulation

    s = company.service
    driver(company, lasts_hours=HOURS)
    orders = hourly(company, "Orders lost", cost_per_hour={"low": 10_000, "high": 40_000})
    support = hourly(company, "Support swamped", cost_per_hour={"low": 1_000, "high": 4_000})
    plain = hourly(company, "Sized as it always was")
    (a, on), (b, _), (c, _) = (trials(company, r) for r in (orders, support, plain))
    once = on & (a.events == 1) & (b.events == 1) & (c.events == 1)
    assert once.sum() > 100
    settings = company.store.read().settings
    hours = simulation._lognormal(
        company.store.read().drivers["drv_cloud"].lasts_hours,
        simulation.incident_size(settings, "drv_cloud"),
    )
    # The length is within what was said, and each loss is it times an hour's cost.
    assert np.median(hours) == pytest.approx((2 * 24) ** 0.5, rel=0.1)
    assert np.median(a.loss[once] / hours[once]) == pytest.approx(20_000, rel=0.15)
    assert np.median(b.loss[once] / hours[once]) == pytest.approx(2_000, rel=0.15)
    # A long incident is large on both: they move together more than with one
    # sized from its own magnitude.
    la, lb, lc = (np.log(x.loss[once]) for x in (a, b, c))
    assert np.corrcoef(la, lb)[0, 1] > 0.6 > np.corrcoef(la, lc)[0, 1]

    # Twice as long is twice the loss where it is priced by the hour, and
    # nothing to the one that is not.
    s.set_driver(person("rita"), OUTAGE | {"lasts_hours": {"low": 4, "high": 48}}, "t", "longer")
    (a2, _), (c2, _) = trials(company, orders), trials(company, plain)
    assert np.allclose(a2.loss[once], 2 * a.loss[once])
    assert np.allclose(c2.loss, c.loss) and (a2.events == a.events).all()

    view = s.get_risk(agent("pat"), orders)["drivers"][0]
    assert view["cost_per_hour"]["low"] == 10_000 and view["strikes"] == 1.0
    assert "cost_per_hour" not in s.get_risk(agent("pat"), plain)["drivers"][0]
    assert s.get_driver(agent("pat"), "drv_cloud")["lasts_hours"] == {
        "low": 4.0,
        "high": 48.0,
        "confidence": 0.9,
    }
    assert s.get_horizon(agent("pat"), company.platform) and s.verify()["consistent"]


def test_an_hour_is_priced_only_where_there_are_hours(company):
    s = company.service
    driver(company)
    with pytest.raises(AletheiaError) as e:
        hourly(company, "No length to price", cost_per_hour={"low": 10, "high": 40})
    assert e.value.code == "invalid_input" and "lasts_hours" in e.value.message
    with pytest.raises(AletheiaError) as e:
        risk(
            company, "Not an incident", frequency_multiplier=2, cost_per_hour={"low": 1, "high": 4}
        )
    assert "goes with strikes" in e.value.message
    driver(company, lasts_hours=HOURS)
    with pytest.raises(AletheiaError) as e:
        hourly(company, "Free", cost_per_hour={"low": 0, "high": 40})
    assert "above 0" in e.value.message
    hourly(company, "Priced", cost_per_hour={"low": 10, "high": 40})
    # Its length cannot be taken away while a risk is priced by it.
    with pytest.raises(AletheiaError) as e:
        s.set_driver(person("rita"), OUTAGE, "t", "no length")
    assert e.value.code == "conflict" and "lasts_hours" in e.value.message
    for bad in ({"persistent": True}, {"lasts_hours": {"low": 0, "high": 5}}):
        with pytest.raises(AletheiaError):
            s.set_driver(
                person("rita"), OUTAGE | {"id": "drv_x", "lasts_hours": HOURS} | bad, "t", str(bad)
            )
