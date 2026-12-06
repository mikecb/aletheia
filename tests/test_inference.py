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


# --- judgements taken together (issue #50) ------------------------------------


def _judged(i, factor, ratio, threshold, weight=1.0):
    ev = _ev(i, factor, {})
    return ev.model_copy(
        update={
            "kind": "judged",
            "likelihood_ratio": ratio,
            "threshold": threshold,
            "weight": weight,
        }
    )


JUDGED_AT = {"frequency": 0.8, "vulnerability": 0.2, "magnitude": 150_000}


def test_judgements_that_cancel_leave_the_belief_as_it_was():
    for factor, threshold in JUDGED_AT.items():
        pairs = [_judged(i, factor, 3.0 if i % 2 else 1 / 3, threshold) for i in range(400)]
        after = getattr(inference.replay(beliefs(), pairs), factor).model_dump()
        before = getattr(beliefs(), factor).model_dump()
        for name, value in before.items():
            assert after[name] == pytest.approx(value, rel=1e-9), (factor, name)


def test_many_judgements_do_not_make_a_belief_certain_of_what_it_was_not_told():
    # The same judgement repeated is the same information each time, in Bayes'
    # rule: the belief moves toward the threshold side, but stays as wide as
    # the mass on that side.
    many = [_judged(i, "frequency", 2.0, 0.8) for i in range(200)]
    after = inference.replay(beliefs(), many).frequency
    g = stats.gamma(beliefs().frequency.shape, scale=1 / beliefs().frequency.rate)
    above = stats.gamma(after.shape, scale=1 / after.rate)
    # Its mean and spread are those of the prior's tail above the threshold,
    # not a point. Fitted back after each judgement, it would have narrowed
    # by orders of magnitude.
    tail_mean = g.expect(lb=0.8, conditional=True)
    tail_sd = math.sqrt(g.expect(lambda x: x**2, lb=0.8, conditional=True) - tail_mean**2)
    assert above.mean() == pytest.approx(tail_mean, rel=1e-3)
    assert above.std() == pytest.approx(tail_sd, rel=1e-2)


@given(
    st.lists(observation, max_size=5),
    st.lists(
        st.tuples(st.sampled_from(sorted(JUDGED_AT)), st.floats(0.2, 5.0), st.floats(0.3, 1.0)),
        min_size=1,
        max_size=5,
    ),
    st.randoms(),
)
@settings(max_examples=60, deadline=None)
def test_the_order_judgements_and_counts_arrive_in_does_not_change_the_belief(obs, judged, rnd):
    evidence = [_ev(i, f, o) for i, (f, o) in enumerate(obs)] + [
        _judged(100 + i, f, r, JUDGED_AT[f], w) for i, (f, r, w) in enumerate(judged)
    ]
    shuffled = evidence[:]
    rnd.shuffle(shuffled)
    a = inference.replay(beliefs(), evidence).model_dump()
    b = inference.replay(beliefs(), shuffled).model_dump()
    for factor in a:
        for name in a[factor]:
            assert a[factor][name] == pytest.approx(b[factor][name], rel=1e-9)


def test_one_judgement_is_bayes_rule_fitted_back_once():
    b = beliefs()
    alone = inference.update_ratio(b, "frequency", 4.0, 0.8)
    assert inference.replay(b, [_judged(0, "frequency", 4.0, 0.8)]) == alone
    # Two at different thresholds are one step function.
    both = inference.judge(b, "frequency", [(4.0, 0.8, 1.0), (0.5, 1.5, 1.0)])
    g = stats.gamma(b.frequency.shape, scale=1 / b.frequency.rate)

    def weight(x):
        return (4.0 if x >= 0.8 else 1.0) * (0.5 if x >= 1.5 else 1.0)

    z = g.expect(weight)
    mean = g.expect(lambda x: x * weight(x)) / z
    var = g.expect(lambda x: x * x * weight(x)) / z - mean**2
    assert both.frequency.shape / both.frequency.rate == pytest.approx(mean, rel=1e-6)
    assert both.frequency.shape / both.frequency.rate**2 == pytest.approx(var, rel=1e-5)


# --- numbers that are not numbers (issue #53) ---------------------------------


@pytest.mark.parametrize(
    "factor, obs",
    [
        ("frequency", {"events": 1, "years": math.inf}),
        ("frequency", {"events": math.nan, "years": 1}),
        ("vulnerability", {"trials": math.inf, "losses": 1}),
        ("magnitude", {"costs": [math.inf]}),
        ("magnitude", {"costs": [math.nan]}),
    ],
)
def test_infinite_or_missing_numbers_are_not_evidence(factor, obs):
    with pytest.raises(AletheiaError, match="observations|cost"):
        inference.update(beliefs(), factor, obs, whole=False)


def test_the_register_keeps_no_number_that_is_nan_or_infinite():
    with pytest.raises(ValueError):
        Range(low=math.nan, high=2.0)
    with pytest.raises(ValueError):
        GammaBelief(shape=1.0, rate=math.inf)
