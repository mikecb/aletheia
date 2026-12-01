"""Exposure of scopes against their budgets: roll-up, measures, contributions,
budget states, and the allocation invariant (DESIGN 5.4, 5.5, 6)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import inference, simulation
from .model import HARM_CLASSES, Budget, Limits, Settings
from .simulation import RiskTrials
from .state import RegisterState

_EPS = 1e-9


def exceeds(measure: float, limit: float) -> bool:
    """Whether a measure is over a limit, ignoring differences that are only
    floating-point rounding (sums of large amounts differ in the last digits
    depending on the order they are added)."""
    return measure > limit + _EPS + 1e-9 * abs(limit)


class Trials:
    """Trial vectors for every active risk in a register, computed on demand
    and cached by content, so only risks that changed are re-simulated."""

    def __init__(self, state: RegisterState, cache=None):
        self.state = state
        self._cache = cache
        self._drivers: dict[str, np.ndarray] = {}
        self._risks: dict[str, RiskTrials] = {}

    def driver(self, driver_id: str) -> np.ndarray:
        if driver_id not in self._drivers:
            driver = self.state.drivers[driver_id]
            self._drivers[driver_id] = simulation.simulate_driver(
                driver,
                {i.driver_id: self.driver(i.driver_id) for i in driver.influenced_by},
                self.state.settings,
            )
        return self._drivers[driver_id]

    def risk(self, risk_id: str) -> RiskTrials:
        if risk_id in self._risks:
            return self._risks[risk_id]
        risk = self.state.risks[risk_id]
        beliefs = inference.current_beliefs(risk)
        links = risk.spec.drivers
        controls = self.state.controls_on(risk_id)
        key = simulation.cache_key(
            risk_id, beliefs, links, self.state.drivers, self.state.settings, controls
        )
        trials = self._cache.get_trials(key) if self._cache else None
        if trials is None:
            trials = simulation.simulate_risk(
                risk_id,
                beliefs,
                links,
                {link.driver_id: self.driver(link.driver_id) for link in links},
                self.state.settings,
                controls,
            )
            if self._cache:
                self._cache.put_trials(key, trials)
        self._risks[risk_id] = trials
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


def scope_exposure(state: RegisterState, trials: Trials, scope_id: str) -> Exposure:
    """Everything a scope and its descendants are exposed to."""
    settings = state.settings
    inside = state.subtree(scope_id)
    total = np.zeros(settings.trials)
    parts: dict[str, np.ndarray] = {}
    any_event = {c: np.zeros(settings.trials, dtype=bool) for c in HARM_CLASSES}
    by_class: dict[str, dict[str, float]] = {c: {} for c in HARM_CLASSES}

    for risk in state.active_risks():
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
    return Exposure(
        scope_id=scope_id,
        loss=total,
        eal=simulation.expected_loss(total),
        tail=float(total[worst].mean()),
        contributions={
            rid: (float(part.mean()), float(part[worst].mean())) for rid, part in parts.items()
        },
        intangible={c: float(v.mean()) for c, v in any_event.items()},
        intangible_risks=by_class,
    )


HORIZONS = (1, 5, 10)


@dataclass
class Horizon:
    """How likely each intangible harm, and each driver, is within 1, 5 and 10
    years, if today's estimates and defences held throughout."""

    years: tuple[int, ...]
    # harm class -> years -> probability of at least one event by then
    intangible: dict[str, dict[int, float]]
    # risk id -> years -> probability
    risks: dict[str, dict[int, float]]
    # driver id -> years -> probability it has been present in the final year
    drivers: dict[str, dict[int, float]]


def scope_horizon(
    state: RegisterState, scope_id: str, years: tuple[int, ...] = HORIZONS
) -> Horizon:
    """Carry the simulation forward a year at a time. What is believed about
    each rate and each probability is drawn once per trial and holds for all
    its years; what happens in each year is drawn afresh; and a persistent
    driver, once present, stays. The first year is the 12-month simulation,
    so the two views agree where they overlap.

    Only intangible harms are followed. A money limit is a yearly budget; the
    question a horizon answers is whether something that must not happen will."""
    settings = state.settings
    inside = state.subtree(scope_id)
    risks = [
        r for r in state.active_risks() if r.spec.harm_class is not None and r.scope_id in inside
    ]
    needed: list[str] = []

    def need(driver_id: str) -> None:
        if driver_id not in needed:
            for influence in state.drivers[driver_id].influenced_by:
                need(influence.driver_id)
            needed.append(driver_id)  # after whatever influences it

    for r in risks:
        for link in r.spec.drivers:
            need(link.driver_id)

    beliefs = {r.id: inference.current_beliefs(r) for r in risks}
    happened = {r.id: np.zeros(settings.trials, dtype=bool) for r in risks}
    present: dict[str, np.ndarray] = {}
    out = Horizon(
        years=years,
        intangible={c: {} for c in HARM_CLASSES},
        risks={r.id: {} for r in risks},
        drivers={d: {} for d in needed},
    )
    for year in range(1, max(years) + 1):
        now: dict[str, np.ndarray] = {}
        for driver_id in needed:
            driver = state.drivers[driver_id]
            now[driver_id] = simulation.simulate_driver(
                driver,
                {i.driver_id: now[i.driver_id] for i in driver.influenced_by},
                settings,
                year,
                present.get(driver_id),
            )
        present = now
        for r in risks:
            events, _ = simulation.simulate_events(
                r.id,
                beliefs[r.id],
                r.spec.drivers,
                {link.driver_id: present[link.driver_id] for link in r.spec.drivers},
                settings,
                state.controls_on(r.id),
                year,
            )
            happened[r.id] |= events > 0
        if year in years:
            for harm_class in HARM_CLASSES:
                any_event = np.zeros(settings.trials, dtype=bool)
                for r in risks:
                    if r.spec.harm_class == harm_class:
                        any_event |= happened[r.id]
                out.intangible[harm_class][year] = float(any_event.mean())
            for r in risks:
                out.risks[r.id][year] = float(happened[r.id].mean())
            for driver_id in needed:
                out.drivers[driver_id][year] = float(present[driver_id].mean())
    return out


def risk_tail(state: RegisterState, trials: Trials, risk_id: str) -> float:
    """A single risk's own tail loss, for the single-risk limit."""
    loss = trials.risk(risk_id).loss
    return 0.0 if loss is None else simulation.tail_loss(loss, state.settings)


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
    for harm_class in HARM_CLASSES:
        probability = exposure.intangible[harm_class]
        limit = budget.limits.intangible_limit(harm_class)
        if probability > 0 or limit > 0:
            add(f"intangible:{harm_class}", probability, limit)
    worst = max((lim["state"] for lim in limits.values()), key=_ORDER.__getitem__)
    return {"state": worst, "limits": limits}


# --- allocation invariant ----------------------------------------------------


def _components(limits: Limits) -> dict[str, float]:
    out = {"eal": limits.eal, "tail": limits.tail}
    for harm_class in HARM_CLASSES:
        out[f"intangible:{harm_class}"] = limits.intangible_limit(harm_class)
    return out


def allocation_violations(
    parent: Budget, children: list[Budget], names: dict[str, str] | None = None
) -> list[str]:
    """Where `sum(child budgets) + reserve <= parent budget` fails (DESIGN 6.2)."""
    out = []
    held = _components(parent.limits)
    reserve = _components(parent.reserve)
    for name, limit in held.items():
        allocated = sum(_components(c.limits)[name] for c in children) + reserve[name]
        if exceeds(allocated, limit):
            show = (
                (lambda x: f"{x:g}") if name.startswith("intangible") else (lambda x: f"{x:,.0f}")
            )
            out.append(
                f"{name}: children and reserve total {show(allocated)}, "
                f"which exceeds the {show(limit)} held by "
                f"{(names or {}).get(parent.scope_id, parent.scope_id)}"
            )
    return out


def check_allocations(state: RegisterState, scope_ids: set[str]) -> list[str]:
    """Check the invariant at each of the given scopes that has a budget."""
    names = {s.id: s.name for s in state.scopes.values()}
    out: list[str] = []
    for scope_id in sorted(scope_ids):
        parent = state.budgets.get(scope_id)
        if parent is None:
            continue
        children = [state.budgets[c.id] for c in state.children(scope_id) if c.id in state.budgets]
        out.extend(allocation_violations(parent, children, names))
    return out
