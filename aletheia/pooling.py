"""Pooling: a risk with little data of its own borrows strength from similar
risks in the register (DESIGN 5.2, STACK 6). Frequency is described here;
vulnerability and magnitude follow the same pattern below.

Members of a reference class are risks that name the same class and have the
same structure (a frequency of attempts or of losses; a rate that needs a
driver or not). Their yearly rates are taken to be drawn from one population,
Gamma with mean `m` and shape `a`. Each member contributes only what was
observed on it: events counted over years. The population is not estimated
as a single best fit but integrated over a fixed grid of `m` and `a`, which
is exact enough for two parameters, deterministic, and fast. A new member's
rate is then predicted from the population, and that prediction is matched
by its mean and variance to a Gamma, the family the engine updates in closed
form.

The class pulls only as hard as its members agree: members with very
different rates leave the population wide and the prediction weak. Pooling
happens when a starting prior is fitted, and the result is recorded with
it, so replaying an estimate never depends on other risks as they are now.
A risk is never pooled with its own data."""

from __future__ import annotations

import math

import numpy as np
from scipy import special

from .model import BetaBelief, GammaBelief, LogNormalBelief, Risk, RiskSpec
from .state import RegisterState

# A class is used only with at least this many other members that have been
# observed for a while.
MIN_MEMBERS = 3
MIN_YEARS = 0.5

# The hyperprior: the population's mean rate is log-uniform over a wide band
# around what the members show, and its shape, which says how alike members
# are, log-uniform between nearly unrelated and very alike.
_SHAPES = np.exp(np.linspace(math.log(0.2), math.log(50.0), 60))
_MEANS = 240
_BAND = 1e2


def class_key(name: str | None) -> str | None:
    """Reference classes match by name, ignoring case and spacing."""
    if not name:
        return None
    key = " ".join(name.lower().split())
    return key or None


def by_factor(record: dict | None) -> dict:
    """A risk's pooling record by factor. Records made before vulnerability
    and magnitude were pooled describe frequency alone."""
    if not record:
        return {}
    if "reference_class" in record:
        return {"frequency": record}
    return dict(record)


def _structure(spec: RiskSpec) -> tuple[bool, bool]:
    return (spec.vulnerability is not None, any(link.requires for link in spec.drivers))


def observed(risk: Risk) -> tuple[float, float]:
    """Events and years observed on a risk's frequency, as its estimate
    counts them (a quiet year behind a control counts for less)."""
    events = years = 0.0
    for ev in risk.evidence:
        if ev.kind != "observed" or ev.factor != "frequency" or ev.likelihood_ratio is not None:
            continue
        events += float(ev.observations.get("events", 0))
        years += float(ev.observations.get("years", 0)) * ev.scale
    return events, years


def attempts(risk: Risk) -> tuple[float, float]:
    """Attempts observed on a risk's vulnerability, and how many became losses."""
    trials = losses = 0.0
    for ev in risk.evidence:
        if ev.kind != "observed" or ev.factor != "vulnerability" or ev.likelihood_ratio is not None:
            continue
        trials += float(ev.observations.get("trials", 0))
        losses += float(ev.observations.get("losses", 0))
    return trials, losses


def costs(risk: Risk) -> list[float]:
    """Log costs observed on a risk's magnitude, as its estimate counts them
    (a loss behind a control is scaled up to what it would have been)."""
    out: list[float] = []
    for ev in risk.evidence:
        if ev.kind != "observed" or ev.factor != "magnitude" or ev.likelihood_ratio is not None:
            continue
        out += [math.log(c / ev.scale) for c in ev.observations.get("costs", []) if c > 0]
    return out


def _has_data(risk: Risk, factor: str) -> bool:
    if factor == "frequency":
        return observed(risk)[1] >= MIN_YEARS
    if factor == "vulnerability":
        return risk.spec.vulnerability is not None and attempts(risk)[0] >= 1
    return risk.spec.magnitude is not None and len(costs(risk)) >= 1


def members(
    state: RegisterState, spec: RiskSpec, exclude: str | None = None, factor: str = "frequency"
) -> list[Risk]:
    """The other risks in the same class, of the same structure, that have
    observed data on `factor`."""
    key = class_key(spec.reference_class)
    if key is None:
        return []
    shape = _structure(spec)
    out = []
    for risk in sorted(state.risks.values(), key=lambda r: r.id):
        if risk.id == exclude or risk.status != "active":
            continue
        if class_key(risk.spec.reference_class) != key or _structure(risk.spec) != shape:
            continue
        if _has_data(risk, factor):
            out.append(risk)
    return out


def population(data: list[tuple[float, float]]) -> GammaBelief:
    """What the members' counts say about a new member's rate: the
    predictive distribution over the population, matched to a Gamma."""
    events = np.array([k for k, _ in data])
    years = np.array([t for _, t in data])
    centre = (events.sum() + 0.5) / years.sum()
    means = centre * np.exp(np.linspace(-math.log(_BAND), math.log(_BAND), _MEANS))
    m, a = np.meshgrid(means, _SHAPES, indexing="ij")
    b = (a / m)[..., None]
    a3 = a[..., None]
    # Each member's count is negative binomial once its rate is integrated out.
    loglik = (
        special.gammaln(a3 + events)
        - special.gammaln(a3)
        - special.gammaln(events + 1)
        + a3 * np.log(b / (b + years))
        + events * np.log(years / (b + years))
    ).sum(axis=-1)
    weight = np.exp(loglik - loglik.max())
    weight /= weight.sum()
    # The Gamma closest to the predictive mixture matches its mean and its
    # mean log rate. (Matching the variance instead lets the least likely,
    # widest populations decide how much the class is worth.)
    mean = float((weight * m).sum())
    mean_log = float((weight * (special.digamma(a) - np.log(a / m))).sum())
    gap = math.log(mean) - mean_log  # > 0 for any spread at all
    shape = _shape_for(gap)
    return GammaBelief(shape=shape, rate=shape / mean)


def _shape_for(gap: float) -> float:
    """The Gamma shape `a` with log(a) - digamma(a) equal to `gap`."""
    lo, hi = 1e-4, 1e6
    for _ in range(200):
        mid = math.sqrt(lo * hi)
        if math.log(mid) - special.digamma(mid) > gap:
            lo = mid
        else:
            hi = mid
    return math.sqrt(lo * hi)


def pooled_frequency(
    state: RegisterState, spec: RiskSpec, stated: GammaBelief, exclude: str | None = None
) -> tuple[GammaBelief, dict | None]:
    """The starting frequency for a risk: the estimator's stated belief,
    combined with what its class shows where the class has enough members.
    Both are read as bodies of evidence (a Gamma(shape, rate) belief is
    worth `shape` events in `rate` years), so they add. Returns the belief
    and a record of the pooling, or the stated belief and None."""
    found = members(state, spec, exclude)
    if len(found) < MIN_MEMBERS:
        return stated, None
    data = [observed(r) for r in found]
    cls = population(data)
    combined = GammaBelief(shape=stated.shape + cls.shape, rate=stated.rate + cls.rate)
    return combined, {
        "reference_class": class_key(spec.reference_class),
        "members": len(found),
        "events": round(sum(k for k, _ in data), 6),
        "years": round(sum(t for _, t in data), 6),
        "class_prior": cls.model_dump(),
        "stated_prior": stated.model_dump(),
    }


# --- vulnerability: a Beta-binomial population ----------------------------------

_LOGITS = np.linspace(-9.0, 9.0, 181)
_CONCENTRATIONS = np.exp(np.linspace(math.log(0.5), math.log(200.0), 50))


def _beta_closest(mean_log_p: float, mean_log_q: float) -> BetaBelief:
    """The Beta whose E[log p] and E[log(1 - p)] are as given."""
    from scipy import optimize

    def gap(x):
        a, b = np.exp(x)
        total = special.digamma(a + b)
        return [
            special.digamma(a) - total - mean_log_p,
            special.digamma(b) - total - mean_log_q,
        ]

    p = math.exp(mean_log_p)
    sol = optimize.least_squares(gap, np.log([max(p, 1e-3) * 2, max(1 - p, 1e-3) * 2]))
    a, b = np.exp(sol.x)
    return BetaBelief(a=float(a), b=float(b))


def vulnerability_population(data: list[tuple[float, float]]) -> BetaBelief:
    """What members' attempts and losses say about a new member's chance
    that an attempt becomes a loss, matched to the closest Beta."""
    trials = np.array([n for n, _ in data])
    losses = np.array([k for _, k in data])
    p = 1 / (1 + np.exp(-_LOGITS))
    pp, cc = np.meshgrid(p, _CONCENTRATIONS, indexing="ij")
    a, b = (pp * cc)[..., None], ((1 - pp) * cc)[..., None]
    # Each member's losses are beta-binomial once its chance is integrated out.
    loglik = (special.betaln(a + losses, b + trials - losses) - special.betaln(a, b)).sum(axis=-1)
    # Uniform on the log-odds of the mean: the logit grid is evenly spaced.
    weight = np.exp(loglik - loglik.max())
    weight /= weight.sum()
    A, B = pp * cc, (1 - pp) * cc
    mean_log_p = float((weight * (special.digamma(A) - special.digamma(A + B))).sum())
    mean_log_q = float((weight * (special.digamma(B) - special.digamma(A + B))).sum())
    return _beta_closest(mean_log_p, mean_log_q)


# --- magnitude: a Normal population of typical losses ------------------------

_SPREADS = np.exp(np.linspace(math.log(0.05), math.log(5.0), 60))


def magnitude_population(data: list[tuple[float, int, float]]) -> tuple[float, float]:
    """What members' costs say about a new member's typical loss (the centre
    of its log costs): a Normal (mean, variance). Each member gives the mean
    of its log costs, how many, and its own spread of single losses."""
    means = np.array([m for m, _, _ in data])
    counts = np.array([n for _, n, _ in data])
    spreads = np.array([s2 for _, _, s2 in data])
    centre = float(means.mean())
    grid = centre + np.linspace(-6.0, 6.0, 241)
    M, S = np.meshgrid(grid, _SPREADS, indexing="ij")
    var = S[..., None] ** 2 + spreads / counts
    loglik = (-0.5 * (np.log(var) + (means - M[..., None]) ** 2 / var)).sum(axis=-1)
    weight = np.exp(loglik - loglik.max())
    weight /= weight.sum()
    # A mixture of Normals is projected to the Normal with its mean and variance.
    mean = float((weight * M).sum())
    variance = float((weight * (S**2 + M**2)).sum()) - mean**2
    return mean, max(variance, 1e-6)


# --- one entry point ------------------------------------------------------------


def pooled(state: RegisterState, spec: RiskSpec, factor: str, stated, exclude: str | None = None):
    """The starting belief about one factor: the estimator's, combined with
    what the class shows where it has enough members. Returns the belief and
    a record of the pooling, or the stated belief and None."""
    if factor == "frequency":
        return pooled_frequency(state, spec, stated, exclude)
    found = members(state, spec, exclude, factor)
    if len(found) < MIN_MEMBERS:
        return stated, None
    record = {"reference_class": class_key(spec.reference_class), "members": len(found)}
    if factor == "vulnerability":
        data = [attempts(r) for r in found]
        cls = vulnerability_population(data)
        # A Beta(a, b) belief is worth a losses in a + b attempts, so they add.
        combined = BetaBelief(a=stated.a + cls.a, b=stated.b + cls.b)
        record |= {
            "trials": sum(n for n, _ in data),
            "losses": sum(k for _, k in data),
            "class_prior": cls.model_dump(),
            "stated_prior": stated.model_dump(),
        }
        return combined, record
    data = []
    for r in found:
        logs = costs(r)
        data.append((sum(logs) / len(logs), len(logs), r.priors.magnitude.sigma2))
    mean, variance = magnitude_population(data)
    # Two Normal beliefs about the same centre combine by precision. The
    # spread of a single loss stays the estimator's.
    precision = 1 / stated.tau2 + 1 / variance
    combined = LogNormalBelief(
        mu=(stated.mu / stated.tau2 + mean / variance) / precision,
        tau2=1 / precision,
        sigma2=stated.sigma2,
    )
    record |= {
        "costs": sum(n for _, n, _ in data),
        "class_prior": {"mu": mean, "tau2": variance, "sigma2": stated.sigma2},
        "stated_prior": stated.model_dump(),
    }
    return combined, record
