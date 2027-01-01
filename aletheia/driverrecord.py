"""What was stated about a driver, scored against the years on record
(DESIGN 10.12).

An observation of a driver may say which calendar year it is of. Those
years are the record of when the driver was present, and two stated beliefs
can be held against it: how much more often a linked risk happens in a year
the driver is present, and whether the driver, once present, tends to stay.

Each is scored as a condition's links are (links.py): the record is
predicted with what was stated and without it, and the log of the ratio
says which is the better account. Nothing here changes a simulation. A
record of a few years proves little, so each score comes with the counts
behind it, and is flagged only when it is ten to one against on enough to
count."""

from __future__ import annotations

import math
from datetime import UTC, datetime

from scipy import stats

from .model import Driver, DriverLink, Risk

# Ten to one against what was stated.
FLAG_AT = -math.log(10)
# On at least this many events, or years after a year it was present.
ENOUGH = 3


def years(driver: Driver) -> dict[int, bool]:
    """The calendar years the driver is on record for: present or not."""
    return {
        ev.year: bool(ev.observations.get("occurred"))
        for ev in driver.evidence
        if ev.year is not None and ev.kind == "observed"
    }


def _stated_chance(driver: Driver) -> float:
    if driver.prior is not None:
        return driver.prior.a / (driver.prior.a + driver.prior.b)
    return float(driver.probability or 0.0)


def _log_ratio(k: int, n: int, with_it: float, without: float) -> float:
    """How much likelier k of n is at one chance than at another, in logs."""
    a, b = min(max(with_it, 1e-9), 1 - 1e-9), min(max(without, 1e-9), 1 - 1e-9)
    return k * math.log(a / b) + (n - k) * math.log((1 - a) / (1 - b))


def stays(driver: Driver) -> dict | None:
    """Of the years after a year it was present, in how many it was present
    again, against what was stated about it staying and against a year drawn
    afresh. None where no two years in a row are on record from a year it
    was present."""
    rec = years(driver)
    after = [rec[y + 1] for y in sorted(rec) if rec[y] and y + 1 in rec]
    if not after:
        return None
    n, held = len(after), sum(after)
    p = _stated_chance(driver)
    if driver.persistent:
        s = 1.0
    elif driver.stays_range is not None:
        s = (driver.stays_range.low + driver.stays_range.high) / 2
    else:
        s = driver.stays or 0.0
    out: dict = {
        "years_after_a_year_present": n,
        "present_again_in": held,
        # What a year drawn afresh would give, and what was stated.
        "expected_if_drawn_afresh": round(p * n, 2),
        "expected_as_stated": round((s + (1 - s) * p) * n, 2),
    }
    if s > 0:
        gain = _log_ratio(held, n, s + (1 - s) * p, p)
        out["log_ratio_for_what_was_stated"] = round(gain, 3)
        out["flagged"] = n >= ENOUGH and gain <= FLAG_AT
        if out["flagged"]:
            out["why"] = "it has stayed less often than stated"
    else:
        # Nothing was stated: does the record say it lasts?
        chance = float(stats.binom.sf(held - 1, n, p))
        out["chance_of_so_many_if_drawn_afresh"] = round(chance, 4)
        out["flagged"] = n >= ENOUGH and chance < 0.05
        if out["flagged"]:
            out["why"] = "it has stayed more often than a year drawn afresh would"
    return out


def _exposure(risk: Risk, year: int, now: datetime) -> float:
    """The share of a calendar year the risk was on the register for."""
    start, end = datetime(year, 1, 1, tzinfo=UTC), datetime(year + 1, 1, 1, tzinfo=UTC)
    seen = min(end, now) - max(start, risk.created_at)
    return max(0.0, seen / (end - start))


def link(state, risk: Risk, link: DriverLink, now: datetime) -> dict | None:
    """A risk's confirmed events in the years its driver was present and in
    the years it was not, against the link's stated strength and against no
    link. How many events there were in all is held fixed, so the score says
    only whether the link puts them in the right years. None where the
    driver has no year on record while the risk was on the register, or the
    link says nothing of frequency."""
    driver = state.drivers.get(link.driver_id)
    if driver is None or (link.frequency_multiplier is None and not link.requires):
        return None
    rec = years(driver)
    exposure = {y: _exposure(risk, y, now) for y in rec}
    exposure = {y: x for y, x in exposure.items() if x > 0}
    if not exposure:
        return None
    counts = dict.fromkeys(exposure, 0)
    attempts = risk.priors.vulnerability is not None
    for e in state.losses.values():
        if e.risk_id != risk.id or e.status != "confirmed" or e.occurred_at.year not in counts:
            continue
        if e.kind == "loss" or attempts:
            counts[e.occurred_at.year] += 1
    n1 = sum(x for y, x in exposure.items() if rec[y])
    n0 = sum(x for y, x in exposure.items() if not rec[y])
    k1 = sum(k for y, k in counts.items() if rec[y])
    k0 = sum(k for y, k in counts.items() if not rec[y])
    out: dict = {
        "years_present": round(n1, 2),
        "events_in_them": k1,
        "years_absent": round(n0, 2),
        "events_in_them_absent": k0,
        "flagged": False,
    }
    if link.requires:
        # It cannot happen without the driver: an event in a year the driver
        # is on record as absent contradicts the link, however few.
        out["flagged"] = k0 > 0
        if k0:
            out["why"] = "it happened in a year the driver is on record as absent"
        return out
    if n1 > 0 and n0 > 0 and k1 and k0:
        out["times_as_frequent_on_record"] = round((k1 / n1) / (k0 / n0), 2)
    m = link.frequency_multiplier
    if n1 > 0 and n0 > 0 and k1 + k0 and m is not None and m != 1:
        gain = _log_ratio(k1, k1 + k0, m * n1 / (m * n1 + n0), n1 / (n1 + n0))
        out["log_ratio_for_the_link"] = round(gain, 3)
        out["flagged"] = k1 + k0 >= ENOUGH and gain <= FLAG_AT
        if out["flagged"]:
            out["why"] = "its events have not fallen in the years the link says"
    return out
