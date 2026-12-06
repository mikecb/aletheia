"""Bayesian estimation: fitting priors from calibrated ranges and updating them
with observed evidence. Every update is closed-form, so an estimate is a pure
function of its prior and its evidence (DESIGN 5.2, STACK 6)."""

from __future__ import annotations

import math

import numpy as np
from scipy import optimize, stats

from .model import (
    AletheiaError,
    Beliefs,
    BetaBelief,
    Control,
    Driver,
    Evidence,
    GammaBelief,
    LogNormalBelief,
    Range,
    Risk,
    RiskSpec,
    Settings,
)

# --- priors from ranges ------------------------------------------------------


def _tails(r: Range) -> tuple[float, float]:
    return (1 - r.confidence) / 2, (1 + r.confidence) / 2


def fit_gamma(r: Range) -> GammaBelief:
    """Gamma over an annual event rate whose central interval matches the range."""
    p_lo, p_hi = _tails(r)
    low = max(r.low, r.high * 1e-6)
    target = r.high / low

    def ratio_gap(log_shape: float) -> float:
        k = math.exp(log_shape)
        return math.log(stats.gamma.ppf(p_hi, k) / stats.gamma.ppf(p_lo, k)) - math.log(target)

    # The quantile ratio falls monotonically as the shape grows.
    lo, hi = math.log(1e-2), math.log(1e6)
    if ratio_gap(lo) < 0:
        shape = math.exp(lo)
    elif ratio_gap(hi) > 0:
        shape = math.exp(hi)
    else:
        shape = math.exp(optimize.brentq(ratio_gap, lo, hi, xtol=1e-10))
    rate = float(stats.gamma.ppf(p_hi, shape) / r.high)
    return GammaBelief(shape=shape, rate=rate)


def fit_beta(r: Range) -> BetaBelief:
    """Beta over a probability whose central interval matches the range."""
    p_lo, p_hi = _tails(r)
    low = min(max(r.low, 1e-6), 1 - 2e-6)
    high = min(max(r.high, low + 1e-6), 1 - 1e-6)

    def logit(x):
        x = np.clip(x, 1e-300, 1 - 1e-16)
        return np.log(x) - np.log1p(-x)

    target = logit(np.array([low, high]))

    def gap(params: np.ndarray) -> np.ndarray:
        # Compared on the log-odds scale, so that a range of small
        # probabilities is fitted as closely as one near a half.
        a, b = np.exp(params)
        return logit(stats.beta.ppf([p_lo, p_hi], a, b)) - target

    mean = (low + high) / 2
    best = None
    for weight in (10, 100, 1000, 2):
        start = np.log([mean * weight, (1 - mean) * weight])
        sol = optimize.least_squares(gap, start, xtol=1e-12, ftol=1e-12)
        if best is None or sol.cost < best.cost:
            best = sol
        if best.cost < 1e-12:
            break
    a, b = np.exp(best.x)
    return BetaBelief(a=float(a), b=float(b))


def fit_lognormal(r: Range, prior_weight: float) -> LogNormalBelief:
    """Lognormal loss per event. The range describes the spread of a single
    loss; that spread is split into year-to-year variation (sigma2) and
    uncertainty about the centre (tau2), with the prior counted as
    `prior_weight` observations."""
    z = stats.norm.ppf(_tails(r)[1])
    mu = (math.log(r.low) + math.log(r.high)) / 2
    total = ((math.log(r.high) - math.log(r.low)) / (2 * z)) ** 2
    sigma2 = total * prior_weight / (prior_weight + 1)
    return LogNormalBelief(mu=mu, tau2=sigma2 / prior_weight, sigma2=sigma2)


def priors_from_spec(spec: RiskSpec, settings: Settings, range_factor: float = 1.0) -> Beliefs:
    """Priors fitted to a risk's stated ranges. `range_factor` below 1 widens
    them: a source whose ranges have contained the outcome less often than
    claimed has its stated confidence scaled down by that factor, so the same
    low and high describe a wider distribution."""

    def widened(r: Range) -> Range:
        if range_factor >= 1:
            return r
        return r.model_copy(update={"confidence": r.confidence * range_factor})

    return Beliefs(
        frequency=fit_gamma(widened(spec.frequency)),
        vulnerability=fit_beta(widened(spec.vulnerability)) if spec.vulnerability else None,
        magnitude=(
            fit_lognormal(widened(spec.magnitude), settings.magnitude_prior_weight)
            if spec.magnitude
            else None
        ),
    )


# --- updating ----------------------------------------------------------------


def _bad(message: str) -> AletheiaError:
    return AletheiaError("invalid_input", message)


def check_observations(beliefs: Beliefs, factor: str, obs: dict, whole: bool = True) -> None:
    """Reject observations the factor's model cannot use. Counts must be whole
    numbers when they were actually observed; a judgement of what something
    is worth may be fractional."""
    if factor == "frequency":
        events, years = obs.get("events"), obs.get("years")
        if set(obs) != {"events", "years"} or not _nonneg(events) or not _nonneg(years):
            raise _bad("frequency observations are {events >= 0, years >= 0}")
        if events == 0 and years == 0:
            raise _bad("frequency observations need some events or some time")
        if whole and float(events) != int(events):
            raise _bad("events must be a whole number")
    elif factor == "vulnerability":
        if beliefs.vulnerability is None:
            raise _bad("this risk has no vulnerability factor")
        trials, losses = obs.get("trials"), obs.get("losses")
        if set(obs) != {"trials", "losses"} or not _nonneg(trials) or not _nonneg(losses):
            raise _bad("vulnerability observations are {trials, losses}")
        if losses > trials:
            raise _bad("losses cannot exceed trials")
        if whole and (float(trials) != int(trials) or float(losses) != int(losses)):
            raise _bad("trials and losses must be whole numbers")
    elif factor == "magnitude":
        if beliefs.magnitude is None:
            raise _bad("an intangible risk has no magnitude factor")
        costs = obs.get("costs")
        if set(obs) != {"costs"} or not isinstance(costs, list) or not costs:
            raise _bad("magnitude observations are {costs: [amount, ...]}")
        if not all(_pos(c) for c in costs):
            raise _bad("each cost must be a positive amount")
    else:
        raise _bad(f"unknown factor {factor!r}")


def _finite(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _nonneg(x: object) -> bool:
    return _finite(x) and x >= 0


def _pos(x: object) -> bool:
    return _finite(x) and x > 0


def update(
    beliefs: Beliefs, factor: str, obs: dict, weight: float = 1.0, whole: bool = True
) -> Beliefs:
    """The posterior after observations, each counted `weight` times."""
    check_observations(beliefs, factor, obs, whole)
    if not 0 < weight <= 1:
        raise _bad("weight must be above 0 and at most 1")
    w = weight
    if factor == "frequency":
        f = beliefs.frequency
        new = GammaBelief(shape=f.shape + w * obs["events"], rate=f.rate + w * obs["years"])
        return beliefs.model_copy(update={"frequency": new})
    if factor == "vulnerability":
        v = beliefs.vulnerability
        assert v is not None
        new_v = BetaBelief(a=v.a + w * obs["losses"], b=v.b + w * (obs["trials"] - obs["losses"]))
        return beliefs.model_copy(update={"vulnerability": new_v})
    m = beliefs.magnitude
    assert m is not None
    logs = [math.log(c) for c in obs["costs"]]
    precision = 1 / m.tau2 + w * len(logs) / m.sigma2
    mu = (m.mu / m.tau2 + w * sum(logs) / m.sigma2) / precision
    new_m = LogNormalBelief(mu=mu, tau2=1 / precision, sigma2=m.sigma2)
    return beliefs.model_copy(update={"magnitude": new_m})


def update_ratio(
    beliefs: Beliefs, factor: str, ratio: float, threshold: float, weight: float = 1.0
) -> Beliefs:
    """The posterior after a judgement given as a likelihood ratio: the
    information is `ratio` times as probable if the factor is at or above
    `threshold` as if it is below.

    Bayes' rule gives the exact mean and variance of the posterior. The belief
    is then fitted back to the factor's own distribution with that mean and
    variance, so that later evidence can still update it in closed form."""
    return judge(beliefs, factor, [(ratio, threshold, weight)])


def _check_ratio(beliefs: Beliefs, factor: str, ratio, threshold, weight) -> None:
    if not (isinstance(ratio, (int, float)) and ratio > 0 and math.isfinite(ratio)):
        raise _bad("likelihood_ratio must be a positive number")
    if not (isinstance(threshold, (int, float)) and math.isfinite(threshold)):
        raise _bad("a likelihood ratio needs a threshold for the factor")
    if not 0 < weight <= 1:
        raise _bad("weight must be above 0 and at most 1")
    if factor == "frequency":
        if threshold <= 0:
            raise _bad("a frequency threshold is in events per year, above zero")
    elif factor == "vulnerability":
        if beliefs.vulnerability is None:
            raise _bad("this risk has no vulnerability factor")
        if not 0 < threshold < 1:
            raise _bad("a vulnerability threshold is a probability between 0 and 1")
    elif factor == "magnitude":
        if beliefs.magnitude is None:
            raise _bad("an intangible risk has no magnitude factor")
        if threshold <= 0:
            raise _bad("a magnitude threshold is a typical loss per event, above zero")
    else:
        raise _bad(f"unknown factor {factor!r}")


def _above(beliefs: Beliefs, factor: str, threshold: float | None) -> tuple[float, float, float]:
    """The belief's probability, first and second moment at or above
    `threshold` (the whole of them for None)."""
    if factor == "frequency":
        k, r = beliefs.frequency.shape, beliefs.frequency.rate
        m = (1.0, k / r, k * (k + 1) / r**2)
        if threshold is None:
            return m
        return tuple(m[n] * float(stats.gamma.sf(threshold, k + n, scale=1 / r)) for n in range(3))
    if factor == "vulnerability":
        v = beliefs.vulnerability
        m1 = v.a / (v.a + v.b)
        m = (1.0, m1, m1 * (v.a + 1) / (v.a + v.b + 1))
        if threshold is None:
            return m
        return tuple(m[n] * float(stats.beta.sf(threshold, v.a + n, v.b)) for n in range(3))
    # The belief is about the centre of log loss; the threshold is a loss.
    mu, tau2 = beliefs.magnitude.mu, beliefs.magnitude.tau2
    if threshold is None:
        return 1.0, mu, mu**2 + tau2
    c, tau = math.log(threshold), math.sqrt(tau2)
    alpha = (c - mu) / tau
    density, s0 = float(stats.norm.pdf(alpha)), float(stats.norm.sf(alpha))
    # Partial moments of a normal above c.
    return s0, mu * s0 + tau * density, (mu**2 + tau2) * s0 + tau * (mu + c) * density


def judge(beliefs: Beliefs, factor: str, judgements: list[tuple[float, float, float]]) -> Beliefs:
    """The posterior after every judgement on one factor, each (ratio,
    threshold, weight), taken together and fitted back once.

    Together, the judgements multiply the belief by a step function: by the
    product of the ratios of every threshold at or below a value. Its exact
    mean and variance are sums over the steps. Fitting back after each
    judgement instead would lose a little each time, so that judgements which
    cancel (three times as likely, then a third as likely) would leave the
    belief narrower than they found it, and many of them would make it
    certain of nothing it had learned."""
    if not judgements:
        return beliefs
    for ratio, threshold, weight in judgements:
        _check_ratio(beliefs, factor, ratio, threshold, weight)
    steps: dict[float, float] = {}
    for ratio, threshold, weight in judgements:
        steps[float(threshold)] = steps.get(float(threshold), 1.0) * float(ratio) ** weight
    # The weight is 1 + sum of (level after a threshold - level before) above it.
    z, p1, p2 = _above(beliefs, factor, None)
    level = 1.0
    for threshold in sorted(steps):
        after = level * steps[threshold]
        if after != level:
            s0, s1, s2 = _above(beliefs, factor, threshold)
            z, p1, p2 = (
                z + (after - level) * s0,
                p1 + (after - level) * s1,
                p2 + (after - level) * s2,
            )
        level = after
    if not z > 0:
        return beliefs
    mean = p1 / z
    var = p2 / z - mean**2
    if not var > 0:
        return beliefs
    if factor == "frequency":
        new = GammaBelief(shape=mean * mean / var, rate=mean / var)
        return beliefs.model_copy(update={"frequency": new})
    if factor == "vulnerability":
        common = mean * (1 - mean) / var - 1
        if common <= 0:
            return beliefs
        new_v = BetaBelief(a=mean * common, b=(1 - mean) * common)
        return beliefs.model_copy(update={"vulnerability": new_v})
    new_m = LogNormalBelief(mu=mean, tau2=var, sigma2=beliefs.magnitude.sigma2)
    return beliefs.model_copy(update={"magnitude": new_m})


def driver_belief(driver: Driver) -> BetaBelief | None:
    """A driver's current belief about its probability: its prior updated by
    every piece of evidence, judgements taken together as in `replay`. None for a driver with a fixed number.

    Evidence on a driver is either {years, occurred} (in how many of those
    years the condition was present) or a likelihood ratio at a threshold
    probability, and is applied exactly as evidence on a risk's vulnerability
    is, since both are beliefs about a probability."""
    if driver.prior is None:
        return None
    holder = Beliefs(frequency=GammaBelief(shape=1, rate=1), vulnerability=driver.prior)
    judgements = []
    for ev in driver.evidence:
        if ev.likelihood_ratio is not None:
            judgements.append((ev.likelihood_ratio, ev.threshold, ev.weight))
        else:
            holder = update(
                holder,
                "vulnerability",
                {"trials": ev.observations["years"], "losses": ev.observations["occurred"]},
                ev.weight,
                whole=ev.kind == "observed",
            )
    return judge(holder, "vulnerability", judgements).vulnerability


def check_driver_observations(obs: dict) -> None:
    years, occurred = obs.get("years"), obs.get("occurred")
    if set(obs) != {"years", "occurred"} or not _pos(years) or not _nonneg(occurred):
        raise _bad("driver observations are {years > 0, occurred >= 0}")
    if occurred > years:
        raise _bad("a driver cannot have been present in more years than were observed")


def apply_evidence(beliefs: Beliefs, ev: Evidence) -> Beliefs:
    """The posterior after one piece of evidence, observed or judged."""
    if ev.likelihood_ratio is not None:
        return update_ratio(beliefs, ev.factor, ev.likelihood_ratio, ev.threshold, ev.weight)
    obs = ev.observations
    if ev.scale != 1.0 and ev.factor == "frequency":
        obs = {**obs, "years": obs["years"] * ev.scale}
    elif ev.scale != 1.0 and ev.factor == "magnitude":
        obs = {**obs, "costs": [c / ev.scale for c in obs["costs"]]}
    return update(beliefs, ev.factor, obs, ev.weight, whole=ev.kind == "observed")


def control_reliability(control: Control) -> BetaBelief:
    """How reliably a control works in the usual band of the conditions
    linked to it: its prior updated by each test. A failure in a band that
    multiplies the odds it works by `scale` counts as `scale` of a failure:
    the passes and scaled failures then give the usual band's odds."""
    a, b = control.reliability.a, control.reliability.b
    for ev in control.evidence:
        passed = ev.observations["tests"] - ev.observations["failures"]
        a, b = a + ev.weight * passed, b + ev.weight * ev.scale * ev.observations["failures"]
    return BetaBelief(a=a, b=b)


def control_effect(control: Control, odds: float = 1.0) -> float:
    """The share of its factor a control is expected to remove: its expected
    reduction when working, times the probability it works, with the odds it
    works multiplied by `odds` for the bands its conditions are in."""
    r, w = control.reduction, control_reliability(control)
    works = w.a / (w.a + w.b)
    if odds != 1.0:
        works = works * odds / (1 - works + works * odds)
    return (r.a / (r.a + r.b)) * works * control.covers


def control_multiplier(control: Control, odds: float = 1.0) -> float:
    """What a control is expected to multiply its factor by. For a control
    that was already in the estimate this is measured against its baseline."""
    m = 1 - control_effect(control, odds)
    return m / (1 - control.baseline) if control.included_in_estimate else m


def check_control_tests(obs: dict) -> None:
    tests, failures = obs.get("tests"), obs.get("failures")
    if set(obs) != {"tests", "failures"} or not _pos(tests) or not _nonneg(failures):
        raise _bad("control tests are {tests > 0, failures >= 0}")
    if failures > tests or float(tests) != int(tests) or float(failures) != int(failures):
        raise _bad("failures is a whole number no greater than tests")


def replay(priors: Beliefs, evidence: list[Evidence]) -> Beliefs:
    """Current beliefs: the priors updated by every piece of evidence. Counts
    are applied in closed form, and then each factor's judgements together
    (see `judge`), so the order evidence arrived in does not matter."""
    beliefs = priors
    judged: dict[str, list[tuple[float, float, float]]] = {}
    for ev in evidence:
        if ev.likelihood_ratio is not None:
            judged.setdefault(ev.factor, []).append((ev.likelihood_ratio, ev.threshold, ev.weight))
        else:
            beliefs = apply_evidence(beliefs, ev)
    for factor, judgements in judged.items():
        beliefs = judge(beliefs, factor, judgements)
    return beliefs


def current_beliefs(risk: Risk) -> Beliefs:
    return replay(risk.priors, risk.evidence)


# --- summaries ---------------------------------------------------------------


def others_belief(stated: Range, costs: list[float], settings: Settings) -> LogNormalBelief:
    """What one event is believed to cost people outside the company: the
    stated range, updated by what confirmed losses actually cost them, exactly
    as the company's own magnitude is updated by its own costs."""
    holder = Beliefs(
        frequency=GammaBelief(shape=1, rate=1),
        magnitude=fit_lognormal(stated, settings.magnitude_prior_weight),
    )
    if costs:
        holder = update(holder, "magnitude", {"costs": list(costs)})
    return holder.magnitude


def summarize(beliefs: Beliefs) -> dict:
    """Mean and 5th/50th/95th percentiles of each factor, for display."""
    out: dict = {}
    f = beliefs.frequency
    g = stats.gamma(f.shape, scale=1 / f.rate)
    out["frequency"] = {
        "unit": "events per year",
        "mean": f.shape / f.rate,
        "p5": float(g.ppf(0.05)),
        "p50": float(g.ppf(0.5)),
        "p95": float(g.ppf(0.95)),
        "evidence_weight_years": f.rate,
    }
    if beliefs.vulnerability:
        v = beliefs.vulnerability
        b = stats.beta(v.a, v.b)
        out["vulnerability"] = {
            "unit": "probability an attempt becomes a loss",
            "mean": v.a / (v.a + v.b),
            "p5": float(b.ppf(0.05)),
            "p50": float(b.ppf(0.5)),
            "p95": float(b.ppf(0.95)),
            "evidence_weight_trials": v.a + v.b,
        }
    if beliefs.magnitude:
        m = beliefs.magnitude
        s = math.sqrt(m.sigma2 + m.tau2)
        out["magnitude"] = {
            "unit": "loss per event",
            "mean": math.exp(m.mu + (m.sigma2 + m.tau2) / 2),
            "p5": math.exp(m.mu - 1.6448536269514722 * s),
            "p50": math.exp(m.mu),
            "p95": math.exp(m.mu + 1.6448536269514722 * s),
            "evidence_weight_observations": m.sigma2 / m.tau2,
        }
    return out
