"""The dependence bracket: how much of a scope's tail rests on what the
driver network says moves together, and on which shared causes (DESIGN
10.12). Nothing here changes a measure a budget is held against; it is the
same register, simulated again with its dependence changed."""

from __future__ import annotations

from itertools import combinations

import numpy as np

from . import exposure as exp
from . import simulation
from .model import Settings
from .state import RegisterState

# The further tail shown beside the scope's own: shared causes too rare to
# reach the first show here.
FURTHER_LEVEL = 0.99
# How many shared causes are ranked, and how many risks are paired.
MAX_CAUSES = 25
PAIRED_RISKS = 8
MAX_PAIRS = 10


def _parts(state: RegisterState, trials: exp.Trials, scope_id: str) -> dict[str, np.ndarray]:
    """Each priced risk's loss in a scope and its descendants, in each trial."""
    inside = state.subtree(scope_id)
    out = {}
    for risk in state.live_risks():
        if risk.spec.harm_class is not None:
            continue
        share = sum(s for target, s in risk.apportionment.items() if target in inside)
        loss = trials.risk(risk.id).loss
        if share > 0 and loss is not None:
            out[risk.id] = loss * share
    return out


def _tails(loss: np.ndarray, settings: Settings) -> tuple[float, float]:
    further = settings.model_copy(update={"tail_level": max(FURTHER_LEVEL, settings.tail_level)})
    return simulation.tail_loss(loss, settings), simulation.tail_loss(loss, further)


def _total(parts: dict[str, np.ndarray], settings: Settings) -> np.ndarray:
    total = np.zeros(settings.trials)
    for part in parts.values():
        total = total + part
    return total


def shared_causes(state: RegisterState, risk_ids) -> list[tuple[str, str, list[str]]]:
    """The drivers and conditions that two or more of these risks are linked
    to directly, as (kind, id, risk ids). A condition also counts for a risk
    when it weakens one of the risk's working controls."""
    linked: dict[tuple[str, str], list[str]] = {}
    for rid in sorted(risk_ids):
        risk = state.risks[rid]
        causes = {("driver", link.driver_id) for link in risk.spec.drivers}
        causes |= {("condition", c.id) for _, c in exp.condition_links(state, risk)}
        for control in exp.working_controls(state, risk):
            causes |= {("condition", c.id) for _, c in exp.control_condition_links(state, control)}
        for cause in causes:
            if cause[1] in (state.drivers if cause[0] == "driver" else state.conditions):
                linked.setdefault(cause, []).append(rid)
    return [(kind, cid, rids) for (kind, cid), rids in sorted(linked.items()) if len(rids) > 1]


def bracket(
    state: RegisterState,
    scope_id: str,
    cache=None,
    unnamed: tuple[float, float] | None = None,
) -> dict:
    """A scope's tail under four views of what moves together, and what each
    shared cause adds to it. Figures are of what is modelled: the allowance
    for what the register does not contain is left out of all of them."""
    settings = state.settings
    unnamed = unnamed or (settings.unnamed_cause_probability, settings.unnamed_cause_multiplier)
    parts = _parts(state, exp.Trials(state, cache), scope_id)
    total = _total(parts, settings)
    tail, further = _tails(total, settings)

    # Every risk keeps its own distribution and shares nothing: each risk's
    # trials are put in an order of their own.
    apart = np.zeros(settings.trials)
    for rid, part in parts.items():
        apart = apart + part[simulation.shuffle(settings, "every", rid)]
    # Every risk has its worst years in the same years.
    together = np.zeros(settings.trials)
    for part in parts.values():
        together = together + np.sort(part)
    with_unnamed = _total(
        _parts(state, exp.Trials(state, cache, exp.Variant(unnamed=unnamed)), scope_id), settings
    )

    def view(loss: np.ndarray) -> dict:
        at, beyond = _tails(loss, settings)
        return {"expected_loss": float(loss.mean()), "tail": at, "tail_further": beyond}

    causes: list[dict] = []
    added: dict[str, float] = {}
    ranked = sorted(
        shared_causes(state, parts),
        key=lambda c: -sum(float(parts[rid].mean()) for rid in c[2]),
    )
    for kind, cid, rids in ranked[:MAX_CAUSES]:
        variant = exp.Variant(decouple=(kind, cid))
        without = _total(_parts(state, exp.Trials(state, cache, variant), scope_id), settings)
        at, beyond = _tails(without, settings)
        added[cid] = tail - at
        causes.append(
            {
                "kind": kind,
                "id": cid,
                "risks": rids,
                "tail_without": at,
                "adds": tail - at,
                "adds_further": further - beyond,
            }
        )
    causes.sort(key=lambda c: (-added[c["id"]], c["id"]))

    # The risks that weigh most in the tail, and how often two of them have
    # a loss in the same year beside how often they would by chance.
    worst = simulation.worst_trials(total, settings)
    heavy = sorted(parts, key=lambda rid: -float(parts[rid][worst].mean()))[:PAIRED_RISKS]
    found: list[tuple[float, str, str, float, float]] = []
    for a, b in combinations(sorted(heavy), 2):
        hit_a, hit_b = parts[a] > 0, parts[b] > 0
        both, chance = float((hit_a & hit_b).mean()), float(hit_a.mean() * hit_b.mean())
        # Only where it is more than the number of trials would give by chance.
        if chance > 0 and both > chance + 2 * (chance * (1 - chance) / settings.trials) ** 0.5:
            found.append((chance - both, a, b, both, chance))
    pairs = [
        {"risks": [a, b], "both": both, "by_chance": chance}
        for _, a, b, both, chance in sorted(found)
    ]

    undriven = [
        rid
        for rid in sorted(parts)
        if not any(rid in rids for _, _, rids in shared_causes(state, parts))
    ]
    return {
        "risks": sorted(parts),
        "as_specified": view(total),
        "nothing_shared": view(apart),
        "with_unnamed_cause": view(with_unnamed),
        "all_together": view(together),
        "unnamed_cause": {"probability": unnamed[0], "multiplier": unnamed[1]},
        "further_level": max(FURTHER_LEVEL, settings.tail_level),
        "further_trials": simulation.tail_count(
            settings.model_copy(update={"tail_level": max(FURTHER_LEVEL, settings.tail_level)})
        ),
        "causes": causes,
        "causes_not_ranked": max(0, len(ranked) - MAX_CAUSES),
        "pairs": pairs[:MAX_PAIRS],
        "sharing_nothing": undriven,
        "sharing_nothing_tail": sum(float(parts[rid][worst].mean()) for rid in undriven),
    }
