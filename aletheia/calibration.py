"""Scoring estimates against what happened (DESIGN 9).

Bayesian updating keeps beliefs consistent with the evidence; it cannot tell
whether the starting ranges and the judgements were any good. This module
checks that against outcomes, for each source of estimates, and turns the
record into the weight that source's next estimates are given.

`compute` is a pure function of the register and the time."""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
from scipy import stats

from . import inference
from .model import Beliefs, Evidence, Risk
from .state import RegisterState

ENGINE = "aletheia:engine"
YEAR = 365.25 * 86400

# How much a record must accumulate before it moves a weight far: a source
# starts at full weight and is pulled away from it as outcomes come in.
JUDGEMENT_PRIOR = 5.0
RANGE_PRIOR = 10.0
MIN_JUDGED_WEIGHT = 0.2
MIN_RANGE_FACTOR = 0.5
MIN_JUDGEMENT_AGE_DAYS = 30.0
FLAG_TAIL = 0.05


def source_of(principal: str) -> str:
    """The estimator a principal counts as. Every run of a platform agent
    role is one source, so its record accumulates across jobs."""
    parts = principal.split(":")
    return ":".join(parts[:2]) if parts[0] == "agent" and len(parts) >= 2 else principal


def judged_weight(calibration: dict | None, source: str) -> float:
    record = (calibration or {}).get("sources", {}).get(source)
    return record["judged_weight"] if record else 1.0


def range_factor(calibration: dict | None, source: str) -> float:
    record = (calibration or {}).get("sources", {}).get(source)
    return record["range_factor"] if record else 1.0


# --- outcomes ---------------------------------------------------------------


def _outcomes(state: RegisterState, risk: Risk, since: datetime, now: datetime):
    """What happened to a risk after `since`: attempts, losses, and costs."""
    losses = near = 0
    costs: list[float] = []
    for event in state.losses.values():
        if event.risk_id != risk.id or event.status != "confirmed":
            continue
        if not since <= event.occurred_at <= now:
            continue
        if event.kind == "loss":
            losses += 1
            if event.cost:
                costs.append(event.cost)
        else:
            near += 1
    return losses, near, costs


def _frequency_events(risk: Risk, losses: int, near: int) -> int:
    # With a vulnerability factor, frequency counts attempts; without one it
    # counts losses.
    return losses + near if risk.priors.vulnerability is not None else losses


def _count_logpmf(beliefs: Beliefs, k: int, years: float) -> float:
    """Log probability of k events in `years` under a Gamma belief about the rate."""
    f = beliefs.frequency
    if years <= 0:
        return 0.0
    return float(stats.nbinom.logpmf(k, f.shape, f.rate / (f.rate + years)))


def _count_interval(beliefs: Beliefs, years: float, confidence: float) -> tuple[float, float]:
    f = beliefs.frequency
    p = f.rate / (f.rate + years)
    lo, hi = (1 - confidence) / 2, (1 + confidence) / 2
    return float(stats.nbinom.ppf(lo, f.shape, p)), float(stats.nbinom.ppf(hi, f.shape, p))


def _cost_logpdf(beliefs: Beliefs, cost: float) -> float:
    m = beliefs.magnitude
    return float(stats.norm.logpdf(math.log(cost), m.mu, math.sqrt(m.sigma2 + m.tau2)))


def _split_logpmf(beliefs: Beliefs, losses: int, trials: int) -> float:
    v = beliefs.vulnerability
    return float(stats.betabinom.logpmf(losses, trials, v.a, v.b))


# --- the record -------------------------------------------------------------


def _blank() -> dict:
    return {
        "risks_estimated": 0,
        "years_observed": 0.0,
        "events_expected": 0.0,
        "events_observed": 0,
        "frequency_log_score": 0.0,
        "ranges_tested": 0,
        "ranges_hit": 0,
        "coverage_expected": 0.0,
        "judgements_scored": 0,
        "judgement_log_gain": 0.0,
    }


def _judgement_gain(
    state: RegisterState, risk: Risk, index: int, ev: Evidence, now: datetime
) -> float | None:
    """How much better (in log probability) the outcomes after a judgement
    were predicted with it than without it. Positive means it helped."""
    age = (now - ev.recorded_at).total_seconds()
    if age < MIN_JUDGEMENT_AGE_DAYS * 86400:
        return None
    before = risk.evidence[:index]
    with_it = inference.replay(risk.priors, [*before, ev])
    without = inference.replay(risk.priors, before)
    losses, near, costs = _outcomes(state, risk, ev.recorded_at, now)
    years = age / YEAR
    if ev.factor == "frequency":
        k = _frequency_events(risk, losses, near)
        return _count_logpmf(with_it, k, years) - _count_logpmf(without, k, years)
    if ev.factor == "vulnerability":
        if losses + near == 0:
            return None
        return _split_logpmf(with_it, losses, losses + near) - _split_logpmf(
            without, losses, losses + near
        )
    if not costs:
        return None
    return sum(_cost_logpdf(with_it, c) - _cost_logpdf(without, c) for c in costs)


def compute(state: RegisterState, now: datetime, past: RegisterState | None = None) -> dict:
    """Score every source against outcomes so far, flag estimates that
    outcomes have surprised, and check each scope's realised loss against
    what was predicted a year ago (`past` is the register as it was then)."""
    sources: dict[str, dict] = {}
    flags: list[dict] = []

    for risk in state.risks.values():
        since = risk.estimated_at or risk.created_at
        years = max(0.0, (now - since).total_seconds() / YEAR)
        losses, near, costs = _outcomes(state, risk, since, now)
        k = _frequency_events(risk, losses, near)
        prior = risk.priors

        if risk.estimated_by:
            rec = sources.setdefault(source_of(risk.estimated_by), _blank())
            rec["risks_estimated"] += 1
            rec["years_observed"] += years
            rec["events_expected"] += prior.frequency.shape / prior.frequency.rate * years
            rec["events_observed"] += k
            rec["frequency_log_score"] += _count_logpmf(prior, k, years)
            if years > 0:
                confidence = risk.spec.frequency.confidence
                lo, hi = _count_interval(prior, years, confidence)
                rec["ranges_tested"] += 1
                rec["ranges_hit"] += int(lo <= k <= hi)
                rec["coverage_expected"] += confidence
            if risk.spec.magnitude is not None:
                stated = risk.spec.magnitude
                for cost in costs:
                    rec["ranges_tested"] += 1
                    rec["ranges_hit"] += int(stated.low <= cost <= stated.high)
                    rec["coverage_expected"] += stated.confidence

        if years > 0 and k > 0:
            f = prior.frequency
            tail = float(stats.nbinom.sf(k - 1, f.shape, f.rate / (f.rate + years)))
            if tail < FLAG_TAIL:
                flags.append(
                    {
                        "risk_id": risk.id,
                        "scope_id": risk.scope_id,
                        "reason": (
                            f"{k} event(s) in {years:.1f} years; the starting estimate gave "
                            f"that or more a {tail:.1%} chance"
                        ),
                    }
                )
        if prior.magnitude is not None and costs:
            spread = math.sqrt(prior.magnitude.sigma2 + prior.magnitude.tau2)
            # Outside the central 98% of what the starting estimate allowed for.
            z = [(math.log(c) - prior.magnitude.mu) / spread for c in costs]
            for side, far in (
                ("above", [c for c, x in zip(costs, z, strict=True) if x > 2.326]),
                ("below", [c for c, x in zip(costs, z, strict=True) if x < -2.326]),
            ):
                if far:
                    extreme = max(far) if side == "above" else min(far)
                    flags.append(
                        {
                            "risk_id": risk.id,
                            "scope_id": risk.scope_id,
                            "reason": (
                                f"{len(far)} loss(es) far {side} what the starting estimate "
                                f"allowed for, the most extreme {extreme:,.0f}"
                            ),
                        }
                    )

        for index, ev in enumerate(risk.evidence):
            if ev.kind != "judged":
                continue
            gain = _judgement_gain(state, risk, index, ev, now)
            if gain is None:
                continue
            rec = sources.setdefault(source_of(ev.submitted_by), _blank())
            rec["judgements_scored"] += 1
            rec["judgement_log_gain"] += gain

    # A decision's expected gain is a range too, and is scored the same way
    # once the gain it actually brought has been recorded.
    for decision in state.decisions.values():
        if decision.expected_gain is None or decision.realised_gain is None:
            continue
        rec = sources.setdefault(source_of(decision.proposed_by), _blank())
        stated = decision.expected_gain
        rec["ranges_tested"] += 1
        rec["ranges_hit"] += int(stated.low <= decision.realised_gain <= stated.high)
        rec["coverage_expected"] += stated.confidence
        rec["gains_scored"] = rec.get("gains_scored", 0) + 1

    for rec in sources.values():
        n = rec["judgements_scored"]
        rec["judged_weight"] = float(
            np.clip(
                math.exp(rec["judgement_log_gain"] / (n + JUDGEMENT_PRIOR)), MIN_JUDGED_WEIGHT, 1.0
            )
        )
        tested = rec["ranges_tested"]
        if tested:
            expected = rec["coverage_expected"] / tested
            observed = (rec["ranges_hit"] + RANGE_PRIOR * expected) / (tested + RANGE_PRIOR)
            rec["range_factor"] = float(np.clip(observed / expected, MIN_RANGE_FACTOR, 1.0))
        else:
            rec["range_factor"] = 1.0
        rec["events_ratio"] = (
            rec["events_observed"] / rec["events_expected"] if rec["events_expected"] > 0 else None
        )

    unmatched = [
        {
            "event_id": e.id,
            "scope_id": e.scope_id,
            "kind": e.kind,
            "occurred_at": e.occurred_at.isoformat(),
            "cost": e.cost,
        }
        for e in state.losses.values()
        if e.status == "confirmed" and e.risk_id is None
    ]
    return {
        "as_of": now.isoformat(),
        "sources": sources,
        "flags": flags,
        "unmatched_events": unmatched,
        "scopes": _scope_checks(state, now, past),
    }


def _scope_checks(state: RegisterState, now: datetime, past: RegisterState | None) -> dict:
    """Realised loss over the last year against the distribution predicted a
    year ago, for each scope that existed then."""
    from . import exposure as exp

    out: dict[str, dict] = {}
    year_ago = now.timestamp() - YEAR
    for scope_id in state.scopes:
        inside = state.subtree(scope_id)
        realised = sum(
            e.cost or 0.0
            for e in state.losses.values()
            if e.status == "confirmed"
            and e.kind == "loss"
            and e.scope_id in inside
            and year_ago <= e.occurred_at.timestamp() <= now.timestamp()
        )
        check: dict = {"realised_12m": realised, "predicted": None}
        if past is not None and scope_id in past.scopes and past.active_risks():
            e = exp.scope_exposure(past, exp.Trials(past), scope_id)
            check["predicted"] = {
                "eal": e.eal,
                "tail": e.tail,
                # The share of predicted years that were no worse than this one.
                "percentile": float((e.loss <= realised).mean()),
            }
        out[scope_id] = check
    return out
