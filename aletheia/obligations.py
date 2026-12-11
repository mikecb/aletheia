"""Obligations: Pallas's expected controls as the register sees them
(DESIGN 10.8).

An obligation is a sub-control Pallas expects of a Nomos system. A control
on a risk may say it meets one (`meets`); Nomos's results for the same
system and sub-control are then tests of that control. Nothing here creates
a risk or a control: an obligation nobody meets is shown to the people who
can do something about it, and one that Pallas or Nomos says is missing,
deviating or excepted becomes a signal, once for each state it reaches.
"""

from __future__ import annotations

from datetime import datetime

from .control_results import RETIRED
from .model import Control, Obligation

# What a publisher's current result makes of an obligation, where it is a gap.
GAP_RESULTS = {"deviates": "deviating", "unbound": "missing"}


def current_result(state, system: str, sub_control: str) -> tuple[str, datetime] | None:
    """The latest result any publisher gives for the system and
    sub-control, and since when, or None where none is held."""
    best = None
    for track in state.outside_results.values():
        if track.system != system or track.control != sub_control or not track.changes:
            continue
        last = track.changes[-1]
        if last.result == RETIRED:
            continue
        if best is None or last.at > best[1]:
            best = (last.result, last.at)
    return best


def gaps(state, ob: Obligation) -> list[tuple[str, str]]:
    """The gap states an active obligation is in, each with what marks this
    time it reached it, so that a signal is raised once per time."""
    if ob.status != "active":
        return []
    out = []
    if ob.exception:
        out.append(("excepted", str(ob.exception.get("id") or ob.exception.get("until") or "")))
    result = current_result(state, ob.system, ob.sub_control)
    if result is not None and result[0] in GAP_RESULTS:
        out.append((GAP_RESULTS[result[0]], result[1].isoformat()))
    return out


def meeting(state, ob: Obligation, planned: bool = False) -> list[Control]:
    """The active controls, on active risks, that say they meet it: those in
    place, or with `planned`, those planned as well."""
    out = []
    for c in state.controls.values():
        risk = state.risks.get(c.risk_id)
        if c.status != "active" or risk is None or risk.status != "active":
            continue
        if c.planned_for is not None and not planned:
            continue
        if any(m.system == ob.system and m.sub_control == ob.sub_control for m in c.meets):
            out.append(c)
    return out


def naming_scopes(state, system: str) -> list[str]:
    """The scopes whose active risks name the system, sorted."""
    return sorted({r.scope_id for r in state.active_risks() if system in r.spec.systems})
