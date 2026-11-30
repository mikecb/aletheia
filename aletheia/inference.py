"""Bayesian estimation: fitting priors from calibrated ranges and updating them
with observed evidence. Every update is closed-form, so an estimate is a pure
function of its prior and its ordered evidence (DESIGN 5.2, STACK 6)."""

from __future__ import annotations

import math

import numpy as np
from scipy import optimize, stats

from .model import (
    AletheiaError,
    Beliefs,
    BetaBelief,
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

    def gap(params: np.ndarray) -> np.ndarray:
        a, b = np.exp(params)
        return np.array(
            [stats.beta.ppf(p_lo, a, b) - low, stats.beta.ppf(p_hi, a, b) - high]
        )

    mean = (low + high) / 2
    start = np.log([mean * 10, (1 - mean) * 10])
    sol = optimize.least_squares(gap, start, xtol=1e-12, ftol=1e-12)
    a, b = np.exp(sol.x)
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


def priors_from_spec(spec: RiskSpec, settings: Settings) -> Beliefs:
    return Beliefs(
        frequency=fit_gamma(spec.frequency),
        vulnerability=fit_beta(spec.vulnerability) if spec.vulnerability else None,
        magnitude=(
            fit_lognormal(spec.magnitude, settings.magnitude_prior_weight)
            if spec.magnitude
            else None
        ),
    )


# --- updating ----------------------------------------------------------------


def _bad(message: str) -> AletheiaError:
    return AletheiaError("invalid_input", message)


def check_observations(beliefs: Beliefs, factor: str, obs: dict) -> None:
    """Reject observations the factor's model cannot use."""
    if factor == "frequency":
        events, years = obs.get("events"), obs.get("years")
        if set(obs) != {"events", "years"} or not _nonneg(events) or not _pos(years):
            raise _bad("frequency observations are {events >= 0, years > 0}")
        if float(events) != int(events):
            raise _bad("events must be a whole number")
    elif factor == "vulnerability":
        if beliefs.vulnerability is None:
            raise _bad("this risk has no vulnerability factor")
        trials, losses = obs.get("trials"), obs.get("losses")
        if set(obs) != {"trials", "losses"} or not _nonneg(trials) or not _nonneg(losses):
            raise _bad("vulnerability observations are {trials, losses}")
        if losses > trials or float(trials) != int(trials) or float(losses) != int(losses):
            raise _bad("losses must be a whole number no greater than trials")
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


def _nonneg(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0


def _pos(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0


def update(beliefs: Beliefs, factor: str, obs: dict) -> Beliefs:
    """The posterior after one piece of observed evidence."""
    check_observations(beliefs, factor, obs)
    if factor == "frequency":
        f = beliefs.frequency
        new = GammaBelief(shape=f.shape + obs["events"], rate=f.rate + obs["years"])
        return beliefs.model_copy(update={"frequency": new})
    if factor == "vulnerability":
        v = beliefs.vulnerability
        assert v is not None
        new_v = BetaBelief(a=v.a + obs["losses"], b=v.b + obs["trials"] - obs["losses"])
        return beliefs.model_copy(update={"vulnerability": new_v})
    m = beliefs.magnitude
    assert m is not None
    logs = [math.log(c) for c in obs["costs"]]
    precision = 1 / m.tau2 + len(logs) / m.sigma2
    mu = (m.mu / m.tau2 + sum(logs) / m.sigma2) / precision
    new_m = LogNormalBelief(mu=mu, tau2=1 / precision, sigma2=m.sigma2)
    return beliefs.model_copy(update={"magnitude": new_m})


def replay(priors: Beliefs, evidence: list[Evidence]) -> Beliefs:
    """Current beliefs: the priors updated by each piece of evidence in order."""
    beliefs = priors
    for ev in evidence:
        beliefs = update(beliefs, ev.factor, ev.observations)
    return beliefs


def current_beliefs(risk: Risk) -> Beliefs:
    return replay(risk.priors, risk.evidence)


# --- summaries ---------------------------------------------------------------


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
