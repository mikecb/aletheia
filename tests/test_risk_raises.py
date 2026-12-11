"""A risk that happens makes another more likely (DESIGN 5.3)."""

from datetime import UTC, datetime

import numpy as np
import pytest

from aletheia import exposure as exp
from aletheia import inference, simulation
from aletheia.model import AletheiaError, Range, Risk, RiskRaise, RiskSpec, Scope, Settings
from aletheia.state import RegisterState
from tests.conftest import add_risk, agent

NOW = datetime(2026, 12, 1, tzinfo=UTC)
S = Settings(trials=20_000)


def _risk(state, rid, low, high, raises=(), **spec) -> None:
    spec = RiskSpec(
        scope_id="s",
        title=rid,
        origin="endogenous",
        arises_from="x",
        frequency=Range(low=low, high=high),
        raises=list(raises),
        **({"magnitude": Range(low=20_000, high=600_000)} | spec),
    )
    state.risks[rid] = Risk(
        id=rid, spec=spec, priors=inference.priors_from_spec(spec, state.settings), created_at=NOW
    )


def _state(multiplier: float | None, years: int = 0, trials: int = 200_000) -> RegisterState:
    """A breach about once in two years, and regulatory action it raises."""
    state = RegisterState(as_of=NOW, settings=Settings(trials=trials))
    state.scopes["s"] = Scope(id="s", name="s", parent_id=None, owner="o")
    link = (
        [RiskRaise(risk_id="action", frequency_multiplier=multiplier, years=years)]
        if multiplier
        else []
    )
    _risk(state, "breach", 0.3, 0.8, link)
    _risk(state, "action", 0.1, 0.3)
    return state


def test_the_factor_is_for_the_rest_of_the_year_after_the_first_event():
    events = np.array([0, 1, 1, 3] * 5_000)
    factor = simulation.raise_factor("a", events, 5.0, S)
    assert np.all(factor[events == 0] == 1.0)
    assert np.all((factor >= 1.0) & (factor <= 5.0))
    # One event falls, on average, half way through the year; the first of
    # three, a quarter of the way.
    assert factor[events == 1].mean() == pytest.approx(1 + 4 * 0.5, abs=0.05)
    assert factor[events == 3].mean() == pytest.approx(1 + 4 * 0.75, abs=0.05)
    # Still raised from an earlier year: the whole of this one.
    carried = np.zeros(len(events), dtype=bool)
    carried[:100] = True
    held = simulation.raise_factor("a", events, 5.0, S, 2, carried)
    assert np.all(held[:100] == 5.0)
    # A risk can make another less likely too.
    assert np.all(simulation.raise_factor("a", events, 0.5, S) <= 1.0)


def test_the_consequence_is_raised_in_the_trials_the_cause_happens_and_no_others():
    linked, alone = exp.Trials(_state(5.0)), exp.Trials(_state(None))
    cause = linked.risk("breach").events
    assert np.array_equal(cause, alone.risk("breach").events)
    with_it, without = linked.risk("action").events, alone.risk("action").events
    # Where the breach does not happen, regulatory action is exactly as it was.
    assert np.array_equal(with_it[cause == 0], without[cause == 0])
    # Where it happens once, three times as often: 1 + (5 - 1) x half a year.
    once = cause == 1
    assert with_it[once].mean() / without[once].mean() == pytest.approx(3.0, abs=0.15)
    # The same draw at a higher rate: never fewer events in any trial.
    assert np.all(with_it >= without)


def test_a_multiplier_of_one_raises_nothing():
    """The false-positive rate of a link that says nothing: no trial changes."""
    same, alone = exp.Trials(_state(1.0, trials=20_000)), exp.Trials(_state(None, trials=20_000))
    assert np.array_equal(same.risk("action").events, alone.risk("action").events)
    assert np.array_equal(same.risk("action").loss, alone.risk("action").loss)


def test_the_scope_carries_both_in_the_same_trials():
    linked, alone = _state(5.0, trials=50_000), _state(None, trials=50_000)
    a = exp.scope_exposure(linked, exp.Trials(linked), "s")
    b = exp.scope_exposure(alone, exp.Trials(alone), "s")
    assert a.eal > b.eal
    # They now happen together, so the tail grows by more than the mean.
    assert a.tail - b.tail > a.eal - b.eal


def _within(state, rid, years=(1, 5, 10)):
    h = exp.scope_horizon(state, "s", years, now=NOW)
    return {y: h.priced[rid][y][0] for y in years}


def test_over_the_horizon_a_consequence_stays_raised_for_the_years_stated():
    alone = _within(_state(None, trials=20_000), "action")
    this_year = _within(_state(8.0, 0, trials=20_000), "action")
    lasting = _within(_state(8.0, 3, trials=20_000), "action")
    assert alone[10] < this_year[10] < lasting[10]
    # The first year is the 12-month view, where nothing is carried yet.
    assert this_year[1] == lasting[1] > alone[1]
    state = _state(8.0, 3, trials=20_000)
    year_one = (exp.Trials(state).risk("action").events > 0).mean()
    assert this_year[1] == pytest.approx(year_one)


def test_a_cause_outside_the_scope_still_raises_what_is_in_it():
    state = _state(8.0, 2, trials=20_000)
    state.scopes["t"] = Scope(id="t", name="t", parent_id="s", owner="p")
    state.risks["action"].spec.scope_id = "t"
    apart = _state(None, trials=20_000)
    apart.scopes["t"] = Scope(id="t", name="t", parent_id="s", owner="p")
    apart.risks["action"].spec.scope_id = "t"
    raised = exp.scope_horizon(state, "t", (1, 10), now=NOW).priced["action"]
    plain = exp.scope_horizon(apart, "t", (1, 10), now=NOW).priced["action"]
    assert raised[1][0] > plain[1][0] and raised[10][0] > plain[10][0]
    assert "breach" not in exp.scope_horizon(state, "t", (1, 10), now=NOW).priced


def test_a_circle_is_found_and_described():
    state = _state(2.0, trials=1_000)
    assert exp.raise_circle(state) is None
    state.risks["action"].spec.raises = [RiskRaise(risk_id="breach", frequency_multiplier=2)]
    assert exp.raise_circle(state) == "action is raised by breach is raised by action"
    with pytest.raises(AletheiaError, match="raises itself"):
        exp.Trials(state).risk("action")


# --- through the service ------------------------------------------------------


def _change(company, who, risk, raises, key):
    return company.service.propose_risk_change(
        agent(who), company.risks[risk], "what follows from it", key, changes={"raises": raises}
    )


def test_raising_another_owners_risk_needs_them_and_shows_them_where_it_comes_from(company):
    s = company.service
    outage, leak = company.risks["outage"], company.risks["leak"]
    before = s.get_risk(agent("dee"), leak)
    assert before["raised_by"] == [] and before["raises"] == []
    out = _change(
        company, "pat", "outage", [{"risk_id": leak, "frequency_multiplier": 4, "years": 1}], "r"
    )
    assert out["also_awaiting"] == [{"scope": "Data", "owner": "dee"}]
    assert out["effect_elsewhere"][0]["note"].startswith("a scope you cannot see")
    part = s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:pat")
    assert part["status"] == "pending"
    assert s.get_risk(agent("dee"), leak)["events_per_year"] == before["events_per_year"]
    s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "it does", "ok:dee")

    after = s.get_risk(agent("dee"), leak)
    assert after["events_per_year"] > before["events_per_year"]
    assert int(after["eal"]) > int(before["eal"])
    # What Dee believes about her own risk has not changed, and she sees how
    # much of it now comes from Pat's, which she is not shown.
    assert after["estimate"] == before["estimate"]
    assert after["events_per_year_on_its_own"] == before["events_per_year"]
    assert after["eal_on_its_own"] == before["eal"]
    (source,) = after["raised_by"]
    assert source["owner"] == "pat" and "title" not in source
    assert source["frequency_multiplier"] == 4 and source["following_years"] == 1
    assert 0 < source["happens_in_a_year"] < 1
    (target,) = s.get_risk(agent("pat"), outage)["raises"]
    assert target == {
        "risk_id": leak,
        "owner": "dee",
        "frequency_multiplier": 4,
        "following_years": 1,
    }
    (row,) = s.get_horizon(agent("dee"), company.data)["consequences"]
    assert row["risk_id"] == leak and row["raised_by"][0]["owner"] == "pat"
    assert s.get_horizon(agent("pat"), company.platform)["consequences"] == []

    # Lowering what it raises needs only the owner of the cause; so does ending it.
    less = _change(
        company, "pat", "outage", [{"risk_id": leak, "frequency_multiplier": 2, "years": 1}], "r2"
    )
    assert "also_awaiting" not in less
    s.decide_proposal(agent("pat"), less["proposal_id"], "accept", "ok", "ok:r2")
    assert s.get_risk(agent("dee"), leak)["events_per_year"] < after["events_per_year"]
    # Retiring the cause leaves the consequence as it was on its own.
    gone = s.propose_risk_change(agent("pat"), outage, "retired", "ret", retire=True)
    s.decide_proposal(agent("pat"), gone["proposal_id"], "accept", "ok", "ok:ret")
    back = s.get_risk(agent("dee"), leak)
    assert back["events_per_year"] == before["events_per_year"] and back["raised_by"] == []
    assert s.verify()["consistent"]


def test_a_new_risk_may_raise_others_and_waits_for_their_owners(company):
    s = company.service
    leak = company.risks["leak"]
    spec = {
        "scope_id": company.platform,
        "title": "Breach of the platform",
        "origin": "endogenous",
        "arises_from": "a test condition",
        "frequency": {"low": 0.1, "high": 2.0},
        "magnitude": {"low": 20_000, "high": 600_000},
        "raises": [{"risk_id": leak, "frequency_multiplier": 3}],
    }
    out = s.propose_risk(agent("pat"), spec, "it leads to leaks", "new")
    assert out["also_awaiting"] == [{"scope": "Data", "owner": "dee"}]
    assert (
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "a")["status"]
        == "pending"
    )
    done = s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "ok", "b")
    assert done["status"] == "accepted"
    assert s.get_risk(agent("dee"), leak)["raised_by"][0]["frequency_multiplier"] == 3


def test_malformed_links_and_circles_are_refused(company):
    s = company.service
    outage, supplier = company.risks["outage"], company.risks["supplier"]
    for raises, needle in (
        ([{"risk_id": "risk_nope", "frequency_multiplier": 2}], "another active risk"),
        ([{"risk_id": outage, "frequency_multiplier": 2}], "another active risk"),
        ([{"risk_id": supplier, "frequency_multiplier": 0}], "greater than 0"),
        ([{"risk_id": supplier, "frequency_multiplier": 2}] * 2, "each risk once"),
        ([{"risk_id": supplier, "frequency_multiplier": 2, "years": 99}], "less than or equal"),
    ):
        with pytest.raises(AletheiaError, match=needle):
            _change(company, "pat", "outage", raises, f"bad-{needle}-{len(raises)}")
    ok = _change(company, "pat", "outage", [{"risk_id": supplier, "frequency_multiplier": 2}], "a")
    # Both are Pat's, so nobody else is asked.
    assert "also_awaiting" not in ok
    s.decide_proposal(agent("pat"), ok["proposal_id"], "accept", "ok", "ok:a")
    with pytest.raises(AletheiaError, match="raises runs in a circle"):
        _change(company, "pat", "supplier", [{"risk_id": outage, "frequency_multiplier": 2}], "b")


def test_a_circle_that_forms_while_a_proposal_waits_is_refused_when_it_is_decided(company):
    s = company.service
    outage, supplier = company.risks["outage"], company.risks["supplier"]
    first = _change(
        company, "pat", "outage", [{"risk_id": supplier, "frequency_multiplier": 2}], "a"
    )
    second = _change(
        company, "pat", "supplier", [{"risk_id": outage, "frequency_multiplier": 2}], "b"
    )
    s.decide_proposal(agent("pat"), first["proposal_id"], "accept", "ok", "ok:a")
    with pytest.raises(AletheiaError, match="circle") as e:
        s.decide_proposal(agent("pat"), second["proposal_id"], "accept", "ok", "ok:b")
    assert e.value.code == "conflict"


def test_an_intangible_consequence_keeps_its_own_class(company):
    s = company.service
    harm = add_risk(
        s,
        "pat",
        company.platform,
        "Loss of licence",
        harm_class="licence_to_operate",
        frequency={"low": 0.01, "high": 0.05},
    )

    def view():
        scope = s.get_scope(agent("pat"), company.platform)
        (row,) = scope["intangible_risks"]
        return row["probability"], scope["eal"]

    chance, eal = view()
    out = _change(
        company, "pat", "outage", [{"risk_id": harm, "frequency_multiplier": 6, "years": 2}], "r"
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:r")
    raised, eal_after = view()
    assert raised > 1.5 * chance
    assert eal_after == eal
    # Over ten years the two years that follow each outage count as well.
    horizon = s.get_horizon(agent("pat"), company.platform)
    (row,) = [r for r in horizon["risks"] if r["risk_id"] == harm]
    assert row["chance_within"]["10"] > row["chance_within"]["1"] == raised
    assert horizon["consequences"][0]["raised_by"][0]["title"] == "Regional outage"
