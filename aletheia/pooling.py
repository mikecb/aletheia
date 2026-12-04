"""Pooling: a risk with little data of its own borrows strength from similar
risks in the register (DESIGN 5.2, STACK 6).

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

from .model import GammaBelief, Risk, RiskSpec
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


def members(state: RegisterState, spec: RiskSpec, exclude: str | None = None) -> list[Risk]:
    """The other risks in the same class, of the same structure, that have
    been observed long enough to say something."""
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
        if observed(risk)[1] >= MIN_YEARS:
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
