"""Third parties as the subjects of risk (DESIGN 10.11).

A risk reaches a third party in three ways: it names the third party, it
names a system that Pallas's register says depends on it, or it reaches a
third party the register says belongs to it (a subsidiary, at any depth).
All count towards what is at stake there, and every view says which.
"""

from __future__ import annotations

from .model import Risk, ThirdParty


def served(party: ThirdParty) -> list[str]:
    """The systems the register says depend on a third party."""
    return sorted({link["system_id"] for link in party.systems})


def subsidiaries(state, party: ThirdParty) -> list[ThirdParty]:
    """The third parties in use that belong to this one, at any depth, by
    the register's `parent`. A register that makes a party its own ancestor
    is followed once round and no further."""
    out: dict[str, ThirdParty] = {}
    frontier = [party.id]
    while frontier:
        above = frontier.pop()
        for other in sorted(state.third_parties.values(), key=lambda p: p.id):
            if other.parent != above or other.ended:
                continue
            if other.id == party.id or other.id in out:
                continue
            out[other.id] = other
            frontier.append(other.id)
    return [out[k] for k in sorted(out)]


def _direct(party: ThirdParty, risk: Risk) -> str | None:
    if party.id in risk.spec.third_parties:
        return "named"
    if set(risk.spec.systems) & set(served(party)):
        return "system"
    return None


def how(state, party: ThirdParty, risk: Risk) -> tuple[str, str | None] | None:
    """How a risk reaches a third party: ("named", None), ("system", None)
    for one that names a system depending on it, ("subsidiary", its id) for
    one that reaches a third party belonging to it, or None. The nearest
    way is given: naming before a system, and either before a subsidiary."""
    direct = _direct(party, risk)
    if direct:
        return direct, None
    for below in subsidiaries(state, party):
        if _direct(below, risk):
            return "subsidiary", below.id
    return None


def reaching(state, party: ThirdParty) -> list[tuple[Risk, str, str | None]]:
    """The active risks that reach a third party, each once, with how it
    does and, through a subsidiary, which."""
    out = []
    for risk in sorted(state.active_risks(), key=lambda r: r.id):
        way = how(state, party, risk)
        if way:
            out.append((risk, *way))
    return out


def cost(state, party: ThirdParty, visible) -> dict:
    """What a third party has cost (DESIGN 10.11): the confirmed losses and
    near misses that name it or a third party belonging to it, among those
    in scopes `visible` allows. A loss on a system it serves does not
    count unless it names the third party: what was behind a loss is said,
    not inferred."""
    ids = {party.id, *(p.id for p in subsidiaries(state, party))}
    events = [
        e
        for e in state.losses.values()
        if e.status == "confirmed" and e.third_party in ids and visible(e.scope_id)
    ]
    losses = [e for e in events if e.kind == "loss"]
    return {
        "losses": len(losses),
        "near_misses": len(events) - len(losses),
        "cost": sum(e.cost or 0.0 for e in losses),
        "last": max((e.occurred_at for e in events), default=None),
        "through_subsidiaries": sum(e.third_party != party.id for e in events),
    }
