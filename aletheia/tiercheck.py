"""What confirmed outages say about a system's criticality tier
(DESIGN 10.10).

The risk function gives each tier a price for an hour down. Each confirmed
outage with a system, hours and a cost of its own gives what an hour cost.
A system whose outages another tier's price accounts for better than its own
tier's, by ten to one or more on at least two outages, is flagged: to the
risk function, to its owner, and on the risk feed. Nothing here changes a
tier, which is its owner's assertion in Nomos.
"""

from __future__ import annotations

import math

from scipy import stats

from .model import LossEvent, System, TierPrice

# How much better another tier's price must account for a system's outages
# than its own tier's, and on how many outages at least.
ODDS = 10.0
MIN_OUTAGES = 2


def outages(state, system: System) -> list[LossEvent]:
    """The confirmed outages of a system that can check its tier: a loss
    with its hours and a cost somebody knew. A cost taken from the tier's
    price says nothing about the price, and an outage from before the owner
    last asserted the tier is not held against that assertion."""
    return sorted(
        (
            e
            for e in state.losses.values()
            if e.status == "confirmed"
            and e.kind == "loss"
            and e.system == system.id
            and e.hours
            and e.cost
            and e.cost_from is None
            and (system.tier_since is None or e.occurred_at >= system.tier_since)
        ),
        key=lambda e: (e.occurred_at, e.id),
    )


def _log_probability(price: TierPrice, per_hour: list[float]) -> float:
    """How likely those costs of an hour are under a tier's price, read as
    the spread of a single outage's cost (a lognormal, as a magnitude is)."""
    r = price.per_hour
    z = stats.norm.ppf((1 + r.confidence) / 2)
    mu = (math.log(r.low) + math.log(r.high)) / 2
    sigma = (math.log(r.high) - math.log(r.low)) / (2 * z)
    return float(sum(stats.norm.logpdf(math.log(x), mu, sigma) for x in per_hour))


def evidence(state, system: System) -> dict | None:
    """What a system's outages say against its tier, or None: the tier it
    asserts, the tier whose price fits best, how many outages that rests on,
    and since when they are counted."""
    own = state.tier_prices.get(system.tier or "")
    if system.status != "active" or own is None:
        return None
    events = outages(state, system)
    if len(events) < MIN_OUTAGES:
        return None
    per_hour = [e.cost / e.hours for e in events if e.cost and e.hours]
    scores = {t: _log_probability(p, per_hour) for t, p in sorted(state.tier_prices.items())}
    best = max(scores, key=lambda t: (scores[t], t == own.tier))
    if best == own.tier or scores[best] - scores[own.tier] < math.log(ODDS):
        return None
    return {
        "asserted": system.tier,
        "suggests": best,
        "outages": len(events),
        "since": system.tier_since.isoformat() if system.tier_since else None,
        "events": [e.id for e in events],
    }


def all_evidence(state) -> dict[str, dict]:
    """Every flagged system's evidence, by system id."""
    out = {}
    for system in sorted(state.systems.values(), key=lambda s: s.id):
        found = evidence(state, system)
        if found:
            out[system.id] = found
    return out


def published(found: dict | None) -> dict | None:
    """The evidence as the risk feed carries it: no event ids, no money."""
    return {k: found[k] for k in ("asserted", "suggests", "outages", "since")} if found else None


# How many outages a tier needs before its price is scored, and how unlikely
# its record must be under the price's own claim before it is flagged.
MIN_SCORED = 3
SURPRISE = 0.05


def coverage(state) -> dict[str, dict]:
    """Each priced tier's price against what its systems' outages cost an
    hour, scored for coverage as ranges are (DESIGN 9): a range held with
    90% confidence should contain about nine outages in ten. A tier is
    flagged when so few fell inside that its own claim gave that less than
    a 5% chance, on three outages or more. Costs taken from the price
    itself are not counted, as for the tier check."""
    out = {}
    for tier, price in sorted(state.tier_prices.items()):
        r = price.per_hour
        per_hour = [
            e.cost / e.hours
            for system in sorted(state.systems.values(), key=lambda s: s.id)
            if system.tier == tier
            for e in outages(state, system)
            if e.cost and e.hours
        ]
        inside = sum(r.low <= x <= r.high for x in per_hour)
        chance = float(stats.binom.cdf(inside, len(per_hour), r.confidence)) if per_hour else None
        out[tier] = {
            "outages": len(per_hour),
            "inside": inside,
            "below": sum(x < r.low for x in per_hour),
            "above": sum(x > r.high for x in per_hour),
            "claimed": r.confidence,
            # The chance of so few inside if the range were as good as claimed.
            "chance": round(chance, 6) if chance is not None else None,
            "flagged": bool(
                len(per_hour) >= MIN_SCORED and chance is not None and chance < SURPRISE
            ),
            "price_set_at": price.set_at.isoformat(),
        }
    return out
