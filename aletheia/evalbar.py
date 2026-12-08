"""Auto-apply earned by evaluations (STACK 8; as Pallas STACK 25).

Judged evidence that an agent submits, below the materiality threshold and
moving no budget state, applies at once (DESIGN 8.3). It does so only while
the agent's role's evaluation, on the model the agents now run, meets the
bar; below it, the same evidence is a proposal to the owner. Observed
evidence is not gated: it is not a judgement. A person's own submissions
are never gated.

The bar is set by whoever runs Aletheia, in `ALETHEIA_EVAL_BAR` (the share
of evaluation runs that pass, 0 to 1). Unset, there is no bar. A result
counts for `ALETHEIA_EVAL_MAX_AGE_DAYS` (90) and only for the model it was
run on (`ALETHEIA_AGENT_MODEL`, else the runner's default). A result is
recorded by a person in the risk function (`aletheia eval --record --as`),
never by an agent."""

from __future__ import annotations

import os
from datetime import datetime, timedelta

DEFAULT_MAX_AGE_DAYS = 90

# What a person's own agent (one with no job) is held to, by what it does.
ROLE_OF = {"submit_evidence": "update", "submit_driver_evidence": "update"}


def current_model() -> str:
    from .agents.runners import DEFAULT_MODEL

    return os.environ.get("ALETHEIA_AGENT_MODEL") or DEFAULT_MODEL


def bar() -> float | None:
    raw = os.environ.get("ALETHEIA_EVAL_BAR", "").strip()
    if not raw:
        return None
    value = float(raw)
    if not 0 <= value <= 1:
        raise ValueError("ALETHEIA_EVAL_BAR is a share, 0 to 1")
    return value


def max_age() -> timedelta:
    raw = os.environ.get("ALETHEIA_EVAL_MAX_AGE_DAYS", "").strip()
    return timedelta(days=int(raw) if raw.isdigit() else DEFAULT_MAX_AGE_DAYS)


def by_role(results: list[dict]) -> dict[str, dict]:
    """An evaluation's runs, summed for each role."""
    out: dict[str, dict] = {}
    for r in results:
        role = out.setdefault(r["role"], {"runs": 0, "passed": 0, "by_scenario": {}})
        role["runs"] += 1
        role["passed"] += bool(r["passed"])
        n = role["by_scenario"].setdefault(r["scenario"], [0, 0])
        n[0] += bool(r["passed"])
        n[1] += 1
    for role in out.values():
        role["by_scenario"] = {k: f"{p}/{n}" for k, (p, n) in role["by_scenario"].items()}
    return out


def standing(latest: dict | None, now: datetime) -> dict:
    """Whether a role's agents may apply judged evidence at once, and why."""
    needed, model = bar(), current_model()
    out = {"bar": needed, "model": model, "latest": latest}
    if needed is None:
        return out | {"earned": True, "why": "No bar is set, so agents apply as before."}
    if latest is None:
        return out | {"earned": False, "why": "Never evaluated."}
    if latest["model"] != model:
        return out | {
            "earned": False,
            "why": f"Evaluated on {latest['model']}, and the agents now run {model}.",
        }
    age = now - datetime.fromisoformat(latest["at"])
    if age > max_age():
        return out | {"earned": False, "why": f"Last evaluated {age.days} days ago."}
    share = latest["passed"] / latest["runs"]
    if share < needed:
        return out | {"earned": False, "why": f"Passed {share:.0%}, below the bar of {needed:.0%}."}
    return out | {"earned": True, "why": f"Passed {share:.0%} on {model}."}
