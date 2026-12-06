"""Learning and scoring the links from conditions inside the company
(DESIGN 10.7).

A condition's links are beliefs. Each band after the first has a shared
correction, learned from every linked risk's losses (or every linked
control's test failures) in that band against what the stated figures
predicted for the time spent there, and each member departs from the shared
correction only as far as its own record shows: the shape of a reference
class pooling its members.

Each side of a condition is also scored. The record is predicted with the
stated link and without it, holding fixed how many events the link expects
in all; the log of the ratio says whether the link has put them in the
right bands. A link whose predictions have not been better is counted for
less, down to a floor, and flagged to the risk function. This is how an
indicator that people learned to manage, rather than the condition it
measured, stops counting."""

from __future__ import annotations

import math
from datetime import datetime

from . import inference, simulation
from .model import Condition, LinkLearning

# How many events (or test failures) the shared correction's prior is worth.
SHARED_PRIOR = 4.0
# How many a member's own departure from the shared correction is held to.
DEPARTURE_PRIOR = 4.0
# The least a link is counted for, however poorly it has predicted.
FLOOR = 0.25
# A link counted for this or less is flagged to the risk function.
FLAG_AT = 0.5
YEAR_SECONDS = 365.25 * 86400


def weight(gain: float) -> float:
    """How far a link is counted, from the log ratio of how probable the record
    was with it to without it. With even odds beforehand, the chance it is the
    better account is 1 / (1 + e^-gain); counted in full at even odds or better,
    in proportion below, never under the floor."""
    return max(FLOOR, min(1.0, 2 / (1 + math.exp(-gain))))


def spells(condition: Condition, until: datetime) -> list[tuple[datetime, datetime, int]]:
    """The spans of time the condition's band is known, up to `until`: each
    start, end and band, as measured and raised by decisions taken."""
    points = {s.at for s in condition.history}
    points |= {x for s in condition.decided for x in (s.start, s.until)}
    points = sorted(p for p in points if p < until) + [until]
    out = []
    for start, end in zip(points, points[1:], strict=False):
        band = condition.band_on(start)
        if band is not None and end > start:
            out.append((start, end, band))
    return out


def _years_in_bands(
    condition: Condition, until: datetime, since: datetime | None = None
) -> list[float]:
    """Years spent in each band up to `until`, counting only from `since`
    where given: a member's record covers only the time it has been watched."""
    years = [0.0] * len(condition.bands)
    for start, end, band in spells(condition, until):
        if since is not None:
            start = max(start, since)
        if end > start:
            years[band] += (end - start).total_seconds() / YEAR_SECONDS
    return years


def _corrections(observed: dict, expected: dict, bands: int) -> tuple[list, dict]:
    """The shared correction for each band after the first, and each member's,
    from what was observed against what was expected: {member: [per band]}."""
    shared = [1.0] * bands
    for b in range(1, bands):
        seen = sum(o[b] for o in observed.values())
        due = sum(e[b] for e in expected.values())
        shared[b] = (SHARED_PRIOR + seen) / (SHARED_PRIOR + due)
    own = {
        m: [1.0]
        + [
            (DEPARTURE_PRIOR + observed[m][b]) / (DEPARTURE_PRIOR / shared[b] + expected[m][b])
            for b in range(1, bands)
        ]
        for m in observed
    }
    return shared, own


def _risk_side(state, condition: Condition, now: datetime) -> dict:
    bands = len(condition.bands)
    observed, expected, gain = {}, {}, 0.0
    stated: dict[str, list[float]] = {}
    member_years: list[list[float]] = []
    condition_years = _years_in_bands(condition, now)
    for risk in sorted(state.active_risks(), key=lambda r: r.id):
        link = next((x for x in risk.spec.conditions if x.condition_id == condition.id), None)
        if link is None:
            continue
        f = inference.current_beliefs(risk).frequency
        rate = f.shape / f.rate  # events a year in the usual band
        m = [1.0] + [link.multipliers.get(b, 1.0) for b in condition.bands[1:]]
        split = risk.priors.vulnerability is not None
        # Events and time are both counted over the same window: from when the
        # risk was registered, as its own estimate counts them. Time in a band
        # before then, with no record of what happened in it, would be
        # expected to hold events that nobody was there to count.
        since = risk.created_at
        years = _years_in_bands(condition, now, since)
        seen = [0] * bands
        for e in state.losses.values():
            if (
                e.risk_id == risk.id
                and e.status == "confirmed"
                and (e.kind == "loss" or split)
                and condition.id in e.in_bands
                and since <= e.occurred_at <= now
            ):
                seen[condition.bands.index(e.in_bands[condition.id])] += 1
        due = [rate * m[b] * years[b] for b in range(bands)]
        observed[risk.id], expected[risk.id], stated[risk.id] = seen, due, m
        member_years.append(years)
        # Scored against the same total spread evenly over the time: has the
        # link put the events in the bands they happened in?
        total_due, total_years = sum(due), sum(years)
        if total_due > 0 and total_years > 0:
            for b in range(bands):
                if seen[b] and due[b] > 0:
                    gain += seen[b] * math.log(due[b] / (total_due * years[b] / total_years))
    shared, own = _corrections(observed, expected, bands)
    w = weight(gain)
    return {
        "in_use": {
            rid: {condition.bands[b]: (stated[rid][b] * own[rid][b]) ** w for b in range(1, bands)}
            for rid in observed
        },
        "summary": {
            "members": len(observed),
            "by_band": {
                condition.bands[b]: {
                    "years": round(condition_years[b], 3),
                    # Each member's time in the band since it was registered, summed.
                    "risk_years": round(sum(y[b] for y in member_years), 3),
                    "events": sum(o[b] for o in observed.values()),
                    "expected": round(sum(e[b] for e in expected.values()), 3),
                    "correction": round(shared[b], 3),
                }
                for b in range(bands)
            },
            "log_gain": round(gain, 3),
            "counted_for": round(w, 3),
            "flagged": bool(observed) and w <= FLAG_AT,
        },
    }


def _control_side(state, condition: Condition) -> dict:
    bands = len(condition.bands)
    observed, expected, gain = {}, {}, 0.0
    stated: dict[str, list[float]] = {}
    tests_by_band = [0] * bands
    for control in sorted(state.controls.values(), key=lambda c: c.id):
        if control.status != "active":
            continue
        link = next((x for x in control.conditions if x.condition_id == condition.id), None)
        if link is None:
            continue
        w_ = inference.control_reliability(control)
        p = w_.a / (w_.a + w_.b)  # how reliably it works in the usual band
        o = [1.0] + [
            link.odds.get(b, condition.control_odds.get(b, 1.0)) for b in condition.bands[1:]
        ]
        seen, due = [0.0] * bands, [0.0] * bands
        for ev in control.evidence:
            if condition.id not in ev.in_bands:
                continue
            b = condition.bands.index(ev.in_bands[condition.id])
            n, failed = ev.observations["tests"], ev.observations["failures"]
            q1 = 1 - float(simulation.weakened(p, o[b]))  # chance it fails, with the link
            q0 = 1 - p  # and without it
            seen[b] += failed
            due[b] += n * q1
            tests_by_band[b] += n
            if 0 < q0 < 1 and 0 < q1 < 1:
                gain += failed * math.log(q1 / q0) + (n - failed) * math.log((1 - q1) / (1 - q0))
        observed[control.id], expected[control.id], stated[control.id] = seen, due, o
    shared, own = _corrections(observed, expected, bands)
    w = weight(gain)
    return {
        "in_use": {
            cid: {
                # Failures at c times the rate predicted: the odds it works
                # are about 1 / c of what was stated.
                condition.bands[b]: (stated[cid][b] / own[cid][b]) ** w
                for b in range(1, bands)
            }
            for cid in observed
        },
        "summary": {
            "members": len(observed),
            "by_band": {
                condition.bands[b]: {
                    "tests": tests_by_band[b],
                    "failures": sum(o[b] for o in observed.values()),
                    "expected_failures": round(sum(e[b] for e in expected.values()), 3),
                    "correction": round(shared[b], 3),
                }
                for b in range(bands)
            },
            "log_gain": round(gain, 3),
            "counted_for": round(w, 3),
            "flagged": bool(observed) and w <= FLAG_AT,
        },
    }


def learn(state, now: datetime) -> dict[str, LinkLearning]:
    """What every condition's links have learned from the record up to now."""
    out = {}
    for cid, condition in sorted(state.conditions.items()):
        risks = _risk_side(state, condition, now)
        controls = _control_side(state, condition)
        out[cid] = LinkLearning(
            at=now,
            risk_multipliers={
                rid: {b: round(x, 6) for b, x in m.items()} for rid, m in risks["in_use"].items()
            },
            control_odds={
                c: {b: round(x, 6) for b, x in o.items()} for c, o in controls["in_use"].items()
            },
            risks=risks["summary"],
            controls=controls["summary"],
        )
    return out
