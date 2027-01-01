"""The `risk` feed Aletheia publishes (DESIGN 10.8).

Two kinds of record, in the family's line (FEED-CONVENTION v0.3):

- per Nomos system (key `{system_id}`): how many active risks name it, the
  scopes they belong to, its 12-month exposure as a band, and whether a
  breach is open on those scopes;
- per obligation (key `{system_id, sub_control}`): whether any control in
  place meets it, and the band the system's exposure would be in if the
  controls meeting it failed, worked out as a what-if against the register.

A band is the system's expected loss as a share of the expected-loss
budgets of the scopes whose risks name it: low under a tenth, medium under
a half, high under the whole, severe beyond; none where no such scope has a
budget. Money figures go in `figures`, which a reader sees only with the
`risk-figures` grant as well as `risk`: they are the company's view of its
own losses.
"""

from __future__ import annotations

import math

import numpy as np

from . import exposure as exp
from . import obligations, simulation, thirdparties, tiercheck

FEED = "risk"
FIGURES = "risk-figures"
# What a reader may be granted.
GRANTS = (FEED, FIGURES)
BANDS = ((0.1, "low"), (0.5, "medium"), (1.0, "high"))


def band(loss: float, budget: float | None) -> str | None:
    """The band a loss is in, as a share of a budget."""
    if budget is None:
        return None
    if budget <= 0:
        return "severe" if loss > 0 else "low"
    share = loss / budget
    return next((name for limit, name in BANDS if share < limit), "severe")


def _round(value: float) -> float:
    """Three significant figures: enough to act on, and steady from one
    simulation of the same register to the next."""
    if not value:
        return 0.0
    digits = 2 - int(math.floor(math.log10(abs(value))))
    return float(round(value, digits))


def _system_loss(state, trials, system_id: str) -> np.ndarray | None:
    """The company's yearly loss, trial by trial, from the live priced risks
    that name the system; None where none does."""
    total = None
    for risk in state.live_risks():
        if system_id not in risk.spec.systems or risk.spec.harm_class is not None:
            continue
        loss = trials.risk(risk.id).loss
        if loss is None:
            continue
        total = loss.copy() if total is None else total + loss
    return total


def _budget(state, scopes: list[str]) -> float | None:
    held = [state.budgets[s].limits.eal for s in scopes if s in state.budgets]
    return sum(held) if held else None


def records(state, cache=None) -> dict[str, tuple[dict, dict]]:
    """Every record the feed holds now, by its key as text: (key, record)."""
    from .store import _key_text

    trials = exp.Trials(state, cache)
    settings = state.settings
    out: dict[str, tuple[dict, dict]] = {}
    open_breaches = {
        b.scope_id
        for b in state.breaches.values()
        if b.status in ("open", "remediating", "requested")
    }
    systems: dict[str, dict] = {}
    for system in sorted(state.systems.values(), key=lambda s: s.id):
        if system.status != "active":
            continue
        naming = [r for r in state.active_risks() if system.id in r.spec.systems]
        scopes = sorted({r.scope_id for r in naming})
        loss = _system_loss(state, trials, system.id)
        expected = simulation.expected_loss(loss) if loss is not None else 0.0
        budget = _budget(state, scopes)
        systems[system.id] = {"scopes": scopes, "expected": expected, "budget": budget}
        key = {"system_id": system.id}
        out[_key_text(key)] = (
            key,
            {
                "kind": "system",
                "name": system.name,
                "active_risks": len(naming),
                "scopes": scopes,
                "band": band(expected, budget) if naming else None,
                "breach_open": any(s in open_breaches for s in scopes),
                # Where its confirmed outages point to another tier than the
                # one its owner asserts (DESIGN 10.10). No money, so no grant.
                "tier_evidence": tiercheck.published(tiercheck.evidence(state, system)),
                "figures": {
                    "currency": settings.currency,
                    "expected_loss": _round(expected),
                    "expected_shortfall_95": _round(
                        simulation.tail_loss(loss, settings) if loss is not None else 0.0
                    ),
                },
            },
        )
    for k in sorted(state.obligations):
        ob = state.obligations[k]
        if ob.status != "active" or ob.system not in systems:
            continue
        meeting = obligations.meeting(state, ob)
        here = systems[ob.system]
        failed = here["expected"]
        if meeting:
            after = state.model_copy(deep=True)
            for c in meeting:
                after.controls[c.id].status = "removed"
            loss = _system_loss(after, exp.Trials(after, cache), ob.system)
            failed = simulation.expected_loss(loss) if loss is not None else 0.0
        key = {"system_id": ob.system, "sub_control": ob.sub_control}
        out[_key_text(key)] = (
            key,
            {
                "kind": "obligation",
                "met": bool(meeting),
                "controls": len(meeting),
                "band_if_failed": band(failed, here["budget"]) if here["scopes"] else None,
                "figures": {
                    "currency": settings.currency,
                    "expected_loss_if_failed": _round(failed),
                    "change_if_failed": _round(failed - here["expected"]),
                },
            },
        )
    for party in sorted(state.third_parties.values(), key=lambda p: p.id):
        if party.ended:
            continue
        # What is at stake at a third party (DESIGN 10.11): the risks that
        # name it, those on systems that depend on it, and those that reach
        # a third party belonging to it, each counted once.
        reaching = thirdparties.reaching(state, party)
        ways = [way for _, way, _ in reaching]
        scopes = sorted({r.scope_id for r, _, _ in reaching})
        total = None
        for risk, _, _ in reaching:
            if not risk.live or risk.spec.harm_class is not None:
                continue
            loss = trials.risk(risk.id).loss
            if loss is not None:
                total = loss.copy() if total is None else total + loss
        expected = simulation.expected_loss(total) if total is not None else 0.0
        key = {"third_party": party.id}
        out[_key_text(key)] = (
            key,
            {
                "kind": "third_party",
                "name": party.name,
                "active_risks": len(reaching),
                "named": ways.count("named"),
                "through_systems": ways.count("system"),
                "through_subsidiaries": ways.count("subsidiary"),
                "subsidiaries": [p.id for p in thirdparties.subsidiaries(state, party)],
                "scopes": scopes,
                "band": band(expected, _budget(state, scopes)) if reaching else None,
                "breach_open": any(s in open_breaches for s in scopes),
                "figures": {
                    "currency": settings.currency,
                    "expected_loss": _round(expected),
                    "expected_shortfall_95": _round(
                        simulation.tail_loss(total, settings) if total is not None else 0.0
                    ),
                },
            },
        )
    return out


def for_reader(line: dict, grants: list[str]) -> dict:
    """A line as a reader may see it: without money figures unless granted
    them."""
    if FIGURES in grants or not isinstance(line.get("record"), dict):
        return line
    return line | {"record": {k: v for k, v in line["record"].items() if k != "figures"}}
