"""Exposure of scopes against their budgets: roll-up, measures, contributions,
budget states, and the allocation invariant (DESIGN 5.4, 5.5, 6)."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from . import inference, simulation
from .model import AletheiaError, Budget, Limits, Settings
from .simulation import RiskTrials
from .state import RegisterState

_EPS = 1e-9


def exceeds(measure: float, limit: float) -> bool:
    """Whether a measure is over a limit, ignoring differences that are only
    floating-point rounding (sums of large amounts differ in the last digits
    depending on the order they are added)."""
    return measure > limit + _EPS + 1e-9 * abs(limit)


YEAR = timedelta(days=365.25)


def created(by_year: dict[int, float] | None, start: datetime, end: datetime) -> float:
    """How much exposure is created between two moments, in ordinary years'
    worth: the time between them, with each calendar year weighted by what
    the risk says was created in it."""
    if end <= start:
        return 0.0
    if not by_year:
        return (end - start) / YEAR
    total = 0.0
    for year in range(start.year, end.year + 1):
        opens = max(start, datetime(year, 1, 1, tzinfo=start.tzinfo))
        closes = min(end, datetime(year + 1, 1, 1, tzinfo=start.tzinfo))
        if closes > opens:
            total += by_year.get(year, 1.0) * ((closes - opens) / YEAR)
    return total


def covered(control, risk, at: datetime | None, counted: float = 0.0):
    """The control as it stands at a moment: the share of the risk's exposure
    it covers then.

    A control that protects only what is created after it covers the share of
    the still-live exposure created since, where exposure stays live for as
    long as the risk says it lasts and is created evenly unless the risk says
    how much was created in each year. A planned
    control covers the part recorded as done, and of the rest the share
    `counted`, each step's part from that step's date."""
    lasts = risk.spec.exposure_lasts_years

    def banked(since: datetime | None) -> float:
        if not control.from_now_on or lasts is None or at is None or since is None:
            return 1.0
        oldest = at - YEAR * lasts
        live = created(risk.spec.exposure_by_year, oldest, at)
        if live <= 0:
            return 1.0
        return created(risk.spec.exposure_by_year, max(since, oldest), at) / live

    if control.planned_for is None:
        share = banked(control.in_place_since)
    else:
        share = control.progress * banked(control.progress_at)
        reached = control.progress
        for on, step in steps(control):
            top = min(step, counted)
            if top > reached:
                share += (top - reached) * banked(on)
                reached = top
    return control if share == control.covers else control.model_copy(update={"covers": share})


def working_controls(state: RegisterState, risk) -> tuple:
    """What lowers a risk today: the controls in place, and the part of each
    planned control that is recorded as done."""
    at = state.as_of
    done = [c for c in state.controls_on(risk.id, planned=True) if c.progress > 0]
    return tuple(
        covered(c, risk, at)
        for c in sorted([*state.controls_on(risk.id), *done], key=lambda c: c.id)
    )


def others_belief(state: RegisterState, risk):
    """A risk's loss to others as now believed: its stated range, updated by
    what its confirmed losses cost people outside the company."""
    costs = [
        e.cost_to_others
        for e in sorted(state.losses.values(), key=lambda e: (e.occurred_at, e.id))
        if e.risk_id == risk.id and e.status == "confirmed" and e.cost_to_others
    ]
    return inference.others_belief(risk.spec.loss_to_others, costs, state.settings)


def spillover(state: RegisterState, risk_id: str, controls_on) -> float:
    """What controls on other risks multiply this risk's rate by. Each counts
    as far as it is in effect: `controls_on(risk_id)` gives the controls
    working on a risk at the moment in question, with what each covers."""
    factor = 1.0
    for source in sorted({c.risk_id for c in state.controls.values() if c.also_affects}):
        if source == risk_id or source not in state.risks:
            continue
        for control in controls_on(source):
            for effect in control.also_affects:
                if effect.risk_id == risk_id:
                    factor *= 1 + (effect.frequency_multiplier - 1) * control.covers
    return factor


def condition_links(state: RegisterState, risk) -> list:
    """A risk's links to conditions that exist, with each condition."""
    return [
        (link, state.conditions[link.condition_id])
        for link in risk.spec.conditions
        if link.condition_id in state.conditions
    ]


def year_floor(state: RegisterState, condition, year: int = 1) -> int | None:
    """The band decisions taken hold a condition in at least, at some time in
    the given simulated year."""
    if state.as_of is None or not condition.decided:
        return None
    start = state.as_of + (year - 1) * YEAR
    return condition.floor(start, start + YEAR)


def movers(state: RegisterState, controls_on) -> dict[str, list]:
    """For each driver, the controls that move it and what each multiplies
    its odds by, as far as each is in effect: `controls_on(risk_id)` gives
    the controls working on a risk at the moment in question."""
    out: dict[str, list] = {}
    sources = sorted(
        {c.risk_id for c in state.controls.values() if c.moves_drivers and c.status == "active"}
    )
    for risk_id in sources:
        if risk_id not in state.risks or state.risks[risk_id].status != "active":
            continue
        for control in controls_on(risk_id):
            for effect in control.moves_drivers:
                if effect.driver_id in state.drivers:
                    out.setdefault(effect.driver_id, []).append((control, effect))
    return out


def reached_by_driver(state: RegisterState, driver_id: str) -> list:
    """The active risks that depend on a driver: linked to it or to a driver
    it influences, or, through a condition that follows one of those, linked
    to the condition or defended by a control the condition weakens."""
    drivers, frontier = {driver_id}, [driver_id]
    while frontier:
        current = frontier.pop()
        for d in state.drivers.values():
            if d.id not in drivers and any(i.driver_id == current for i in d.influenced_by):
                drivers.add(d.id)
                frontier.append(d.id)
    conditions = {
        c.id for c in state.conditions.values() if any(f.driver_id in drivers for f in c.follows)
    }
    weakened = {
        c.risk_id
        for c in state.controls.values()
        if c.status == "active" and any(x.condition_id in conditions for x in c.conditions)
    }
    return [
        r
        for r in sorted(state.active_risks(), key=lambda r: r.id)
        if r.id in weakened
        or any(link.driver_id in drivers for link in r.spec.drivers)
        or any(link.condition_id in conditions for link in r.spec.conditions)
    ]


def circle(state: RegisterState) -> str | None:
    """A circle in what depends on what, described, or None: a driver
    depends on the drivers that influence it and the controls that move it,
    such a control on the conditions that weaken it, and a condition on the
    drivers it follows. Each is drawn once a year after what it depends on,
    so nothing may, through the others, depend on itself."""
    moved_by: dict[str, list] = {}
    for c in state.controls.values():
        if c.status == "active":
            for effect in c.moves_drivers:
                moved_by.setdefault(effect.driver_id, []).append(c)

    def needs(kind: str, key: str) -> list[tuple[str, str]]:
        if kind == "driver" and key in state.drivers:
            return [("driver", i.driver_id) for i in state.drivers[key].influenced_by] + [
                ("control", c.id) for c in moved_by.get(key, [])
            ]
        if kind == "control":
            return [("condition", link.condition_id) for link in state.controls[key].conditions]
        if kind == "condition" and key in state.conditions:
            return [("driver", f.driver_id) for f in state.conditions[key].follows]
        return []

    def name(node: tuple[str, str]) -> str:
        held = {"driver": state.drivers, "condition": state.conditions}.get(node[0], state.controls)
        return f"{node[0]} {held[node[1]].name}" if node[1] in held else f"{node[0]} {node[1]}"

    done: set[tuple[str, str]] = set()

    def walk(node: tuple[str, str], path: list[tuple[str, str]]) -> str | None:
        if node in path:
            return " depends on ".join(name(n) for n in [*path[path.index(node) :], node])
        if node in done:
            return None
        for nxt in needs(*node):
            found = walk(nxt, [*path, node])
            if found:
                return found
        done.add(node)
        return None

    for driver_id in sorted(moved_by):
        found = walk(("driver", driver_id), [])
        if found:
            return found
    return None


class World:
    """The drivers and the conditions inside the company in one simulated
    year, in each trial. Each is drawn after what it depends on: a driver
    after the drivers that influence it and the controls that move it, a
    control after the conditions that weaken it, a condition after the
    drivers it follows. `before` is the year before, for what stays or
    holds; `controls_on(risk_id)` gives the controls in effect this year."""

    def __init__(
        self,
        state: RegisterState,
        year: int = 1,
        before: World | None = None,
        controls_on=None,
    ):
        self.state = state
        self.year = year
        self._before = before
        self._controls_on = controls_on or (
            lambda risk_id: working_controls(state, state.risks[risk_id])
        )
        self._movers: dict[str, list] | None = None
        self._drawing: set[str] = set()
        self.drivers: dict[str, np.ndarray] = {}
        self.bands: dict[str, np.ndarray] = {}

    def movers(self, driver_id: str) -> list:
        if self._movers is None:
            self._movers = movers(self.state, self._controls_on)
        return self._movers.get(driver_id, [])

    def works(self, control) -> np.ndarray:
        """The trials a control works in this year: the same draw its own
        risk is simulated with."""
        odds = control_odds(self.state, [control], self.band)
        return simulation.control_works(
            control, self.state.settings, self.year, (odds or {}).get(control.id)
        )

    def _enter(self, what: str) -> None:
        # Writes are checked for circles (`circle`); this stops a register
        # that has one all the same from never returning.
        if what in self._drawing:
            raise AletheiaError(
                "conflict", f"{what} depends on itself through controls, drivers and conditions"
            )
        self._drawing.add(what)

    def driver(self, driver_id: str) -> np.ndarray:
        if driver_id not in self.drivers:
            self._enter(f"driver {driver_id}")
            driver = self.state.drivers[driver_id]
            moved = None
            for control, effect in self.movers(driver_id):
                multiplier = simulation.strength(
                    self.state.settings,
                    effect.odds_multiplier,
                    effect.multiplier_range,
                    "control",
                    control.id,
                    "moves",
                    driver_id,
                )
                by = simulation.driver_odds(control, multiplier, self.works(control))
                moved = by if moved is None else moved * by
            self.drivers[driver_id] = simulation.simulate_driver(
                driver,
                {i.driver_id: self.driver(i.driver_id) for i in driver.influenced_by},
                self.state.settings,
                self.year,
                self._before.driver(driver_id) if self._before else None,
                moved,
            )
            self._drawing.discard(f"driver {driver_id}")
        return self.drivers[driver_id]

    def band(self, condition_id: str) -> np.ndarray:
        if condition_id not in self.bands:
            self._enter(f"condition {condition_id}")
            c = self.state.conditions[condition_id]
            shift = None
            for follow in c.follows:
                if follow.driver_id in self.state.drivers:
                    by = simulation.strength(
                        self.state.settings,
                        follow.odds_multiplier,
                        follow.multiplier_range,
                        "condition",
                        c.id,
                        "follows",
                        follow.driver_id,
                    )
                    on = np.where(self.driver(follow.driver_id), by, 1.0)
                    shift = on if shift is None else shift * on
            self.bands[condition_id] = simulation.simulate_condition(
                c,
                self.state.settings,
                self.year,
                self._before.band(condition_id) if self._before else None,
                year_floor(self.state, c, self.year),
                shift,
            )
            self._drawing.discard(f"condition {condition_id}")
        return self.bands[condition_id]

    def settle(self, driver_ids) -> None:
        """Draw the year for the given drivers and every condition, and let go
        of the year before."""
        for driver_id in driver_ids:
            self.driver(driver_id)
        for condition_id in sorted(self.state.conditions):
            self.band(condition_id)
        self._before = None


def reach(state: RegisterState, risk, controls, controls_on, year: int = 1) -> list:
    """What controls that move drivers contribute to a risk's cache key:
    every one that moves a driver the risk depends on, directly, through a
    driver that influences it, or through a condition that follows it."""
    by_driver = movers(state, controls_on)
    if not by_driver:
        return []
    seen_drivers: set[str] = set()
    seen_conditions: set[str] = set()
    out: list = []

    def via_condition(c) -> None:
        if c.id in seen_conditions:
            return
        seen_conditions.add(c.id)
        for follow in c.follows:
            via_driver(follow.driver_id)

    def via_driver(driver_id: str) -> None:
        if driver_id in seen_drivers or driver_id not in state.drivers:
            return
        seen_drivers.add(driver_id)
        for influence in state.drivers[driver_id].influenced_by:
            via_driver(influence.driver_id)
        for control, effect in by_driver.get(driver_id, []):
            out.append(
                [
                    driver_id,
                    control.id,
                    effect.odds_multiplier,
                    effect.multiplier_range.model_dump() if effect.multiplier_range else None,
                    round(control.covers, 3),
                    inference.control_reliability(control).model_dump(),
                    control.reliability.model_dump() if control.included_in_estimate else None,
                    controls_condition_key(state, [control], year),
                ]
            )
            for _, c in control_condition_links(state, control):
                via_condition(c)

    for link in risk.spec.drivers:
        via_driver(link.driver_id)
    for _, c in condition_links(state, risk):
        via_condition(c)
    for control in controls:
        for _, c in control_condition_links(state, control):
            via_condition(c)
    return out


def risk_band_multipliers(link, condition, risk_id: str) -> list[float]:
    """What each of a condition's bands multiplies a linked risk's frequency
    by: 1 in the first band, then what its link has learned where it has, and
    what was stated otherwise."""
    learned = condition.learned.risk_multipliers.get(risk_id) if condition.learned else None
    return [1.0] + [
        (learned or {}).get(b, link.multipliers.get(b, 1.0)) for b in condition.bands[1:]
    ]


def condition_key(state: RegisterState, risk, year: int = 1) -> list:
    """What a risk's conditions contribute to its cache key."""
    return [
        [
            risk_band_multipliers(link, c, risk.id),
            simulation.condition_signature(c, state.drivers),
            year_floor(state, c, year),
        ]
        for link, c in condition_links(state, risk)
    ]


def condition_factor(state: RegisterState, risk, bands_on) -> np.ndarray | None:
    """What a risk's conditions multiply its frequency by in each trial, given
    `bands_on(condition_id)`, the band each trial is in; None if it has none."""
    links = condition_links(state, risk)
    if not links:
        return None
    factor = np.ones(state.settings.trials)
    for link, c in links:
        table = np.array(risk_band_multipliers(link, c, risk.id))
        factor = factor * table[bands_on(c.id)]
    return factor


def control_condition_links(state: RegisterState, control) -> list:
    """A control's links to conditions that exist, with each condition."""
    return [
        (link, state.conditions[link.condition_id])
        for link in control.conditions
        if link.condition_id in state.conditions
    ]


def control_band_odds(link, condition, control_id: str | None = None) -> list[float]:
    """What each of a condition's bands multiplies the odds a linked control
    works by: 1 in the first band, then what the link has learned where it
    has, and otherwise the control's own figure where it gives one and the
    condition's shared one where it does not."""
    learned = (
        condition.learned.control_odds.get(control_id) if condition.learned and control_id else None
    )
    return [1.0] + [
        (learned or {}).get(b, link.odds.get(b, condition.control_odds.get(b, 1.0)))
        for b in condition.bands[1:]
    ]


def control_odds(state: RegisterState, controls, bands_on) -> dict[str, np.ndarray] | None:
    """For each control linked to conditions, what they multiply the odds it
    works by in each trial, given `bands_on(condition_id)`; None if none is."""
    out: dict[str, np.ndarray] = {}
    for control in controls:
        for link, c in control_condition_links(state, control):
            table = np.array(control_band_odds(link, c, control.id))
            if np.all(table == 1.0):
                continue
            out[control.id] = out.get(control.id, 1.0) * table[bands_on(c.id)]
    return out or None


def controls_condition_key(state: RegisterState, controls, year: int = 1) -> list:
    """What conditions acting on a risk's controls contribute to its cache key."""
    return [
        [
            control.id,
            control_band_odds(link, c, control.id),
            simulation.condition_signature(c, state.drivers),
            year_floor(state, c, year),
        ]
        for control in controls
        for link, c in control_condition_links(state, control)
    ]


def odds_now(state: RegisterState, control) -> float:
    """What the bands a control's conditions are in now multiply the odds it
    works by: measured, or held there by a decision. A condition in neither
    counts for nothing."""
    odds = 1.0
    for link, c in control_condition_links(state, control):
        band = c.band_at(state.as_of)
        if band:
            odds *= control_band_odds(link, c, control.id)[band]
    return odds


def bands_now(state: RegisterState, control) -> dict[str, str]:
    """The band each of a control's conditions is known to be in now."""
    out = {}
    for _, c in control_condition_links(state, control):
        band = c.band_at(state.as_of)
        if band is not None:
            out[c.id] = c.bands[band]
    return out


def band_multiplier(state: RegisterState, risk) -> float:
    """What a risk's measured conditions multiply its frequency by now, for
    scaling what is observed of it to its rate in the usual band. A condition
    that is not measured counts for nothing here."""
    factor = 1.0
    for link, c in condition_links(state, risk):
        band = c.band_at(state.as_of)
        if band:
            factor *= risk_band_multipliers(link, c, risk.id)[band]
    return factor


def raisers(state: RegisterState) -> dict[str, list]:
    """For each risk, the active risks that make it more (or less) likely
    when they happen, each with its link, in a fixed order."""
    out: dict[str, list] = {}
    for source in sorted(state.active_risks(), key=lambda r: r.id):
        for link in source.spec.raises:
            target = state.risks.get(link.risk_id)
            if target is not None and target.status == "active" and target.id != source.id:
                out.setdefault(target.id, []).append((source, link))
    return out


def raise_circle(state: RegisterState) -> str | None:
    """A circle among the risks that raise one another, described, or None.
    A risk is simulated after the risks that raise it, so none may, through
    others, raise itself."""
    by_target = raisers(state)
    done: set[str] = set()

    def walk(risk_id: str, path: list[str]) -> str | None:
        if risk_id in path:
            circle = [*path[path.index(risk_id) :], risk_id]
            return " is raised by ".join(state.risks[r].spec.title for r in circle)
        if risk_id in done:
            return None
        for source, _ in by_target.get(risk_id, []):
            found = walk(source.id, [*path, risk_id])
            if found:
                return found
        done.add(risk_id)
        return None

    for risk_id in sorted(by_target):
        found = walk(risk_id, [])
        if found:
            return found
    return None


def raise_order(state: RegisterState, wanted: list) -> list:
    """The given risks and every risk that, directly or through others,
    raises one of them, each after the risks that raise it."""
    by_target = raisers(state)
    out: list = []
    seen: set[str] = set()

    def place(risk) -> None:
        if risk.id in seen:
            return
        seen.add(risk.id)
        for source, _ in by_target.get(risk.id, []):
            place(source)
        out.append(risk)

    for risk in wanted:
        place(risk)
    return out


@dataclass(frozen=True)
class Variant:
    """The register simulated with its dependence changed, for the dependence
    bracket (DESIGN 10.12). Neither changes any risk's own expected loss.

    `decouple` names one shared cause, ("driver" or "condition", id): every
    risk linked to it is simulated against its own reshuffling of the years
    the cause is present in, so each keeps the cause's effect on itself and
    loses what it shared with the others. `unnamed` is (probability,
    multiplier): a cause nobody named, present in that share of years, that
    multiplies every risk's frequency when it is, scaled so that each risk's
    expected frequency is unchanged."""

    decouple: tuple[str, str] | None = None
    unnamed: tuple[float, float] | None = None


class Trials:
    """Trial vectors for every active risk in a register, computed on demand
    and cached by content, so only risks that changed are re-simulated."""

    def __init__(self, state: RegisterState, cache=None, variant: Variant | None = None):
        self.state = state
        self._cache = cache
        self._variant = variant or Variant()
        self._controls_on = lambda rid: working_controls(state, state.risks[rid])
        self._world = World(state, controls_on=self._controls_on)
        self._risks: dict[str, RiskTrials] = {}
        self._keys: dict[str, str] = {}
        self._simulating: set[str] = set()
        self._raisers = raisers(state)

    def condition(self, condition_id: str) -> np.ndarray:
        return self._world.band(condition_id)

    def driver(self, driver_id: str) -> np.ndarray:
        return self._world.driver(driver_id)

    def risk(self, risk_id: str) -> RiskTrials:
        if risk_id in self._risks:
            return self._risks[risk_id]
        if risk_id in self._simulating:
            # Writes are checked for circles (`raise_circle`).
            raise AletheiaError(
                "conflict", f"risk {risk_id} raises itself through the risks it raises"
            )
        self._simulating.add(risk_id)
        risk = self.state.risks[risk_id]
        settings = self.state.settings
        beliefs = inference.current_beliefs(risk)
        links = risk.spec.drivers
        controls = working_controls(self.state, risk)
        pushed = spillover(self.state, risk_id, self._controls_on)
        once = risk.spec.irreversible
        # Risks that make this one likelier when they happen, simulated first.
        sources = [(src, link) for src, link in self._raisers.get(risk_id, []) if src.live]
        raised, raised_key = None, []
        for src, link in sources:
            events = self.risk(src.id).events
            by = simulation.raise_factor(
                src.id, events, link.frequency_multiplier, self.state.settings
            )
            raised = by if raised is None else raised * by
            raised_key.append(["raised_by", self._keys[src.id], link.frequency_multiplier])
        driver_on = {link.driver_id: self.driver(link.driver_id) for link in links}
        kind, cause = self._variant.decouple or (None, None)
        order: np.ndarray | None = None

        def bands_on(condition_id: str) -> np.ndarray:
            band = self.condition(condition_id)
            return band[order] if order is not None and condition_id == cause else band

        incident_order: dict[str, np.ndarray] = {}
        if kind == "driver" and cause in driver_on:
            incident_order[cause] = simulation.shuffle(settings, cause, risk_id)
            driver_on[cause] = driver_on[cause][incident_order[cause]]
            raised_key.append(["decoupled", kind, cause])
        elif kind == "condition" and cause in {
            c.id
            for _, c in condition_links(self.state, risk)
            + [x for control in controls for x in control_condition_links(self.state, control)]
        }:
            order = simulation.shuffle(settings, cause, risk_id)
            raised_key.append(["decoupled", kind, cause])
        if self._variant.unnamed is not None:
            by = simulation.unnamed_cause(settings, *self._variant.unnamed)
            raised = by if raised is None else raised * by
            raised_key.append(["unnamed", *self._variant.unnamed])
        key = simulation.cache_key(
            risk_id,
            beliefs,
            links,
            self.state.drivers,
            self.state.settings,
            controls,
            pushed,
            once,
            condition_key(self.state, risk)
            + controls_condition_key(self.state, controls)
            + reach(self.state, risk, controls, self._controls_on)
            + raised_key,
        )
        trials = self._cache.get_trials(key) if self._cache else None
        if trials is None:
            trials = simulation.simulate_risk(
                risk_id,
                beliefs,
                links,
                driver_on,
                self.state.settings,
                controls,
                rate_factor=pushed,
                once=once,
                condition_factor=condition_factor(self.state, risk, bands_on),
                control_odds=control_odds(self.state, controls, bands_on),
                raised=raised,
                incident_order=incident_order,
                durations=simulation.durations(self.state.drivers, links),
            )
            if self._cache:
                self._cache.put_trials(key, trials)
        self._risks[risk_id] = trials
        self._keys[risk_id] = key
        self._simulating.discard(risk_id)
        return trials


@dataclass
class Exposure:
    scope_id: str
    loss: np.ndarray
    eal: float
    tail: float
    # risk id -> (share of EAL, share of tail), for priced risks touching the scope
    contributions: dict[str, tuple[float, float]]
    # harm class -> probability of at least one event in the year
    intangible: dict[str, float]
    # harm class -> risk id -> probability of that risk's event
    intangible_risks: dict[str, dict[str, float]] = field(default_factory=dict)
    # The share of these measures that is allowance for what is not modelled.
    unmodelled: float = 0.0
    # Loss to people outside the company: expected, tail, and by risk. Beside
    # the company's own loss, never part of it. None where no risk states any.
    others: tuple[float, float] | None = None
    others_by_risk: dict[str, float] = field(default_factory=dict)


def scope_exposure(state: RegisterState, trials: Trials, scope_id: str) -> Exposure:
    """Everything a scope and its descendants are exposed to."""
    settings = state.settings
    inside = state.subtree(scope_id)
    total = np.zeros(settings.trials)
    parts: dict[str, np.ndarray] = {}
    classes = state.harm_class_ids()
    any_event = {c: np.zeros(settings.trials, dtype=bool) for c in classes}
    by_class: dict[str, dict[str, float]] = {c: {} for c in classes}

    outside = np.zeros(settings.trials)
    outside_parts: dict[str, float] = {}
    for risk in state.live_risks():
        if risk.spec.loss_to_others is not None:
            # An intangible risk belongs wholly to its scope; a priced one may be shared.
            part_of = (
                float(risk.scope_id in inside)
                if risk.spec.harm_class is not None
                else sum(s for target, s in risk.apportionment.items() if target in inside)
            )
            if part_of > 0:
                theirs = part_of * simulation.simulate_others(
                    risk.id, trials.risk(risk.id).events, others_belief(state, risk), settings
                )
                outside += theirs
                outside_parts[risk.id] = float(theirs.mean())
        if risk.spec.harm_class is not None:
            if risk.scope_id in inside:
                happened = trials.risk(risk.id).events > 0
                any_event[risk.spec.harm_class] |= happened
                by_class[risk.spec.harm_class][risk.id] = float(happened.mean())
            continue
        share = sum(s for target, s in risk.apportionment.items() if target in inside)
        if share <= 0:
            continue
        part = trials.risk(risk.id).loss * share
        parts[risk.id] = part
        total += part

    worst = simulation.worst_trials(total, settings)
    # The allowance for what the register does not contain is added to the
    # scope's measures and to no risk: the contributions below are what is
    # modelled, and fall short of the whole by exactly the allowance.
    more = 1 + state.allowance(scope_id)
    return Exposure(
        scope_id=scope_id,
        loss=total * more,
        eal=simulation.expected_loss(total) * more,
        tail=float(total[worst].mean()) * more,
        contributions={
            rid: (float(part.mean()), float(part[worst].mean())) for rid, part in parts.items()
        },
        intangible={c: min(1.0, float(v.mean()) * more) for c, v in any_event.items()},
        intangible_risks=by_class,
        unmodelled=more - 1,
        others=(
            (
                simulation.expected_loss(outside) * more,
                simulation.tail_loss(outside, settings) * more,
            )
            if outside_parts
            else None
        ),
        others_by_risk=outside_parts,
    )


HORIZONS = (1, 5, 10)


@dataclass
class Horizon:
    """What today's position adds up to over 1, 5 and 10 years, if today's
    estimates and defences held throughout."""

    years: tuple[int, ...]
    # harm class -> years -> probability of at least one event by then
    intangible: dict[str, dict[int, float]]
    # intangible risk id -> years -> probability of at least one event by then
    risks: dict[str, dict[int, float]]
    # driver id -> years -> probability it is present in that year
    drivers: dict[str, dict[int, float]]
    # harm class -> years -> probability that something which cannot be undone
    # has happened by then
    irreversible: dict[str, dict[int, float]] = field(default_factory=dict)
    # years -> (expected loss, tail loss) in that year alone
    in_year: dict[int, tuple[float, float]] = field(default_factory=dict)
    # years -> (expected loss, tail loss) summed over all the years to then
    cumulative: dict[int, tuple[float, float]] = field(default_factory=dict)
    # priced risk id -> years -> (chance of a loss by then, expected loss in that year)
    priced: dict[str, dict[int, tuple[float, float]]] = field(default_factory=dict)
    # Loss to people outside the company: years -> (expected, tail) in that
    # year alone, and summed over the years to then.
    others_in_year: dict[int, tuple[float, float]] = field(default_factory=dict)
    others_cumulative: dict[int, tuple[float, float]] = field(default_factory=dict)


def first_full_year(when: datetime, now: datetime) -> int | None:
    """The first horizon year that begins on or after a date: year 1 begins
    now, year 2 in twelve months. None for a date already past."""
    if when <= now:
        return None
    return math.ceil((when - now) / YEAR) + 1


def steps(control) -> list[tuple[datetime, float]]:
    """A plan's steps in order: each date and the share to be done by then,
    ending with its due date and all of it."""
    return [(m.on, m.share) for m in control.milestones] + [(control.planned_for, 1.0)]


def late_step(control, now: datetime | None) -> tuple[datetime, float] | None:
    """The first step of a plan whose date has passed with less done than it
    promised, if there is one."""
    if control.planned_for is None or now is None:
        return None
    for on, share in steps(control):
        if on <= now and control.progress < share:
            return on, share
    return None


def counted_share(control, year: int, now: datetime | None) -> float:
    """The share of a plan the horizon counts in a year: what is done, and
    each step from the first full year after its date; but nothing from the
    first late step on, so a plan that has slipped does not flatter."""
    share = control.progress
    if now is None:
        return share
    for on, step in steps(control):
        from_year = first_full_year(on, now)
        if from_year is None:
            if control.progress < step:
                break  # late: neither this step nor any after it counts
            continue
        if from_year > year:
            break
        share = max(share, step)
    return share


def year_containing(when: datetime, now: datetime) -> int:
    """The horizon year a date falls in. Never the first: the first year is
    the 12-month view, which a risk joins only once it has started."""
    return max(2, math.floor((when - now) / YEAR) + 1)


def scope_horizon(
    state: RegisterState,
    scope_id: str,
    years: tuple[int, ...] = HORIZONS,
    cache=None,
    now: datetime | None = None,
    money: bool = True,
) -> Horizon:
    """Carry the simulation forward a year at a time. What is believed about
    each rate and each probability is drawn once per trial and holds for all
    its years; what happens in each year is drawn afresh; a persistent driver,
    once present, stays; and a driver's yearly chance follows its `later`
    table. The first year is the 12-month simulation, so the two views agree
    where they overlap.

    Dated changes are placed so as not to flatter: a risk with a start date
    counts from the year its date falls in, and a planned control from the
    first full year after its date. A plan whose date has passed without the
    control being recorded as in place is not counted."""
    settings = state.settings
    inside = state.subtree(scope_id)
    more = 1 + state.allowance(scope_id)  # for what the register does not contain
    harms, priced = [], []
    for r in state.active_risks():
        if r.spec.harm_class is not None:
            if r.scope_id in inside:
                harms.append(r)
        elif money:
            share = sum(s for target, s in r.apportionment.items() if target in inside)
            if share > 0:
                priced.append((r, share))
    needed: list[str] = []

    def need(driver_id: str) -> None:
        if driver_id not in needed:
            for influence in state.drivers[driver_id].influenced_by:
                need(influence.driver_id)
            needed.append(driver_id)  # after whatever influences it

    in_scope = harms + [r for r, _ in priced]
    for r in in_scope:
        for link in r.spec.drivers:
            need(link.driver_id)
    shown = list(needed)  # the drivers these risks depend on, to report
    for c in state.conditions.values():
        for follow in c.follows:
            if follow.driver_id in state.drivers:
                need(follow.driver_id)
    # These risks and, from anywhere, the risks that raise them when they
    # happen, each after the risks that raise it.
    by_target = raisers(state)
    everything = raise_order(state, in_scope)
    for r in everything:
        for link in r.spec.drivers:
            need(link.driver_id)
    shares = {r.id: share for r, share in priced}
    beliefs = {r.id: inference.current_beliefs(r) for r in everything}
    # The year each risk can first happen in, and each plan first counts in.
    starts = {
        r.id: 1 if r.live else (year_containing(r.spec.starts_on, now) if now else 2)
        for r in everything
    }
    plans = {r.id: state.controls_on(r.id, planned=True) for r in state.active_risks()}
    today = now

    def controls(risk_id: str, year: int) -> tuple:
        risk = state.risks[risk_id]
        # Coverage is taken at the start of each year, the least it is in it.
        at = state.as_of + (year - 1) * YEAR if state.as_of else None
        found = [covered(c, risk, at) for c in state.controls_on(risk_id)]
        for c in plans[risk_id]:
            found.append(covered(c, risk, at, counted_share(c, year, today)))
        return tuple(sorted((c for c in found if c.covers > 0), key=lambda c: c.id))

    happened = {r.id: np.zeros(settings.trials, dtype=bool) for r in harms}
    lost = {r.id: np.zeros(settings.trials, dtype=bool) for r, _ in priced}
    running = np.zeros(settings.trials)
    present: dict[str, np.ndarray] = {}
    out = Horizon(
        years=years,
        intangible={c: {} for c in state.harm_class_ids()},
        risks={r.id: {} for r in harms},
        drivers={d: {} for d in shown},
        priced={r.id: {} for r, _ in priced},
    )

    theirs = {r.id: others_belief(state, r) for r in in_scope if r.spec.loss_to_others is not None}
    others_running = np.zeros(settings.trials)
    # The band each condition inside the company is in, in each trial, this year.
    bands: dict[str, np.ndarray] = {}
    world: World | None = None

    # Whether each risk has happened in an earlier year, the year it last
    # did, its events this year, and its cache key in each year.
    occurred = {r.id: np.zeros(settings.trials, dtype=bool) for r in everything}
    last = {r.id: np.zeros(settings.trials, dtype=np.int32) for r in everything}
    events_now: dict[str, np.ndarray] = {}
    keys: dict[tuple[str, int], str] = {}

    def raised(risk, year: int) -> tuple[np.ndarray | None, list]:
        """What the risks that raise this one multiply its frequency by this
        year, in each trial, and what that adds to its cache key."""
        factor, key = None, []
        for source, link in by_target.get(risk.id, []):
            events = events_now.get(source.id)
            if events is None:
                continue
            carried = None
            if link.years:
                carried = (last[source.id] > 0) & (year - last[source.id] <= link.years)
            by = simulation.raise_factor(
                source.id, events, link.frequency_multiplier, settings, year, carried
            )
            factor = by if factor is None else factor * by
            key.append(
                [
                    "raised_by",
                    [keys[source.id, y] for y in range(1, year + 1) if (source.id, y) in keys],
                    link.frequency_multiplier,
                    link.years,
                ]
            )
        return factor, key

    def simulate(risk, year: int, with_loss: bool):
        """One risk's trials for one year. The losses of a priced risk are
        cached by everything that determines them."""
        links, in_place = risk.spec.drivers, controls(risk.id, year)
        pushed = spillover(state, risk.id, lambda rid: controls(rid, year))
        once = risk.spec.irreversible
        factor, raised_key = raised(risk, year)
        key = simulation.cache_key(
            risk.id,
            beliefs[risk.id],
            links,
            state.drivers,
            settings,
            in_place,
            pushed,
            once,
            condition_key(state, risk, year)
            + controls_condition_key(state, in_place, year)
            + reach(state, risk, in_place, lambda rid: controls(rid, year), year)
            + raised_key,
        )
        if year > 1:
            later = [simulation.horizon_signature(state.drivers, x.driver_id) for x in links]
            # A driver that stays carries what moved it in the years before.
            earlier = [
                reach(state, risk, controls(risk.id, y), lambda rid, y=y: controls(rid, y), y)
                for y in range(1, year)
            ]
            if any(earlier):
                later.append(earlier)
            key = hashlib.sha256(f"{key}:{year}:{json.dumps(later)}".encode()).hexdigest()
        keys[risk.id, year] = key
        args = (
            risk.id,
            beliefs[risk.id],
            links,
            {link.driver_id: present[link.driver_id] for link in links},
            settings,
            in_place,
            year,
            pushed,
            once,
            condition_factor(state, risk, lambda cid: bands[cid]),
            control_odds(state, in_place, lambda cid: bands[cid]),
            factor,
        )
        if not with_loss:
            events, _ = simulation.simulate_events(*args)
            return RiskTrials(events=events, loss=None)
        trials = cache.get_trials(key) if cache else None
        if trials is None:
            trials = simulation.simulate_risk(
                *args, durations=simulation.durations(state.drivers, links)
            )
            if cache:
                cache.put_trials(key, trials)
        return trials

    for year in range(1, max(years) + 1):
        world = World(state, year, world, lambda rid, year=year: controls(rid, year))
        world.settle(needed)
        present, bands = world.drivers, world.bands
        # Every risk's year, each after the risks that raise it.
        events_now, results = {}, {}
        for r in everything:
            if year < starts[r.id]:
                events_now[r.id] = np.zeros(settings.trials, dtype=np.int32)
                continue
            results[r.id] = simulate(r, year, r.id in shares)
            events = results[r.id].events
            if r.spec.irreversible:
                # Once it has happened in a trial it does not happen again.
                events = np.where(occurred[r.id], 0, events)
            events_now[r.id] = events
        outside = np.zeros(settings.trials)
        for r in harms:
            if year < starts[r.id]:
                continue
            events = events_now[r.id]
            if r.id in theirs:
                outside += simulation.simulate_others(r.id, events, theirs[r.id], settings, year)
            happened[r.id] |= events > 0
        total = np.zeros(settings.trials)
        this_year: dict[str, float] = {}
        for r, share in priced:
            if year < starts[r.id]:
                this_year[r.id] = 0.0
                continue
            loss, events = results[r.id].loss * share, events_now[r.id]
            if r.spec.irreversible:
                loss = np.where(lost[r.id], 0.0, loss)
            if r.id in theirs:
                outside += share * simulation.simulate_others(
                    r.id, events, theirs[r.id], settings, year
                )
            lost[r.id] |= loss > 0
            this_year[r.id] = float(loss.mean())
            total += loss
        for r in everything:
            occurred[r.id] |= events_now[r.id] > 0
            last[r.id] = np.where(events_now[r.id] > 0, year, last[r.id])
        running += total
        others_running += outside
        if year in years:
            if theirs:
                out.others_in_year[year] = (
                    simulation.expected_loss(outside) * more,
                    simulation.tail_loss(outside, settings) * more,
                )
                out.others_cumulative[year] = (
                    simulation.expected_loss(others_running) * more,
                    simulation.tail_loss(others_running, settings) * more,
                )
            for harm_class in out.intangible:
                any_event = np.zeros(settings.trials, dtype=bool)
                for r in harms:
                    if r.spec.harm_class == harm_class:
                        any_event |= happened[r.id]
                out.intangible[harm_class][year] = min(1.0, float(any_event.mean()) * more)
                final = [
                    happened[r.id]
                    for r in harms
                    if r.spec.harm_class == harm_class and r.spec.irreversible
                ]
                if final:
                    out.irreversible.setdefault(harm_class, {})[year] = min(
                        1.0, float(np.logical_or.reduce(final).mean()) * more
                    )
            for r in harms:
                out.risks[r.id][year] = float(happened[r.id].mean())
            for driver_id in shown:
                out.drivers[driver_id][year] = float(present[driver_id].mean())
            if priced:
                out.in_year[year] = (
                    simulation.expected_loss(total) * more,
                    simulation.tail_loss(total, settings) * more,
                )
                out.cumulative[year] = (
                    simulation.expected_loss(running) * more,
                    simulation.tail_loss(running, settings) * more,
                )
                for r, _ in priced:
                    out.priced[r.id][year] = (float(lost[r.id].mean()), this_year[r.id])
    return out


def risk_tail(state: RegisterState, trials: Trials, risk_id: str) -> float:
    """A single risk's own tail loss, for the single-risk limit."""
    loss = trials.risk(risk_id).loss
    return 0.0 if loss is None else simulation.tail_loss(loss, state.settings)


IRREVERSIBLE_YEARS = 10


def irreversible_measures(state: RegisterState, scope_id: str) -> dict[str, float]:
    """For each harm class a scope's budget limits it on: the chance, over ten
    years, that something which cannot be undone happens. Dates are taken
    from the moment the register describes, so a replay gives the same answer."""
    budget = state.budgets.get(scope_id)
    if budget is None or not budget.limits.irreversible:
        return {}
    h = scope_horizon(state, scope_id, (IRREVERSIBLE_YEARS,), now=state.as_of, money=False)
    return {
        harm_class: h.irreversible.get(harm_class, {}).get(IRREVERSIBLE_YEARS, 0.0)
        for harm_class in budget.limits.irreversible
    }


# --- budget states -----------------------------------------------------------


def limit_state(measure: float, limit: float, settings: Settings) -> str:
    if exceeds(measure, limit):
        return "breached"
    if limit > 0 and measure >= settings.warning_level * limit:
        return "warning"
    return "within"


_ORDER = {"within": 0, "warning": 1, "breached": 2}


def budget_status(state: RegisterState, exposure: Exposure) -> dict:
    """The scope's state against each of its limits, and the worst of them."""
    budget = state.budgets.get(exposure.scope_id)
    if budget is None:
        return {"state": "unbudgeted", "limits": {}}
    s = state.settings
    limits: dict[str, dict] = {}

    def add(name: str, measure: float, limit: float) -> None:
        limits[name] = {
            "measure": measure,
            "limit": limit,
            "used": (measure / limit) if limit > 0 else (math.inf if measure > _EPS else 0.0),
            "state": limit_state(measure, limit, s),
        }

    add("eal", exposure.eal, budget.limits.eal)
    add("tail", exposure.tail, budget.limits.tail)
    for harm_class in sorted(set(exposure.intangible) | set(budget.limits.intangible)):
        probability = exposure.intangible.get(harm_class, 0.0)
        limit = budget.limits.intangible_limit(harm_class)
        if probability > 0 or limit > 0:
            add(f"intangible:{harm_class}", probability, limit)
    for harm_class, chance in irreversible_measures(state, exposure.scope_id).items():
        add(f"irreversible:{harm_class}", chance, budget.limits.irreversible[harm_class])
    worst = max((lim["state"] for lim in limits.values()), key=_ORDER.__getitem__)
    return {"state": worst, "limits": limits}


# --- allocation invariant ----------------------------------------------------


def _components(limits: Limits, classes) -> dict[str, float]:
    out = {"eal": limits.eal, "tail": limits.tail}
    for harm_class in classes:
        out[f"intangible:{harm_class}"] = limits.intangible_limit(harm_class)
    return out


def diversification(state: RegisterState, trials: Trials, scope_id: str) -> dict | None:
    """What a scope's children save by not all having their worst years at
    once, measured on the shared trials (DESIGN 6.2), and how much of it the
    scope may allocate on.

    The benefit is one minus the tail of the children's combined exposure over
    the sum of their tails. Dependence between children comes only from shared
    drivers, so risks with no driver are treated as independent: an assumption,
    not a measurement. `linked` is the share of the children's summed tail from
    risks that have a driver, for whoever sets how much of the benefit counts.
    None for a scope with fewer than two budgeted children."""
    children = [c.id for c in state.children(scope_id) if c.id in state.budgets]
    if len(children) < 2:
        return None
    exposures = [scope_exposure(state, trials, c) for c in children]
    separate = sum(e.tail for e in exposures)
    combined = simulation.tail_loss(sum(e.loss for e in exposures), state.settings)
    benefit = max(0.0, 1 - combined / separate) if separate > _EPS else 0.0
    with_driver = sum(
        tail
        for e in exposures
        for rid, (_, tail) in e.contributions.items()
        if state.risks[rid].spec.drivers
    )
    modelled = sum(tail for e in exposures for _, tail in e.contributions.values())
    share = state.diversification_share(scope_id)
    return {
        "children": children,
        "children_tail_separately": separate,
        "children_tail_together": combined,
        "benefit": benefit,
        "linked": with_driver / modelled if modelled > _EPS else 0.0,
        "share": share,
        "credit": share * benefit,
    }


def credit_in_use(parent: Budget, children: list[Budget]) -> float:
    """The share of the children's summed tail limits that the parent's tail
    limit, less its reserve, does not cover."""
    allocated = sum(c.limits.tail for c in children)
    if allocated <= _EPS:
        return 0.0
    return max(0.0, 1 - (parent.limits.tail - parent.reserve.tail) / allocated)


def allocation_violations(
    parent: Budget,
    children: list[Budget],
    names: dict[str, str] | None = None,
    credit: float = 0.0,
) -> list[str]:
    """Where `sum(child budgets) + reserve <= parent budget` fails (DESIGN 6.2).
    `credit` is the diversification credit the parent may take on its tail
    limit: its children's tail limits count at (1 - credit) of their sum."""
    out = []
    classes = sorted(
        {
            c
            for b in (parent.limits, parent.reserve, *(k.limits for k in children))
            for c in b.intangible
        }
    )
    held = _components(parent.limits, classes)
    reserve = _components(parent.reserve, classes)
    for name, limit in held.items():
        children_total = sum(_components(c.limits, classes)[name] for c in children)
        counted = children_total * (1 - credit) if name == "tail" else children_total
        allocated = counted + reserve[name]
        if exceeds(allocated, limit):
            show = (
                (lambda x: f"{x:g}") if name.startswith("intangible") else (lambda x: f"{x:,.0f}")
            )
            credited = (
                f" after a diversification credit of {credit:.0%}"
                if name == "tail" and credit > 0
                else ""
            )
            out.append(
                f"{name}: children and reserve total {show(allocated)}{credited}, "
                f"which exceeds the {show(limit)} held by "
                f"{(names or {}).get(parent.scope_id, parent.scope_id)}"
            )
    return out


def check_allocations(state: RegisterState, scope_ids: set[str], cache=None) -> list[str]:
    """Check the invariant at each of the given scopes that has a budget,
    with the diversification credit each may take as the register stands."""
    names = {s.id: s.name for s in state.scopes.values()}
    out: list[str] = []
    trials: Trials | None = None
    for scope_id in sorted(scope_ids):
        parent = state.budgets.get(scope_id)
        if parent is None:
            continue
        children = [state.budgets[c.id] for c in state.children(scope_id) if c.id in state.budgets]
        credit = 0.0
        if state.diversification_share(scope_id) > 0 and len(children) > 1:
            trials = trials or Trials(state, cache)
            measured = diversification(state, trials, scope_id)
            credit = measured["credit"] if measured else 0.0
        out.extend(allocation_violations(parent, children, names, credit))
    return out
