"""Third parties as the subjects of risk (DESIGN 10.11).

A risk reaches a third party in two ways: it names the third party, or it
names a system that Pallas's register says depends on it. Both count
towards what is at stake there, and every view says which.
"""

from __future__ import annotations

from .model import Risk, ThirdParty


def served(party: ThirdParty) -> list[str]:
    """The systems the register says depend on a third party."""
    return sorted({link["system_id"] for link in party.systems})


def how(party: ThirdParty, risk: Risk) -> str | None:
    """How a risk reaches a third party: "named", "system" (through a system
    that depends on it), or None."""
    if party.id in risk.spec.third_parties:
        return "named"
    if set(risk.spec.systems) & set(served(party)):
        return "system"
    return None


def reaching(state, party: ThirdParty) -> list[tuple[Risk, str]]:
    """The active risks that reach a third party, and how each does."""
    out = []
    for risk in sorted(state.active_risks(), key=lambda r: r.id):
        way = how(party, risk)
        if way:
            out.append((risk, way))
    return out
