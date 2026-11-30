"""The properties the design rests on (STACK 11), over generated companies."""

from datetime import UTC, datetime

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from aletheia import exposure as exp
from aletheia import inference, simulation
from aletheia.model import (
    Budget,
    Driver,
    DriverLink,
    Limits,
    Range,
    Risk,
    RiskSpec,
    Scope,
    Settings,
)
from aletheia.state import RegisterState

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CLASSES = ["life_and_safety", "licence_to_operate", "integrity"]


@st.composite
def companies(draw):
    state = RegisterState(settings=Settings(trials=400, master_seed=draw(st.integers(0, 10**6))))
    n_scopes = draw(st.integers(1, 7))
    state.scopes["s0"] = Scope(id="s0", name="s0", parent_id=None, owner="o0")
    for i in range(1, n_scopes):
        parent = f"s{draw(st.integers(0, i - 1))}"
        state.scopes[f"s{i}"] = Scope(id=f"s{i}", name=f"s{i}", parent_id=parent, owner=f"o{i}")
    state.drivers["d"] = Driver(id="d", name="d", probability=draw(st.floats(0.05, 0.5)))
    ids = sorted(state.scopes)
    for r in range(draw(st.integers(0, 8))):
        home = draw(st.sampled_from(ids))
        intangible = draw(st.booleans()) and draw(st.booleans())
        linked = draw(st.booleans())
        apportion = None
        if not intangible and draw(st.booleans()):
            other = draw(st.sampled_from(ids))
            if other != home:
                share = draw(st.floats(0.1, 0.9))
                apportion = {home: share, other: 1 - share}
        low = draw(st.floats(0.01, 1.0))
        spec = RiskSpec(
            scope_id=home,
            title=f"r{r}",
            origin="exogenous" if linked else "endogenous",
            arises_from=None if linked else "x",
            harm_class=draw(st.sampled_from(CLASSES)) if intangible else None,
            frequency=Range(low=low, high=low * draw(st.floats(2, 20))),
            magnitude=None if intangible else Range(low=1_000, high=draw(st.floats(5_000, 1e6))),
            drivers=[DriverLink(driver_id="d", frequency_multiplier=draw(st.floats(1.5, 6)))]
            if linked
            else [],
            apportionment=apportion,
        )
        state.risks[f"r{r}"] = Risk(
            id=f"r{r}",
            spec=spec,
            priors=inference.priors_from_spec(spec, state.settings),
            created_at=NOW,
        )
    return state


def own_loss(state, trials, scope_id):
    """Loss apportioned directly to one scope, not its descendants."""
    total = np.zeros(state.settings.trials)
    for risk in state.active_risks():
        if risk.spec.harm_class is None and scope_id in risk.apportionment:
            total += trials.risk(risk.id).loss * risk.apportionment[scope_id]
    return total


@given(companies())
@settings(max_examples=40, deadline=None)
def test_exposure_is_the_sum_of_what_lies_beneath(state):
    trials = exp.Trials(state)
    for scope in state.scopes.values():
        e = exp.scope_exposure(state, trials, scope.id)
        children = [exp.scope_exposure(state, trials, c.id) for c in state.children(scope.id)]
        beneath = own_loss(state, trials, scope.id) + sum(c.loss for c in children)
        assert np.allclose(e.loss, beneath)
        # Expected annual loss adds exactly.
        assert e.eal == pytest.approx(
            float(own_loss(state, trials, scope.id).mean()) + sum(c.eal for c in children),
            rel=1e-9,
            abs=1e-6,
        )
        # Tail loss never exceeds the sum of the parts.
        own_tail = float(np.sort(own_loss(state, trials, scope.id))[-20:].mean())
        assert e.tail <= own_tail + sum(c.tail for c in children) + 1e-6
        # Contributions account for the whole of each measure.
        assert sum(c[0] for c in e.contributions.values()) == pytest.approx(
            e.eal, rel=1e-9, abs=1e-6
        )
        assert sum(c[1] for c in e.contributions.values()) == pytest.approx(
            e.tail, rel=1e-9, abs=1e-6
        )


@given(companies())
@settings(max_examples=40, deadline=None)
def test_intangible_probability_never_exceeds_the_sum_of_the_parts(state):
    trials = exp.Trials(state)
    for scope in state.scopes.values():
        e = exp.scope_exposure(state, trials, scope.id)
        for c in CLASSES:
            own = sum(
                p
                for rid, p in e.intangible_risks[c].items()
                if state.risks[rid].scope_id == scope.id
            )
            kids = sum(
                exp.scope_exposure(state, trials, k.id).intangible[c]
                for k in state.children(scope.id)
            )
            assert e.intangible[c] <= own + kids + 1e-12


@given(companies(), st.floats(1.0, 1.5))
@settings(max_examples=40, deadline=None)
def test_if_every_child_is_within_budget_so_is_the_parent(state, slack):
    """Give each leaf a budget just covering its exposure, build parents from
    children plus a reserve covering what the parent owns directly: the
    allocation invariant holds by construction, and no scope is breached."""
    trials = exp.Trials(state)

    def budget_for(scope_id):
        e = exp.scope_exposure(state, trials, scope_id)
        own = own_loss(state, trials, scope_id)
        own_intangible = {
            c: sum(
                p
                for rid, p in e.intangible_risks[c].items()
                if state.risks[rid].scope_id == scope_id
            )
            * slack
            for c in CLASSES
        }
        reserve = Limits(
            eal=float(own.mean()) * slack,
            tail=float(np.sort(own)[-20:].mean()) * slack,
            intangible=own_intangible,
        )
        kids = [budget_for(c.id) for c in state.children(scope_id)]
        limits = Limits(
            eal=reserve.eal + sum(k.limits.eal for k in kids),
            tail=reserve.tail + sum(k.limits.tail for k in kids),
            intangible={
                c: reserve.intangible_limit(c) + sum(k.limits.intangible_limit(c) for k in kids)
                for c in CLASSES
            },
        )
        state.budgets[scope_id] = Budget(scope_id=scope_id, limits=limits, reserve=reserve)
        return state.budgets[scope_id]

    budget_for("s0")
    assert exp.check_allocations(state, set(state.scopes)) == []
    for scope in state.scopes.values():
        status = exp.budget_status(state, exp.scope_exposure(state, trials, scope.id))
        assert status["state"] != "breached", (scope.id, status)


@given(companies())
@settings(max_examples=30, deadline=None)
def test_changing_one_risk_changes_no_other_risks_trials(state):
    if len(state.risks) < 2:
        return

    def keys():
        return {
            rid: simulation.cache_key(
                rid, inference.current_beliefs(r), r.spec.drivers, state.drivers, state.settings
            )
            for rid, r in state.risks.items()
        }

    before = {rid: exp.Trials(state).risk(rid) for rid in state.risks}
    keys_before = keys()
    victim = sorted(state.risks)[0]
    state.risks[victim].priors = inference.update(
        state.risks[victim].priors, "frequency", {"events": 7, "years": 1}
    )
    # The changed risk is re-simulated (a small change to a rare risk may
    # leave its sampled years the same, so check its identity, not its draws)...
    assert keys()[victim] != keys_before[victim]
    # ...and no other risk is touched at all.
    after = exp.Trials(state)
    for rid in state.risks:
        if rid != victim:
            assert keys()[rid] == keys_before[rid]
            assert np.array_equal(after.risk(rid).events, before[rid].events)
            if before[rid].loss is not None:
                assert np.array_equal(after.risk(rid).loss, before[rid].loss)


def test_over_allocation_is_reported():
    parent = Budget(scope_id="p", limits=Limits(eal=100, tail=500), reserve=Limits(eal=10, tail=50))
    kids = [
        Budget(scope_id="a", limits=Limits(eal=50, tail=300)),
        Budget(scope_id="b", limits=Limits(eal=50, tail=100, intangible={"integrity": 0.01})),
    ]
    problems = exp.allocation_violations(parent, kids)
    assert len(problems) == 2  # eal 110 > 100, and integrity 0.01 > 0
    assert any(p.startswith("eal") for p in problems)
    assert any(p.startswith("intangible:integrity") for p in problems)


def test_states_against_a_limit():
    s = Settings()
    assert exp.limit_state(79, 100, s) == "within"
    assert exp.limit_state(80, 100, s) == "warning"
    assert exp.limit_state(100, 100, s) == "warning"
    assert exp.limit_state(100.01, 100, s) == "breached"
    assert exp.limit_state(0, 0, s) == "within"
    assert exp.limit_state(0.001, 0, s) == "breached"
    # Rounding in the last digits of a large sum is not a breach.
    assert exp.limit_state(1055154.0935006947, 1055154.0935006945, s) == "warning"
    assert exp.limit_state(1055154.10, 1055154.09, s) == "breached"
    assert not exp.exceeds(11083915.512521338, 11083915.512521334)
