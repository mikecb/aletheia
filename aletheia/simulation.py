"""Monte Carlo simulation over shared trials (DESIGN 5.3, STACK 5).

Each trial is one possible next 12 months. Every driver and every risk draws
from its own random stream, so changing one risk never shifts another's
draws, and all vectors line up trial by trial: the exposure of any scope is
the element-wise sum of the vectors beneath it."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

import numpy as np
from scipy import stats

from . import inference
from .model import (
    AletheiaError,
    Beliefs,
    Condition,
    Control,
    Driver,
    DriverLink,
    Range,
    Settings,
)

MAX_EVENTS_PER_TRIAL = 5_000


def _stream(settings: Settings, *key: str) -> np.random.Generator:
    digest = hashlib.sha256("\x1f".join(key).encode()).digest()
    return np.random.default_rng(
        np.random.SeedSequence([settings.master_seed, int.from_bytes(digest[:8], "big")])
    )


def _uniform(settings: Settings, *key: str) -> np.ndarray:
    # Open interval, so inverse CDFs stay finite.
    u = _stream(settings, *key).random(settings.trials)
    return np.clip(u, 1e-12, 1 - 1e-12)


def shuffle(settings: Settings, cause: str, risk_id: str) -> np.ndarray:
    """An ordering of the trials, fixed for one shared cause and one risk: the
    risk sees the cause in the same share of years, and in different ones
    from every other risk (the dependence bracket, DESIGN 10.12)."""
    return _stream(settings, "dependence", "decouple", cause, risk_id).permutation(settings.trials)


def unnamed_cause(settings: Settings, probability: float, multiplier: float) -> np.ndarray:
    """What a shared cause nobody named multiplies every risk's frequency by
    in each trial: `multiplier` in the share of years it is present, scaled
    so that the mean over all years is 1."""
    on = _uniform(settings, "dependence", "unnamed") < probability
    return np.where(on, multiplier, 1.0) / (1 + probability * (multiplier - 1))


def _year(year: int) -> tuple[str, ...]:
    """What a yearly draw's stream is keyed by beyond its own name. The first
    year adds nothing, so a horizon's first year is the 12-month simulation."""
    return () if year == 1 else ("year", str(year))


def simulate_driver(
    driver: Driver,
    influences_on: dict[str, np.ndarray],
    settings: Settings,
    year: int = 1,
    was_present: np.ndarray | None = None,
    moved: np.ndarray | None = None,
) -> np.ndarray:
    """Whether the driver is present in each trial. A driver held as a belief
    has its probability drawn from that belief in every trial, so uncertainty
    about the world is part of every loss distribution that depends on it.
    `influences_on` gives, for each driver that influences this one, the
    trials in which it is present.

    Over a horizon, the belief drawn for a trial holds for all its years and
    only the yearly outcome is drawn afresh. A persistent driver that was
    present the year before (`was_present`) stays present. `moved` is what
    the controls that move it multiply its odds by in each trial."""
    belief = inference.driver_belief(driver)
    if belief is None:
        p: np.ndarray | float = driver.probability
    else:
        p = stats.beta.ppf(_uniform(settings, "driver", driver.id, "belief"), belief.a, belief.b)
    stated = [x.probability for x in driver.later if x.from_year <= year]
    if stated:
        p = _shifted(stated[-1], p, driver)
    for influence in driver.influenced_by:
        p = np.clip(p, 1e-12, 1 - 1e-12)
        odds = (
            p
            / (1 - p)
            * np.where(
                influences_on[influence.driver_id],
                strength(
                    settings,
                    influence.odds_multiplier,
                    influence.multiplier_range,
                    "driver",
                    driver.id,
                    "influence",
                    influence.driver_id,
                ),
                1.0,
            )
        )
        p = odds / (1 + odds)
    if moved is not None:
        p = np.clip(p, 1e-12, 1 - 1e-12)
        shifted = p / (1 - p) * moved
        p = shifted / (1 + shifted)
    present = _uniform(settings, "driver", driver.id, *_year(year)) < p
    if driver.persistent and was_present is not None:
        present = present | was_present
    elif was_present is not None and (driver.stays is not None or driver.stays_range is not None):
        # One that tends to last: held over with the chance it stays, and
        # otherwise drawn as any year is.
        chance = stays(settings, "driver", driver.id, driver.stays, driver.stays_range)
        held = _uniform(settings, "driver", driver.id, "stays", *_year(year)) < chance
        present = present | (was_present & held)
    return present


def strength(settings: Settings, multiplier: float, around: Range | None, *key: str):
    """A link's multiplier in each trial: the number, or where a range on it
    is given, a draw made once for a trial and kept for all its years, from
    a belief centred on the number and as wide as the range."""
    if around is None:
        return multiplier
    width = stats.norm.ppf((1 + around.confidence) / 2)
    sigma = (math.log(around.high) - math.log(around.low)) / (2 * width)
    z = stats.norm.ppf(_uniform(settings, *key, "strength"))
    return multiplier * np.exp(sigma * z)


def stays(settings: Settings, kind: str, key: str, number: float | None, belief: Range | None):
    """The chance a driver or a condition's band is held over a year, in each
    trial: the number, or where a range is given a draw from the belief
    fitted to it, made once for a trial and kept for all its years."""
    if belief is None:
        return number
    fitted = inference.fit_beta(belief)
    return stats.beta.ppf(_uniform(settings, kind, key, "stays", "belief"), fitted.a, fitted.b)


def simulate_condition(
    condition: Condition,
    settings: Settings,
    year: int = 1,
    was: np.ndarray | None = None,
    floor: int | None = None,
    shift: np.ndarray | None = None,
) -> np.ndarray:
    """The band a condition inside the company is in, in each trial. In the
    first year a measured condition is in its measured band in every trial;
    one that is not measured is drawn from its chances. In a later year each
    trial's band holds with the chance it `stays`, and otherwise is drawn
    afresh. `floor` is the band a decision taken holds it in at least, at
    some time in the year. `shift` is what the drivers it follows multiply
    the odds of the bands after the first by, in each trial."""
    band = _condition_band(condition, settings, year, was, shift)
    return band if floor is None else np.maximum(band, floor)


def _condition_band(
    condition: Condition,
    settings: Settings,
    year: int,
    was: np.ndarray | None,
    shift: np.ndarray | None = None,
) -> np.ndarray:
    n = settings.trials
    last = len(condition.bands) - 1
    u = _uniform(settings, "condition", condition.id, "band", *_year(year))
    if shift is None:
        drawn = np.minimum(np.searchsorted(np.cumsum(condition.chances), u), last)
    else:
        # The same draw against each trial's own chances: a larger shift
        # never puts a trial in a lower band.
        weights = np.asarray(condition.chances)[None, :] * np.column_stack(
            [np.ones(n)] + [shift] * last
        )
        edges = np.cumsum(weights, axis=1) / weights.sum(axis=1, keepdims=True)
        drawn = np.minimum((edges < u[:, None]).sum(axis=1), last)
    if was is None:
        if condition.state is not None:
            return np.full(n, condition.state)
        return drawn
    chance = stays(settings, "condition", condition.id, condition.stays, condition.stays_range)
    holds = _uniform(settings, "condition", condition.id, "stays", *_year(year)) < chance
    return np.where(holds, was, drawn)


def condition_signature(condition: Condition, drivers: dict[str, Driver] | None = None) -> list:
    """Everything that determines a condition's trials, for cache keys."""
    out = [
        condition.id,
        len(condition.bands),
        [round(c, 9) for c in condition.chances],
        condition.stays,
        condition.state,
    ]
    if condition.stays_range is not None:
        out.append(["stays", condition.stays_range.model_dump()])
    if condition.follows and drivers is not None:
        out.append(
            [
                [
                    driver_signature(drivers, f.driver_id),
                    horizon_signature(drivers, f.driver_id),
                    f.odds_multiplier,
                ]
                + ([f.multiplier_range.model_dump()] if f.multiplier_range else [])
                for f in condition.follows
                if f.driver_id in drivers
            ]
        )
    return out


def _shifted(stated: float, p, driver: Driver):
    """A later year's chance in each trial. It was stated beside the first
    year's, so whatever a trial believes about the first year relative to
    what was stated then, it believes about the later year too: the same
    change in odds. This carries both uncertainty and evidence forward."""
    if driver.prior is None:
        return stated
    first = driver.prior.a / (driver.prior.a + driver.prior.b)
    p = np.clip(p, 1e-12, 1 - 1e-12)
    odds = stated / (1 - stated) * (p / (1 - p)) / (first / (1 - first))
    return odds / (1 + odds)


def horizon_signature(drivers: dict[str, Driver], driver_id: str) -> list:
    """What determines a driver's later years beyond its first, for cache keys."""
    d = drivers[driver_id]
    return [
        d.id,
        d.persistent,
        [[x.from_year, x.probability] for x in d.later],
        d.prior.model_dump() if d.prior else None,
        [horizon_signature(drivers, i.driver_id) for i in d.influenced_by],
    ] + (
        [["stays", d.stays, d.stays_range.model_dump() if d.stays_range else None]]
        if d.stays is not None or d.stays_range is not None
        else []
    )


def driver_signature(drivers: dict[str, Driver], driver_id: str) -> list:
    """Everything that determines a driver's trials, for cache keys."""
    d = drivers[driver_id]
    belief = inference.driver_belief(d)
    return [
        d.id,
        d.probability,
        belief.model_dump() if belief else None,
        [
            [driver_signature(drivers, i.driver_id), i.odds_multiplier]
            + ([i.multiplier_range.model_dump()] if i.multiplier_range else [])
            for i in d.influenced_by
        ],
    ]


@dataclass(frozen=True)
class RiskTrials:
    events: np.ndarray  # int32: loss events in each trial
    loss: np.ndarray | None  # float64: loss in each trial; None for intangible


def simulate_events(
    risk_id: str,
    beliefs: Beliefs,
    links: list[DriverLink],
    driver_on: dict[str, np.ndarray],
    settings: Settings,
    controls: tuple[Control, ...] = (),
    year: int = 1,
    rate_factor: float = 1.0,
    once: bool = False,
    condition_factor: np.ndarray | None = None,
    control_odds: dict[str, np.ndarray] | None = None,
    raised: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Loss events in each trial for one year, the losses incidents cause
    among them, and what multiplies each loss."""
    own, cost_factor, legs = _events(
        risk_id,
        beliefs,
        links,
        driver_on,
        settings,
        controls,
        year,
        rate_factor,
        once,
        condition_factor,
        control_odds,
        raised,
    )
    return own + sum(legs.values(), np.zeros(settings.trials, dtype=np.int32)), cost_factor


def _events(
    risk_id: str,
    beliefs: Beliefs,
    links: list[DriverLink],
    driver_on: dict[str, np.ndarray],
    settings: Settings,
    controls: tuple[Control, ...] = (),
    year: int = 1,
    rate_factor: float = 1.0,
    once: bool = False,
    condition_factor: np.ndarray | None = None,
    control_odds: dict[str, np.ndarray] | None = None,
    raised: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """The risk's own loss events in each trial for one year, what multiplies
    each loss (its controls on magnitude, and the drivers that act on size),
    and for each driver that is an incident for it, the trials in which the
    incident causes it a loss. Parameters are drawn from current belief once per trial and
    hold for every year of it; whether a control works, and how many events
    happen, are drawn for each year.

    Draws use inverse CDFs of fixed uniforms: lowering a risk's frequency
    never raises its event count in any trial, which keeps what-if
    comparisons free of sampling noise.

    `control_odds` gives, for a control linked to conditions inside the
    company, what the odds it works are multiplied by in each trial. The
    bands are shared across risks, so controls a condition weakens fail
    together in the same trials. `raised` is what other risks that happened
    multiply its frequency by in each trial (`raise_factor`)."""
    n = settings.trials
    f = beliefs.frequency
    rate = stats.gamma.ppf(_uniform(settings, "risk", risk_id, "rate"), f.shape, scale=1 / f.rate)
    if beliefs.vulnerability is not None:
        v = beliefs.vulnerability
        rate = rate * stats.beta.ppf(_uniform(settings, "risk", risk_id, "vuln"), v.a, v.b)
    for link in links:
        # Without a driver it requires, the risk cannot happen.
        absent = 0.0 if link.requires else 1.0
        by = strength(
            settings,
            link.frequency_multiplier,
            link.multiplier_range,
            "risk",
            risk_id,
            "link",
            link.driver_id,
        )
        rate = rate * np.where(driver_on[link.driver_id], by, absent)
    cost_factor = np.ones(n)
    for link in links:
        if link.severity_multiplier is not None:
            # A driver that acts on size: every loss in a year it is present.
            cost_factor = cost_factor * np.where(
                driver_on[link.driver_id], link.severity_multiplier, 1.0
            )
    # What makes the risk's events more or less frequent, its drivers aside:
    # it does the same to the chance an incident causes it a loss.
    other: np.ndarray | float = 1.0
    for control in controls:
        odds = control_odds.get(control.id) if control_odds else None
        multiplier = _control_multiplier(control, settings, year, odds)
        if control.factor == "magnitude":
            cost_factor = cost_factor * multiplier
        else:
            # Losses happen at rate x vulnerability, so a control on either
            # scales the same product.
            other = other * multiplier
    # What controls on other risks do to this one while they are in place.
    other = other * rate_factor
    if condition_factor is not None:
        # The bands that conditions inside the company are in, in each trial.
        other = other * condition_factor
    if raised is not None:
        other = other * raised
    rate = rate * other
    events = stats.poisson.ppf(_uniform(settings, "risk", risk_id, "count", *_year(year)), rate)
    events = np.nan_to_num(events, nan=0.0).astype(np.int32)
    if once:
        # Something that cannot be undone happens at most once.
        events = np.minimum(events, 1)
    legs: dict[str, np.ndarray] = {}
    taken = events > 0
    for link in links:
        if link.strikes is None:
            continue
        # The incident is the driver being present; the draw is the risk's own.
        u = _uniform(settings, "risk", risk_id, "struck", link.driver_id, *_year(year))
        struck = driver_on[link.driver_id] & (u < np.minimum(link.strikes * other, 1.0))
        if once:
            struck = struck & ~taken
            taken = taken | struck
        legs[link.driver_id] = struck.astype(np.int32)
    return events, cost_factor, legs


def simulate_risk(
    risk_id: str,
    beliefs: Beliefs,
    links: list[DriverLink],
    driver_on: dict[str, np.ndarray],
    settings: Settings,
    controls: tuple[Control, ...] = (),
    year: int = 1,
    rate_factor: float = 1.0,
    once: bool = False,
    condition_factor: np.ndarray | None = None,
    control_odds: dict[str, np.ndarray] | None = None,
    raised: np.ndarray | None = None,
    incident_order: dict[str, np.ndarray] | None = None,
    durations: dict[str, Range] | None = None,
) -> RiskTrials:
    """Simulate one risk over one year: the next 12 months unless `year` says
    a later one. Parameters are drawn from current belief in every trial, so
    uncertainty about the risk is part of its loss distribution; they hold
    across a trial's years, and each year's events and their sizes are drawn
    afresh.

    A loss an incident causes is sized from the risk's own magnitude, with
    part of the draw the incident's: the same for every risk it strikes in
    that trial (`incident_size`). `incident_order` puts a driver's incidents
    in another order of trials for this risk, as its presence was.

    Where the incident has a length (`durations`, hours by driver) and the
    link says what an hour costs, the loss is the length times that cost:
    the length is the incident's draw, the same for every risk it strikes,
    and the cost of an hour is the risk's own."""
    n = settings.trials
    events, cost_factor, legs = _events(
        risk_id,
        beliefs,
        links,
        driver_on,
        settings,
        controls,
        year,
        rate_factor,
        once,
        condition_factor,
        control_odds,
        raised,
    )

    total = events + sum(legs.values(), np.zeros(n, dtype=np.int32))
    if beliefs.magnitude is None:
        return RiskTrials(events=total, loss=None)

    most = int(events.max(initial=0))
    if most > MAX_EVENTS_PER_TRIAL:
        raise AletheiaError(
            "invalid_input",
            f"risk {risk_id} produces over {MAX_EVENTS_PER_TRIAL} events in a year; "
            "model it as fewer, larger aggregate events",
        )
    m = beliefs.magnitude
    centre = m.mu + math.sqrt(m.tau2) * _stream(
        settings, "risk", risk_id, "centre"
    ).standard_normal(n)
    sigma = math.sqrt(m.sigma2)
    loss = np.zeros(n)
    for k in range(most):
        z = _stream(settings, "risk", risk_id, "size", str(k), *_year(year)).standard_normal(n)
        loss += np.where(events > k, np.exp(centre + sigma * z), 0.0)
    share = settings.incident_size_dependence
    for driver_id, struck in legs.items():
        shared = incident_size(settings, driver_id, year)
        if incident_order and driver_id in incident_order:
            shared = shared[incident_order[driver_id]]
        own = _stream(
            settings, "risk", risk_id, "struck", driver_id, "size", *_year(year)
        ).standard_normal(n)
        hourly = next(
            (x.cost_per_hour for x in links if x.driver_id == driver_id and x.cost_per_hour), None
        )
        if hourly is not None and durations and driver_id in durations:
            hours = _lognormal(durations[driver_id], shared)
            loss += np.where(struck > 0, hours * _lognormal(hourly, own), 0.0)
            continue
        z = share * shared + math.sqrt(1 - share**2) * own
        loss += np.where(struck > 0, np.exp(centre + sigma * z), 0.0)
    return RiskTrials(events=total, loss=loss * cost_factor)


def _lognormal(r: Range, z: np.ndarray) -> np.ndarray:
    """A range read as the spread of one quantity (a lognormal, as a
    magnitude is), at the standard normal draws `z`."""
    width = stats.norm.ppf((1 + r.confidence) / 2)
    mu = (math.log(r.low) + math.log(r.high)) / 2
    sigma = (math.log(r.high) - math.log(r.low)) / (2 * width)
    return np.exp(mu + sigma * z)


def durations(drivers: dict[str, Driver], links: list[DriverLink]) -> dict[str, Range]:
    """How long each incident that strikes a risk by the hour lasts."""
    return {
        link.driver_id: drivers[link.driver_id].lasts_hours
        for link in links
        if link.cost_per_hour is not None
        and link.driver_id in drivers
        and drivers[link.driver_id].lasts_hours is not None
    }


def incident_size(settings: Settings, driver_id: str, year: int = 1) -> np.ndarray:
    """How large an incident is in each trial, against what is usual: one
    draw for the driver, shared by every risk it strikes, so that their
    losses are large or small together."""
    return _stream(settings, "driver", driver_id, "incident", "size", *_year(year)).standard_normal(
        settings.trials
    )


def raise_factor(
    source_id: str,
    events: np.ndarray,
    multiplier: float,
    settings: Settings,
    year: int = 1,
    carried: np.ndarray | None = None,
) -> np.ndarray:
    """What a risk that happened multiplies another's frequency by, in each
    trial, in one simulated year. Where the source happens this year the
    other is raised for the rest of the year: the first of n events falls at
    the least of n moments spread evenly over the year, and the multiplier
    applies to the share of the year left after it. `carried` marks the
    trials still raised from an earlier year, for the whole of this one.
    The moment is the source's own draw, shared by everything it raises."""
    u = _uniform(settings, "risk", source_id, "raises", "when", *_year(year))
    left = np.where(events > 0, u ** (1.0 / np.maximum(events, 1)), 0.0)
    factor = 1 + (multiplier - 1) * left
    return factor if carried is None else np.where(carried, multiplier, factor)


def simulate_others(
    risk_id: str, events: np.ndarray, belief, settings: Settings, year: int = 1
) -> np.ndarray:
    """What each trial's events cost people outside the company. It is drawn
    for the events already simulated, so it happens in the same trials as the
    company's own loss, with sizes of its own. What is believed about the
    size holds across a trial's years; each year's sizes are drawn afresh."""
    n = len(events)
    centre = belief.mu + math.sqrt(belief.tau2) * _stream(
        settings, "risk", risk_id, "others", "centre"
    ).standard_normal(n)
    sigma = math.sqrt(belief.sigma2)
    loss = np.zeros(n)
    for k in range(min(int(events.max(initial=0)), MAX_EVENTS_PER_TRIAL)):
        z = _stream(settings, "risk", risk_id, "others", str(k), *_year(year)).standard_normal(n)
        loss += np.where(events > k, np.exp(centre + sigma * z), 0.0)
    return loss


def weakened(reliability, odds):
    """A reliability with the odds that it works multiplied by `odds`. A
    change in odds takes more from a weak control than a strong one, and never
    takes a reliability below zero or above one."""
    return reliability * odds / (1 - reliability + reliability * odds)


def control_works(
    control: Control, settings: Settings, year: int = 1, odds: np.ndarray | None = None
) -> np.ndarray:
    """Whether a control works in each trial, in one simulated year. Its
    reliability is drawn from its belief once per trial; `odds`, where given,
    is what the conditions it is linked to multiply the odds it works by.
    The draw is the control's own, so everything it does in a trial (to its
    risk, and to any driver it moves) happens or fails together."""
    w = inference.control_reliability(control)
    reliability = stats.beta.ppf(_uniform(settings, "control", control.id, "reliability"), w.a, w.b)
    if odds is not None:
        reliability = weakened(reliability, odds)
    return _uniform(settings, "control", control.id, "works", *_year(year)) < reliability


def driver_odds(control: Control, multiplier, works: np.ndarray) -> np.ndarray:
    """What a control multiplies a driver's odds by in each trial, given the
    trials it works in. A control already in place when the driver was
    estimated is measured against how reliably it worked then, so recording
    it changes nothing until its reliability moves; a new one counts in the
    years it works, as far as it covers."""
    if control.included_in_estimate:
        then = control.reliability.a / (control.reliability.a + control.reliability.b)
        return np.power(multiplier, works - then)
    return np.where(works, 1 + (multiplier - 1) * control.covers, 1.0)


def _control_multiplier(
    control: Control, settings: Settings, year: int = 1, odds: np.ndarray | None = None
) -> np.ndarray:
    """What a control multiplies its factor by in each trial. Its reduction
    and its reliability are drawn from their beliefs, and in each simulated
    year it either works or does not. `odds`, where given, is what the
    conditions it is linked to multiply the odds it works by in each trial."""
    r = control.reduction
    reduction = stats.beta.ppf(_uniform(settings, "control", control.id, "reduction"), r.a, r.b)
    works = control_works(control, settings, year, odds)
    multiplier = 1 - reduction * works * control.covers
    if control.included_in_estimate:
        # Already in the risk's estimate: only departures from its baseline count.
        multiplier = multiplier / (1 - control.baseline)
    return multiplier


def cache_key(
    risk_id: str,
    beliefs: Beliefs,
    links: list[DriverLink],
    drivers: dict[str, Driver],
    settings: Settings,
    controls: tuple[Control, ...] = (),
    rate_factor: float = 1.0,
    once: bool = False,
    conditions: list | None = None,
) -> str:
    """Identifies a risk's trial vector by everything that determines it."""
    doc = {
        "risk": risk_id,
        "beliefs": beliefs.model_dump(),
        "links": [
            [link.frequency_multiplier, driver_signature(drivers, link.driver_id), link.requires]
            + (
                [link.severity_multiplier, link.strikes]
                if link.severity_multiplier is not None or link.strikes is not None
                else []
            )
            + ([link.multiplier_range.model_dump()] if link.multiplier_range else [])
            + (
                [
                    "by the hour",
                    link.cost_per_hour.model_dump(),
                    lasts.model_dump() if (lasts := drivers[link.driver_id].lasts_hours) else None,
                ]
                if link.cost_per_hour
                else []
            )
            for link in links
        ],
        "seed": settings.master_seed,
        "trials": settings.trials,
    }
    if any(link.strikes is not None for link in links):
        doc["incident_size_dependence"] = settings.incident_size_dependence
    if controls:
        doc["controls"] = [
            [
                c.id,
                c.factor,
                c.reduction.model_dump(),
                inference.control_reliability(c).model_dump(),
                c.included_in_estimate,
                c.baseline,
                round(c.covers, 3),
            ]
            for c in controls
        ]
    if rate_factor != 1.0:
        doc["rate_factor"] = round(rate_factor, 6)
    if once:
        doc["once"] = True
    if conditions:
        doc["conditions"] = conditions
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


# --- measures ----------------------------------------------------------------


def tail_count(settings: Settings) -> int:
    return max(1, math.ceil(settings.trials * (1 - settings.tail_level) - 1e-9))


def simulate_gain(key: str, gain, settings: Settings) -> np.ndarray:
    """What a decision gains in each simulated year, from its calibrated range:
    log-normal where the range is all positive, normal where it reaches zero
    or below. Drawn on its own stream, so it is independent of every loss."""
    u = _uniform(settings, "gain", key)
    lo_q, hi_q = (1 - gain.confidence) / 2, (1 + gain.confidence) / 2
    z_lo, z_hi = stats.norm.ppf(lo_q), stats.norm.ppf(hi_q)
    z = stats.norm.ppf(u)
    if gain.low > 0:
        mu = (math.log(gain.low) * z_hi - math.log(gain.high) * z_lo) / (z_hi - z_lo)
        sigma = (math.log(gain.high) - math.log(gain.low)) / (z_hi - z_lo)
        return np.exp(mu + sigma * z)
    mu = (gain.low * z_hi - gain.high * z_lo) / (z_hi - z_lo)
    sigma = (gain.high - gain.low) / (z_hi - z_lo)
    return mu + sigma * z


def worst_trials(loss: np.ndarray, settings: Settings) -> np.ndarray:
    """Indices of the trials that make up the tail."""
    k = tail_count(settings)
    return np.argpartition(loss, len(loss) - k)[len(loss) - k :]


def expected_loss(loss: np.ndarray) -> float:
    return float(loss.mean())


def tail_loss(loss: np.ndarray, settings: Settings) -> float:
    """Expected shortfall: the mean loss over the worst trials."""
    return float(loss[worst_trials(loss, settings)].mean())
