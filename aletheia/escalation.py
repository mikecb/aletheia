"""Breaches and escalation (DESIGN 7).

`evaluate` looks at every budgeted scope and says what should change: a limit
newly seen exceeded, a breach to open, a deadline passed, a breach to close.
It is a pure function of the register and the time, so it can run after every
change and on a timer, and running it twice changes nothing."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from . import exposure as exp
from .model import Breach
from .state import RegisterState

ENGINE = "aletheia:engine"
_EPS = 1e-9
exceeds = exp.exceeds

Change = tuple[str, dict]


def add_business_days(start: datetime, days: int) -> datetime:
    """`days` working days (Monday to Friday) after `start`."""
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days -= 1
    return current


def is_intangible(limit: str) -> bool:
    return limit.startswith(("intangible:", "irreversible:"))


def response_deadline(state: RegisterState, limit: str, now: datetime) -> datetime:
    s = state.settings
    days = s.intangible_response_business_days if is_intangible(limit) else s.response_business_days
    return add_business_days(now, days)


def chain_above(state: RegisterState, scope_id: str) -> list[str]:
    """Owners of the parent, grandparent, ... up to the company."""
    return [state.scopes[a].owner for a in state.ancestors(scope_id)]


def measures(
    state: RegisterState, trials: exp.Trials, scope_id: str
) -> dict[str, tuple[float, float]]:
    """Every limit that applies to a scope: name -> (measure, limit)."""
    budget = state.budgets[scope_id]
    e = exp.scope_exposure(state, trials, scope_id)
    out = {"eal": (e.eal, budget.limits.eal), "tail": (e.tail, budget.limits.tail)}
    for harm_class in sorted(set(e.intangible) | set(budget.limits.intangible)):
        probability = e.intangible.get(harm_class, 0.0)
        limit = budget.limits.intangible_limit(harm_class)
        if probability > 0 or limit > 0:
            out[f"intangible:{harm_class}"] = (probability, limit)
    for harm_class, chance in exp.irreversible_measures(state, scope_id).items():
        out[f"irreversible:{harm_class}"] = (chance, budget.limits.irreversible[harm_class])
    if budget.single_risk_limit is not None:
        for risk in state.live_risks():
            if risk.scope_id == scope_id and risk.spec.harm_class is None:
                out[f"single_risk:{risk.id}"] = (
                    exp.risk_tail(state, trials, risk.id),
                    budget.single_risk_limit,
                )
    return out


def evaluate(state: RegisterState, trials: exp.Trials, now: datetime) -> list[Change]:
    """The ledger entries needed to bring breaches up to date."""
    out: list[Change] = []
    confirmation = timedelta(days=state.settings.confirmation_days)
    active = {f"{b.scope_id}|{b.limit}": b for b in state.active_breaches()}
    seen: set[str] = set()

    for scope_id in sorted(state.budgets):
        if scope_id not in state.scopes:
            continue
        for limit, (measure, value) in measures(state, trials, scope_id).items():
            key = f"{scope_id}|{limit}"
            seen.add(key)
            breach = active.get(key)
            if breach is not None:
                out.extend(_progress(state, breach, measure, value, now))
                continue
            # The owner is told once when a limit passes its warning level,
            # and can be told again only after it has dropped back below.
            warning = value > 0 and measure >= state.settings.warning_level * value
            if warning and key not in state.warned:
                out.append(
                    (
                        "limit_warning",
                        {"scope_id": scope_id, "limit": limit, "measure": measure, "value": value},
                    )
                )
            elif not warning and key in state.warned:
                out.append(("limit_warning_cleared", {"scope_id": scope_id, "limit": limit}))
            since = state.watches.get(key)
            if exceeds(measure, value):
                if is_intangible(limit) or (since is not None and now - since >= confirmation):
                    out.append(_open(state, scope_id, limit, measure, value, now))
                elif since is None:
                    out.append(
                        (
                            "breach_observed",
                            {"scope_id": scope_id, "limit": limit, "since": now.isoformat()},
                        )
                    )
            elif since is not None:
                out.append(("breach_observation_cleared", {"scope_id": scope_id, "limit": limit}))

    # Limits that no longer apply (a retired risk, a removed single-risk limit).
    for key, breach in active.items():
        if key not in seen:
            out.extend(_progress(state, breach, 0.0, breach.limit_value, now, gone=True))
    for key in state.watches:
        if key not in seen:
            scope_id, limit = key.split("|", 1)
            out.append(("breach_observation_cleared", {"scope_id": scope_id, "limit": limit}))
    for key in state.warned:
        if key not in seen:
            scope_id, limit = key.split("|", 1)
            out.append(("limit_warning_cleared", {"scope_id": scope_id, "limit": limit}))
    return out


def _open(
    state: RegisterState, scope_id: str, limit: str, measure: float, value: float, now: datetime
) -> Change:
    owner = state.scopes[scope_id].owner
    above = chain_above(state, scope_id)
    holder, level, informed = owner, 0, []
    events = [{"event": "opened", "measure": measure, "limit": value}]
    if limit.startswith("single_risk:") and above:
        # One risk larger than the owner's authority goes straight up.
        holder, level = above[0], 1
        events.append(
            {
                "event": "escalated",
                "to": holder,
                "reason": "a single risk exceeds the owner's single-risk limit",
            }
        )
    if is_intangible(limit) and above:
        informed = [above[0]]
        events.append({"event": "informed", "who": above[0]})
    breach = Breach(
        id=f"br_{uuid.uuid4().hex[:10]}",
        scope_id=scope_id,
        limit=limit,
        opened_at=now,
        measure_at_open=measure,
        limit_at_open=value,
        limit_value=value,
        holder=holder,
        level=level,
        deadline=response_deadline(state, limit, now),
        informed=informed,
        history=[{"at": now.isoformat(), "by": ENGINE, **e} for e in events],
    )
    return ("breach_opened", {"breach": breach.model_dump(mode="json")})


def _progress(
    state: RegisterState, b: Breach, measure: float, value: float, now: datetime, gone: bool = False
) -> list[Change]:
    patch: dict = {}
    events: list[dict] = []
    owner = state.scopes[b.scope_id].owner if b.scope_id in state.scopes else b.holder
    confirmation = timedelta(days=state.settings.confirmation_days)
    status, acceptance = b.status, b.acceptance

    def reopen(event: str) -> None:
        nonlocal status, acceptance
        status, acceptance = "open", None
        patch.update(
            status="open",
            acceptance=None,
            request=None,
            holder=owner,
            level=0,
            deadline=response_deadline(state, b.limit, now).isoformat(),
        )
        events.append({"event": event, "measure": measure})

    if acceptance is not None and now >= acceptance.expires_at:
        reopen("acceptance_expired")

    if not exceeds(measure, value):
        budget_changed = abs(value - b.limit_value) > _EPS
        settled = b.under_since is not None and now - b.under_since >= confirmation
        if gone or is_intangible(b.limit) or budget_changed or settled:
            patch.update(
                status="closed", closed_at=now.isoformat(), deadline=None, under_since=None
            )
            events.append(
                {
                    "event": "closed",
                    "measure": measure,
                    "limit": value,
                    "reason": "the limit no longer applies"
                    if gone
                    else "the limit was raised"
                    if budget_changed and not settled
                    else "exposure is back within the limit",
                }
            )
        elif b.under_since is None:
            patch["under_since"] = now.isoformat()
            events.append({"event": "back_within_limit", "measure": measure})
    else:
        if b.under_since is not None:
            patch["under_since"] = None
        if acceptance is not None and exceeds(measure, acceptance.level):
            reopen("acceptance_exceeded")
        if acceptance is None:
            deadline = patch.get("deadline", b.deadline and b.deadline.isoformat())
            overdue = deadline is not None and now > datetime.fromisoformat(deadline)
            if status == "remediating" and b.plan_due is not None and now > b.plan_due:
                patch["status"] = "open"
                _escalate(state, b, patch, events, now, "the remediation plan missed its date")
            elif status in ("open", "requested") and overdue:
                reason = (
                    "the request was not decided by the deadline"
                    if status == "requested"
                    else "no response by the deadline"
                )
                _escalate(state, b, patch, events, now, reason)

    if abs(value - b.limit_value) > _EPS and not gone:
        patch["limit_value"] = value
    if not patch and not events:
        return []
    return [("breach_changed", {"breach_id": b.id, "patch": patch, "events": events})]


def _escalate(
    state: RegisterState, b: Breach, patch: dict, events: list[dict], now: datetime, reason: str
) -> None:
    above = chain_above(state, b.scope_id)
    level = patch.get("level", b.level)
    if level < len(above):
        patch.update(
            holder=above[level],
            level=level + 1,
            deadline=response_deadline(state, b.limit, now).isoformat(),
        )
        events.append({"event": "escalated", "to": above[level], "reason": reason})
    else:
        # Nobody is above the company's owner; the record shows it went unanswered.
        patch.update(deadline=None)
        events.append({"event": "unanswered_at_the_top", "reason": reason})
