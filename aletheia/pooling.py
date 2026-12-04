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
A risk is never pooled with its own data.

A class may also carry outside data, recorded by the risk function: an
industry count of events over many firm-years, of losses among attempts, or
the median and 90th percentile of many firms' losses. A pooled figure across
many firms says where the population's centre is, not how much firms differ,
so it enters the likelihood for the centre alone, raised to the power of its
relevance (1 for data on firms like ours, less the less they are). How much
members differ is then left to the members, or with none, to the hyperprior.
A class with outside data pools from its first risk."""

from __future__ import annotations

import math
import re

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


def canonical(state: RegisterState, name: str | None) -> str | None:
    """The class a name belongs to: its key, or the class it was merged into."""
    key = class_key(name)
    return state.class_aliases.get(key, key) if key else None


# --- similar classes ------------------------------------------------------------

_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from", "has", "have",
    "in", "into", "is", "it", "its", "of", "on", "or", "our", "that", "the", "their",
    "this", "to", "was", "we", "were", "which", "with", "would", "when", "will", "not",
}  # fmt: skip


def words(text: str) -> list[str]:
    """Words for matching: lowercased, common words dropped, plurals and
    common endings trimmed."""
    out = []
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w in _STOP or len(w) < 3:
            continue
        for end, to in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
            if w.endswith(end) and len(w) - len(end) >= 4:
                w = w[: -len(end)] + to
                break
        out.append(w)
    return out


def similar(text: str, classes: dict[str, str]) -> dict[str, float]:
    """How alike `text` is to each class, from 0 to 1: the cosine of their
    words, weighted so that words shared by every class count for little.
    `classes` gives each class's own text (its name and what its members
    say)."""
    docs = {k: words(v) for k, v in classes.items()}
    if not docs:
        return {}
    n = len(docs)
    seen: dict[str, int] = {}
    for ws in docs.values():
        for w in set(ws):
            seen[w] = seen.get(w, 0) + 1

    def vector(ws: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for w in ws:
            out[w] = out.get(w, 0.0) + math.log(1 + n / seen.get(w, 1))
        return out

    query = vector(words(text))
    qn = math.sqrt(sum(v * v for v in query.values()))
    scores = {}
    for k, ws in docs.items():
        v = vector(ws)
        vn = math.sqrt(sum(x * x for x in v.values()))
        dot = sum(query.get(w, 0.0) * x for w, x in v.items())
        scores[k] = dot / (qn * vn) if qn and vn else 0.0
    return scores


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


# Recorded outside data for a class and factor lives under this key in state.
def data_key(reference_class: str, factor: str) -> str:
    return f"{reference_class}|{factor}"


def outside(state: RegisterState, spec: RiskSpec, factor: str) -> dict | None:
    """The outside data recorded for this risk's class and factor, if it
    applies to a risk of this shape. Industry counts of events are counts
    over all years, so they apply only to a risk that needs no driver, and
    only if they count what its frequency counts."""
    key = canonical(state, spec.reference_class)
    if key is None:
        return None
    found = state.class_data.get(data_key(key, factor))
    if found is None:
        return None
    if factor == "frequency":
        counts_attempts, needs_driver = _structure(spec)
        wanted = "attempts" if counts_attempts else "losses"
        if needs_driver or found["data"]["counts"] != wanted:
            return None
    if factor == "vulnerability" and spec.vulnerability is None:
        return None
    return found


_Z90 = 1.2815515655446004  # the 90th percentile of a standard Normal


def magnitude_summary(data: dict) -> tuple[float, float, float]:
    """The centre of outside losses' log costs, its sampling variance, and
    the variance of log costs across all the firms counted: they spread by
    the 90th percentile's distance from the median, and their mean is known
    to that over the number of losses."""
    centre = math.log(data["median"])
    spread = ((math.log(data["p90"]) - centre) / _Z90) ** 2
    return centre, spread / data["losses"], spread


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
    key = canonical(state, spec.reference_class)
    if key is None:
        return []
    shape = _structure(spec)
    out = []
    for risk in sorted(state.risks.values(), key=lambda r: r.id):
        if risk.id == exclude or risk.status != "active":
            continue
        if canonical(state, risk.spec.reference_class) != key or _structure(risk.spec) != shape:
            continue
        if _has_data(risk, factor):
            out.append(risk)
    return out


def population(
    data: list[tuple[float, float]], extra: tuple[float, float, float] | None = None
) -> GammaBelief:
    """What the members' counts say about a new member's rate: the
    predictive distribution over the population, matched to a Gamma.
    `extra` is outside data: (events, firm-years, relevance)."""
    events = np.array([k for k, _ in data], dtype=float)
    years = np.array([t for _, t in data], dtype=float)
    total_events, total_years = events.sum(), years.sum()
    if extra is not None:
        total_events += extra[0]
        total_years += extra[1]
    centre = (total_events + 0.5) / total_years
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
    if extra is not None:
        # Counts pooled across many firms: Poisson about the population mean.
        k, t, relevance = extra
        loglik = loglik + relevance * (k * np.log(m * t) - m * t)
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
    extra = outside(state, spec, "frequency")
    if len(found) < MIN_MEMBERS and extra is None:
        return stated, None
    data = [observed(r) for r in found]
    cls = population(
        data,
        None
        if extra is None
        else (extra["data"]["events"], extra["data"]["firm_years"], extra["relevance"]),
    )
    combined = GammaBelief(shape=stated.shape + cls.shape, rate=stated.rate + cls.rate)
    return combined, {
        "reference_class": canonical(state, spec.reference_class),
        "members": len(found),
        "events": round(sum(k for k, _ in data), 6),
        "years": round(sum(t for _, t in data), 6),
        "class_prior": cls.model_dump(),
        "stated_prior": stated.model_dump(),
    } | _outside_record(extra)


def _outside_record(extra: dict | None) -> dict:
    if extra is None:
        return {}
    return {
        "outside": {
            "data": extra["data"],
            "relevance": extra["relevance"],
            "source": extra["source"],
        }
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


def vulnerability_population(
    data: list[tuple[float, float]], extra: tuple[float, float, float] | None = None
) -> BetaBelief:
    """What members' attempts and losses say about a new member's chance
    that an attempt becomes a loss, matched to the closest Beta. `extra` is
    outside data: (attempts, losses, relevance)."""
    trials = np.array([n for n, _ in data], dtype=float)
    losses = np.array([k for _, k in data], dtype=float)
    p = 1 / (1 + np.exp(-_LOGITS))
    pp, cc = np.meshgrid(p, _CONCENTRATIONS, indexing="ij")
    a, b = (pp * cc)[..., None], ((1 - pp) * cc)[..., None]
    # Each member's losses are beta-binomial once its chance is integrated out.
    loglik = (special.betaln(a + losses, b + trials - losses) - special.betaln(a, b)).sum(axis=-1)
    if extra is not None:
        # Attempts pooled across many firms: binomial about the population mean.
        n, k, relevance = extra
        loglik = loglik + relevance * (k * np.log(pp) + (n - k) * np.log1p(-pp))
    # Uniform on the log-odds of the mean: the logit grid is evenly spaced.
    weight = np.exp(loglik - loglik.max())
    weight /= weight.sum()
    A, B = pp * cc, (1 - pp) * cc
    mean_log_p = float((weight * (special.digamma(A) - special.digamma(A + B))).sum())
    mean_log_q = float((weight * (special.digamma(B) - special.digamma(A + B))).sum())
    return _beta_closest(mean_log_p, mean_log_q)


# --- magnitude: a Normal population of typical losses ------------------------

_SPREADS = np.exp(np.linspace(math.log(0.05), math.log(5.0), 60))


def magnitude_population(
    data: list[tuple[float, int, float]], extra: tuple[float, float, float] | None = None
) -> tuple[float, float]:
    """What members' costs say about a new member's typical loss (the centre
    of its log costs): a Normal (mean, variance). Each member gives the mean
    of its log costs, how many, and its own spread of single losses. `extra`
    is outside data: (centre of log costs, its sampling variance, relevance,
    the variance of log costs across all the firms counted)."""
    means = np.array([m for m, _, _ in data], dtype=float)
    counts = np.array([n for _, n, _ in data], dtype=float)
    spreads = np.array([s2 for _, _, s2 in data], dtype=float)
    centre = float(means.mean()) if len(data) else extra[0]
    grid = centre + np.linspace(-6.0, 6.0, 241)
    M, S = np.meshgrid(grid, _SPREADS, indexing="ij")
    var = S[..., None] ** 2 + spreads / counts
    loglik = (-0.5 * (np.log(var) + (means - M[..., None]) ** 2 / var)).sum(axis=-1)
    if extra is not None:
        # Losses pooled across many firms: their mean log cost is about the
        # population's centre.
        at, sampling, relevance, spread = extra
        loglik = loglik + relevance * (-0.5 * (at - M) ** 2 / sampling)
        # Their spread is firms' typical losses differing and single losses
        # differing within a firm together, so firms differ by no more.
        loglik = np.where(S**2 <= max(spread, _SPREADS[0] ** 2), loglik, -np.inf)
    weight = np.exp(loglik - loglik.max())
    weight /= weight.sum()
    # A mixture of Normals is projected to the Normal with its mean and variance.
    mean = float((weight * M).sum())
    variance = float((weight * (S**2 + M**2)).sum()) - mean**2
    return mean, max(variance, 1e-6)


def _magnitude_extra(extra: dict) -> tuple[float, float, float, float]:
    centre, sampling, spread = magnitude_summary(extra["data"])
    return centre, sampling, extra["relevance"], spread


def can_pool(state: RegisterState, spec: RiskSpec, factor: str) -> bool:
    """Whether a new risk like `spec` would have this factor pooled now."""
    if outside(state, spec, factor) is not None:
        return True
    return len(members(state, spec, factor=factor)) >= MIN_MEMBERS


# --- one entry point ------------------------------------------------------------


def pooled(state: RegisterState, spec: RiskSpec, factor: str, stated, exclude: str | None = None):
    """The starting belief about one factor: the estimator's, combined with
    what the class shows where it has enough members. Returns the belief and
    a record of the pooling, or the stated belief and None."""
    if factor == "frequency":
        return pooled_frequency(state, spec, stated, exclude)
    found = members(state, spec, exclude, factor)
    extra = outside(state, spec, factor)
    if len(found) < MIN_MEMBERS and extra is None:
        return stated, None
    record = {"reference_class": canonical(state, spec.reference_class), "members": len(found)}
    record |= _outside_record(extra)
    if factor == "vulnerability":
        data = [attempts(r) for r in found]
        cls = vulnerability_population(
            data,
            None
            if extra is None
            else (extra["data"]["attempts"], extra["data"]["losses"], extra["relevance"]),
        )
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
    mean, variance = magnitude_population(
        data,
        None if extra is None else _magnitude_extra(extra),
    )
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
