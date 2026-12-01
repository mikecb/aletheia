import math
from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy import stats

from aletheia import inference
from aletheia.model import AletheiaError, Beliefs, Evidence, GammaBelief, Range


def test_gamma_prior_matches_the_range():
    g = inference.fit_gamma(Range(low=0.1, high=2.0, confidence=0.9))
    dist = stats.gamma(g.shape, scale=1 / g.rate)
    assert dist.ppf(0.05) == pytest.approx(0.1, rel=1e-4)
    assert dist.ppf(0.95) == pytest.approx(2.0, rel=1e-4)


def test_beta_prior_matches_the_range():
    b = inference.fit_beta(Range(low=0.05, high=0.4, confidence=0.8))
    dist = stats.beta(b.a, b.b)
    assert dist.ppf(0.1) == pytest.approx(0.05, abs=1e-4)
    assert dist.ppf(0.9) == pytest.approx(0.4, abs=1e-4)


def test_lognormal_prior_matches_the_range():
    m = inference.fit_lognormal(Range(low=20_000, high=600_000), prior_weight=4)
    spread = math.sqrt(m.sigma2 + m.tau2)
    assert math.exp(m.mu - 1.6448536 * spread) == pytest.approx(20_000, rel=1e-4)
    assert math.exp(m.mu + 1.6448536 * spread) == pytest.approx(600_000, rel=1e-4)
    assert m.sigma2 / m.tau2 == pytest.approx(4)


def beliefs():
    return Beliefs(
        frequency=inference.fit_gamma(Range(low=0.1, high=2.0)),
        vulnerability=inference.fit_beta(Range(low=0.05, high=0.4)),
        magnitude=inference.fit_lognormal(Range(low=20_000, high=600_000), 4),
    )


def test_a_quiet_period_lowers_the_frequency():
    b = beliefs()
    after = inference.update(b, "frequency", {"events": 0, "years": 3})

    def mean(g):
        return g.shape / g.rate

    assert mean(after.frequency) < mean(b.frequency)
    assert after.frequency.shape == b.frequency.shape
    assert after.frequency.rate == b.frequency.rate + 3


def test_losses_raise_the_frequency_and_test_results_move_vulnerability():
    b = beliefs()
    after = inference.update(b, "frequency", {"events": 5, "years": 1})
    assert after.frequency.shape / after.frequency.rate > b.frequency.shape / b.frequency.rate
    v = inference.update(b, "vulnerability", {"trials": 40, "losses": 0}).vulnerability
    assert v.a / (v.a + v.b) < b.vulnerability.a / (b.vulnerability.a + b.vulnerability.b)


def test_observed_costs_pull_the_magnitude_and_narrow_it():
    b = beliefs()
    after = inference.update(b, "magnitude", {"costs": [2_000_000, 3_000_000, 2_500_000]})
    assert after.magnitude.mu > b.magnitude.mu
    assert after.magnitude.tau2 < b.magnitude.tau2
    assert after.magnitude.sigma2 == b.magnitude.sigma2


@pytest.mark.parametrize(
    "factor,obs",
    [
        ("frequency", {"events": -1, "years": 1}),
        ("frequency", {"events": 0, "years": 0}),
        ("frequency", {"events": 1.5, "years": 1}),
        ("frequency", {"events": 1}),
        ("vulnerability", {"trials": 3, "losses": 4}),
        ("magnitude", {"costs": []}),
        ("magnitude", {"costs": [100, -5]}),
        ("severity", {"x": 1}),
    ],
)
def test_unusable_observations_are_rejected(factor, obs):
    with pytest.raises(AletheiaError) as e:
        inference.update(beliefs(), factor, obs)
    assert e.value.code == "invalid_input"


def test_intangible_risk_has_no_magnitude_to_update():
    b = Beliefs(frequency=GammaBelief(shape=1, rate=10))
    with pytest.raises(AletheiaError):
        inference.update(b, "magnitude", {"costs": [1.0]})


def _ev(i, factor, obs):
    return Evidence(
        id=f"ev{i}",
        factor=factor,
        observations=obs,
        summary="",
        submitted_by="t",
        recorded_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


observation = st.one_of(
    st.tuples(
        st.just("frequency"),
        st.fixed_dictionaries({"events": st.integers(0, 20), "years": st.floats(0.1, 10)}),
    ),
    st.tuples(
        st.just("magnitude"),
        st.fixed_dictionaries({"costs": st.lists(st.floats(100, 1e7), min_size=1, max_size=4)}),
    ),
    st.tuples(
        st.just("vulnerability"),
        st.integers(0, 50).flatmap(
            lambda n: st.fixed_dictionaries({"trials": st.just(n), "losses": st.integers(0, n)})
        ),
    ),
)


@given(st.lists(observation, max_size=8), st.randoms())
@settings(max_examples=60, deadline=None)
def test_the_order_evidence_arrives_in_does_not_change_the_belief(items, rnd):
    evidence = [_ev(i, f, o) for i, (f, o) in enumerate(items)]
    shuffled = evidence[:]
    rnd.shuffle(shuffled)
    a = inference.replay(beliefs(), evidence).model_dump()
    b = inference.replay(beliefs(), shuffled).model_dump()
    for factor in a:
        for name in a[factor]:
            assert a[factor][name] == pytest.approx(b[factor][name], rel=1e-9)


@given(st.lists(observation, min_size=1, max_size=6))
@settings(max_examples=40, deadline=None)
def test_withdrawing_evidence_equals_never_having_seen_it(items):
    evidence = [_ev(i, f, o) for i, (f, o) in enumerate(items)]
    without_last = inference.replay(beliefs(), evidence[:-1])
    assert inference.replay(beliefs(), evidence[:-1]) == without_last
    assert inference.replay(beliefs(), evidence) == inference.update(
        without_last, evidence[-1].factor, evidence[-1].observations
    )


@pytest.mark.parametrize(
    "low, high",
    [(0.001, 0.01), (0.0001, 0.0005), (0.032, 0.065), (0.3, 0.6), (0.9, 0.999), (0.00002, 0.002)],
)
def test_a_probability_range_is_fitted_however_small(low, high):
    from scipy import stats

    b = inference.fit_beta(Range(low=low, high=high))
    got = stats.beta.ppf([0.05, 0.95], b.a, b.b)
    assert got[0] == pytest.approx(low, rel=0.01) and got[1] == pytest.approx(high, rel=0.01)
