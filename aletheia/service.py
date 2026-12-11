"""Every operation Aletheia offers. The tool interface and the command line are
thin wrappers over this module; all authority checks and all business rules
live here, and every change goes through the ledger."""

from __future__ import annotations

import copy
import math
import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any

import numpy as np
from pydantic import ValidationError

from . import (
    calibration,
    escalation,
    evalbar,
    inference,
    links,
    notify,
    pooling,
    reorg,
    simulation,
)
from . import exposure as exp
from .model import (
    HARM_CLASSES,
    AletheiaError,
    Beliefs,
    Budget,
    Condition,
    ConditionSetting,
    Control,
    ControlCondition,
    Decision,
    Draft,
    Driver,
    Entry,
    Evidence,
    Indicator,
    Job,
    Limits,
    LossEvent,
    Milestone,
    Notification,
    Principal,
    Proposal,
    Range,
    Risk,
    RiskSpec,
    Scope,
    Settings,
    SideEffect,
    Signal,
)
from .state import RegisterState, apply, fold
from .store import DRY_RUN, Store, Transaction

ROLES = ("risk_function", "audit")

# What a platform agent may write, by role. Everything else is refused, and
# everything it does write goes through the same rules as anyone's.
AGENT_WRITES = {
    "discovery": {"propose_risk"},
    "update": {
        "submit_evidence",
        "submit_driver_evidence",
        "record_control",
        "propose_risk_change",
        "propose_repool",
        # What it reads may show that something happened. A person confirms
        # it before it counts.
        "report_loss_event",
    },
    "calibration": {"challenge_estimate", "report_loss_event"},
    "briefing": {"post_briefing"},
}
# How alike a draft risk and a reference class must be for the class to be
# suggested to it (a cosine of their words, 0 to 1). Listing on request shows
# classes half as alike.
SIMILAR_ENOUGH = 0.3
# How alike two risks' titles and descriptions must be for them to be offered
# as possibly the same risk, counted twice.
DUPLICATE_LIKELY = 0.45

CONNECTOR = "aletheia:connector"
SCHEDULER = "aletheia:scheduler"


def _cursor_key(source: str, feed: str | None) -> str:
    return source if feed is None else f"{source}/{feed}"


def _new(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _estimate_moves(before, after, factors) -> dict:
    """How far a risk's own estimate of each factor moves: its middle and 90%
    range before and after, and how many times its mean is multiplied."""
    b, a = inference.summarize(before), inference.summarize(after)
    out = {}
    for f in sorted(set(factors)):
        if f not in b or f not in a:
            continue

        def view(x):
            return {k: round(x[k], 4) for k in ("mean", "p5", "p50", "p95")}

        out[f] = {
            "unit": a[f]["unit"],
            "from": view(b[f]),
            "to": view(a[f]),
            "mean_times": round(a[f]["mean"] / b[f]["mean"], 2) if b[f]["mean"] else None,
        }
    return out


def _positive_amount(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _money(x: float) -> str:
    return str(int(round(x)))


def _p(x: float) -> float:
    return round(float(x), 6)


def _parse_date(value) -> datetime:
    """A date or a moment, as a moment in UTC."""
    if isinstance(value, datetime):
        when = value
    else:
        when = datetime.fromisoformat(str(value))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _not_found(what: str) -> AletheiaError:
    return AletheiaError("not_found", f"no such {what}")


def _parse(model, data, what: str):
    try:
        return model.model_validate(data)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(x) for x in first["loc"])
        raise AletheiaError(
            "invalid_input", f"{what}{': ' + where if where else ''}: {first['msg']}"
        ) from None


def _public_url() -> str:
    return os.environ.get("ALETHEIA_PUBLIC_URL", "http://localhost:8080").rstrip("/")


class _ReadThrough:
    """Reads cached trial vectors but never stores hypothetical ones."""

    def __init__(self, store: Store):
        self._store = store

    def get_trials(self, key):
        return self._store.get_trials(key)

    def put_trials(self, key, trials):
        return None


class Service:
    # A feed not read in full for longer than this is stale (issue 76). The
    # worker reads most every 15 minutes and some daily; ALETHEIA_FEED_STALE_HOURS
    # changes it.
    FEED_STALE_AFTER = timedelta(hours=26)

    def __init__(self, store: Store):
        self.store = store
        hours = os.environ.get("ALETHEIA_FEED_STALE_HOURS", "").strip()
        if hours:
            try:
                self.FEED_STALE_AFTER = timedelta(hours=float(hours))
            except ValueError:
                raise AletheiaError(
                    "invalid_input", "ALETHEIA_FEED_STALE_HOURS is a number of hours"
                ) from None

    def _mark_read(self, key: str) -> None:
        """Note that a feed was read in full just now. Kept beside the ledger:
        reading is not a fact about risk."""
        if not DRY_RUN.get():
            self.store.mark_feed_read(key, self.store.clock())

    def _feed_health(self, key: str | None, reads: dict | None = None) -> dict | None:
        if key is None:
            return None
        reads = self.store.feed_reads() if reads is None else reads
        at = reads.get(key)
        return {
            "feed": key,
            "read_at": at.isoformat() if at else None,
            "stale": at is None or self.store.clock() - at > self.FEED_STALE_AFTER,
        }

    def list_feeds(self, principal: Principal) -> dict:
        """Each publisher's feed this register reads, when it was last read in
        full, and whether that is so long ago that what came from it is stale:
        the publisher down, a grant removed, or the identity provider not
        reached. It names publishers and feeds only, so anyone may look."""
        state = self.store.read()
        reads = self.store.feed_reads()
        keys = sorted(set(reads) | set(state.feed_cursors))
        return {
            "stale_after_hours": self.FEED_STALE_AFTER.total_seconds() / 3600,
            "feeds": [self._feed_health(k, reads) for k in keys],
        }

    # --- authority -----------------------------------------------------------

    @staticmethod
    def _roles(state: RegisterState, principal: Principal) -> list[str]:
        return state.roles.get(principal.id, [])

    def _sees_all(self, state: RegisterState, principal: Principal) -> bool:
        return principal.job_id is None and bool(self._roles(state, principal))

    @staticmethod
    def _job_guard(state: RegisterState, principal: Principal, action: str) -> None:
        if principal.job_id is None:
            return
        job = state.jobs.get(principal.job_id)
        if job is None or job.status != "running":
            raise AletheiaError("not_permitted_for_tier", "this job is not running")
        if action not in AGENT_WRITES.get(job.role, set()) | {"complete_job"}:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"a {job.role} agent cannot do this; it is for the scope's owner or a person",
            )

    def _can_see(self, state: RegisterState, principal: Principal, scope_id: str) -> bool:
        if scope_id not in state.scopes:
            return False
        if principal.job_id is not None:
            # A platform agent sees its job's scope and what lies beneath it.
            job = state.jobs.get(principal.job_id)
            return job is not None and scope_id in state.subtree(job.scope_id)
        if self._sees_all(state, principal):
            return True
        chain = [scope_id, *state.ancestors(scope_id)]
        return any(state.scopes[s].owner == principal.id for s in chain)

    def _scope(self, state: RegisterState, principal: Principal, scope_id: str) -> Scope:
        """The scope, or not_found if it is missing or outside the caller's
        authority; the two are deliberately indistinguishable."""
        if not isinstance(scope_id, str) or not self._can_see(state, principal, scope_id):
            raise _not_found("scope")
        return state.scopes[scope_id]

    def _risk(self, state: RegisterState, principal: Principal, risk_id: str) -> Risk:
        risk = state.risks.get(risk_id) if isinstance(risk_id, str) else None
        if risk is None or not self._can_see(state, principal, risk.scope_id):
            raise _not_found("risk")
        return risk

    def _owned(self, state: RegisterState, principal: Principal) -> list[Scope]:
        return sorted(
            (s for s in state.scopes.values() if s.owner == principal.id), key=lambda s: s.name
        )

    def _speaks_for(self, state: RegisterState, principal: Principal, proposal) -> set[str]:
        """The scopes a proposal needs an answer from that this person can
        answer for: those they own, or all of them if they own the lowest
        scope above them all, which is where a disagreement between owners
        is settled. Empty for a proposal that needs only its own scope."""
        if not proposal.also_needs:
            return set()
        needed = [proposal.scope_id, *proposal.also_needs]
        needed = [x for x in needed if x in state.scopes]
        above = needed[0]
        for scope_id in needed[1:]:
            above = reorg.common_ancestor(state, above, scope_id)
        if state.scopes[above].owner == principal.id:
            return set(needed)
        return {x for x in needed if state.scopes[x].owner == principal.id}

    @staticmethod
    def _needs_view(state: RegisterState, scope_ids) -> list[dict]:
        return [
            {"scope": state.scopes[x].name, "owner": state.scopes[x].owner}
            for x in sorted(scope_ids, key=lambda x: state.scopes[x].name)
        ]

    def _require_owner(self, scope: Scope, principal: Principal, action: str) -> None:
        if scope.owner != principal.id:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"only the owner of {scope.name} ({scope.owner}) can {action}",
            )

    # --- writing -------------------------------------------------------------

    def _write(
        self,
        principal: Principal,
        key: str | None,
        rationale: str | None,
        fn: Callable[[Transaction, Callable[..., Entry]], dict],
        action: str = "other",
    ) -> dict:
        if not key or not isinstance(key, str):
            raise AletheiaError("invalid_input", "idempotency_key is required")
        if not rationale or not rationale.strip():
            raise AletheiaError("invalid_input", "rationale is required")
        with self.store.transaction() as tx:
            earlier = tx.state.results.get(f"{principal.id}\x1f{key}")
            if earlier is not None:
                return earlier
            self._job_guard(tx.state, principal, action)

            def record(type_: str, payload: dict, result: dict) -> Entry:
                entry_id = _new("led")
                result["ledger_ref"] = [entry_id]
                return tx.append(
                    Entry(
                        id=entry_id,
                        type=type_,  # type: ignore[arg-type]
                        payload={**payload, "result": result},
                        principal=principal.id,
                        rationale=rationale.strip(),
                        idempotency_key=key,
                        job_id=principal.job_id,
                        agent=principal.agent,
                        recorded_at=self.store.clock(),
                    )
                )

            result = fn(tx, record)
            self._evaluate(tx)
            self._queue_notifications(tx)
            return result

    def _queue_notifications(self, tx: Transaction) -> None:
        """Record who should be told about what this transaction did."""
        for entry in list(tx.appended):
            if entry.type.startswith("notification_"):
                continue
            for note in notify.for_entry(tx.state, entry):
                self._queue(tx, escalation.ENGINE, **note)

    def _queue(self, tx: Transaction, sent_by: str, **fields) -> Notification:
        note = Notification(
            id=_new("note"), sent_by=sent_by, created_at=self.store.clock(), **fields
        )
        self._system(
            tx, sent_by, "notification_queued", {"notification": note.model_dump(mode="json")}
        )
        return note

    def _evaluate(self, tx: Transaction) -> int:
        """Bring breaches up to date with the register and the clock."""
        now = self.store.clock()
        for risk in tx.state.active_risks():
            if not risk.live and risk.spec.starts_on <= now:
                tx.append(
                    Entry(
                        id=_new("led"),
                        type="risk_started",
                        payload={"risk_id": risk.id, "scope_id": risk.scope_id},
                        principal=escalation.ENGINE,
                        recorded_at=now,
                    )
                )
        for condition in sorted(tx.state.conditions.values(), key=lambda c: c.id):
            indicator = tx.state.indicators.get(condition.state_from or "")
            if condition.state is None or indicator is None or condition.state_at is None:
                continue
            if now - condition.state_at > timedelta(days=2 * indicator.cadence_days):
                # No reading for twice the indicator's cadence: no longer measured.
                tx.append(
                    Entry(
                        id=_new("led"),
                        type="condition_lapsed",
                        payload={"condition_id": condition.id, "indicator_id": indicator.id},
                        principal=escalation.ENGINE,
                        recorded_at=now,
                    )
                )
        changes = escalation.evaluate(tx.state, exp.Trials(tx.state, self.store), now)
        for type_, payload in changes:
            tx.append(
                Entry(
                    id=_new("led"),
                    type=type_,  # type: ignore[arg-type]
                    payload=payload,
                    principal=escalation.ENGINE,
                    recorded_at=now,
                )
            )
        # A breach is also a prompt for a fuller explanation than a notification.
        for type_, payload in changes:
            if type_ == "breach_opened":
                breach = payload["breach"]
                self._create_job(
                    tx,
                    role="briefing",
                    scope_id=breach["scope_id"],
                    breach_ids=[breach["id"]],
                    reason="a breach opened",
                    question="Explain this breach to the scope's owner: what moved, why, "
                    "and what their options are.",
                )
        return len(changes)

    def tick(self) -> dict:
        """Apply the passage of time: confirm breaches, escalate missed
        deadlines, expire acceptances. Run on a timer."""
        with self.store.transaction() as tx:
            quiet = self._accrue(tx)
            changes = self._evaluate(tx)
            self._queue_notifications(tx)
            return {"changes": changes, "quiet_periods": quiet}

    def _accrue(self, tx: Transaction) -> int:
        """Count time without a recorded loss as evidence (DESIGN 5.2). Each
        risk's frequency is updated with zero events over the period since it
        was last counted. Losses are added separately when confirmed, so the
        two together are the full record."""
        now = self.store.clock()
        step = timedelta(days=tx.state.settings.quiet_period_days)
        count = 0
        for risk in tx.state.live_risks():
            # A risk that needs a driver is quiet whenever the driver is absent,
            # which says nothing about its rate when the driver is present.
            if any(link.requires for link in risk.spec.drivers):
                continue
            # That something irreversible has not happened yet is not evidence
            # about how likely it is: had it happened, nobody would be counting.
            if risk.spec.irreversible:
                continue
            since = risk.clock_at or risk.created_at
            if now - since < step:
                continue
            years = (now - since).total_seconds() / calibration.YEAR
            evidence = Evidence(
                id=_new("ev"),
                factor="frequency",
                observations={"events": 0, "years": years},
                summary="No loss recorded in this period.",
                source_ref=f"clock:{now.date().isoformat()}",
                submitted_by=escalation.ENGINE,
                recorded_at=now,
            )
            self._scale_evidence(tx.state, risk, [evidence])
            self._system(
                tx,
                escalation.ENGINE,
                "quiet_period_applied",
                {
                    "risk_id": risk.id,
                    "until": now.isoformat(),
                    "evidence": evidence.model_dump(mode="json"),
                },
            )
            count += 1
        return count

    # --- administration (people only) ----------------------------------------

    def bootstrap(
        self, principal: Principal, company: str, owner: str, settings: dict | None = None
    ) -> dict:
        """Create the company scope. Possible exactly once."""
        self._require_human(principal, "set up the company")
        cfg = _parse(Settings, {**(settings or {}), "company": company}, "settings")

        def run(tx, record):
            if tx.state.scopes:
                raise AletheiaError("conflict", "the company has already been set up")
            slug = re.sub(r"[^a-z0-9]+", "_", company.lower()).strip("_") or "company"
            scope = Scope(id=f"scope_{slug}", name=company, parent_id=None, owner=owner)
            result = {"scope_id": scope.id, "owner": owner}
            record(
                "company_bootstrapped",
                {"settings": cfg.model_dump(), "scope": scope.model_dump()},
                result,
            )
            return result

        return self._write(principal, f"bootstrap:{company}:{owner}", "Initial setup.", run)

    def set_unmodelled(
        self, principal: Principal, scope_id: str, share: float | None, rationale: str
    ) -> dict:
        """Set the allowance a scope carries for what the register does not
        contain, as a share added to its measures (0.2 adds a fifth), or
        clear it with None so the scope uses the one above. For the risk
        function, in person."""
        self._require_human(principal, "set the allowance for what is not modelled")
        if share is not None and (
            isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 <= share <= 5
        ):
            raise AletheiaError("invalid_input", "share is between 0 and 5, or none to clear it")

        def run(tx, record):
            state = tx.state
            if "risk_function" not in self._roles(state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "only the risk function sets the allowance for what is not modelled",
                )
            if scope_id not in state.scopes:
                raise _not_found("scope")
            after = state.model_copy(deep=True)
            if share is None:
                after.unmodelled.pop(scope_id, None)
            else:
                after.unmodelled[scope_id] = float(share)
            result = {
                "scope_id": scope_id,
                "share": share,
                "effect": self._effect_on(state, after, scope_id),
                "the_record_suggests": self._unmodelled_record(state, scope_id),
            }
            record("unmodelled_set", {"scope_id": scope_id, "share": share}, result)
            return result

        return self._write(principal, f"unmodelled:{scope_id}:{share}:{rationale}", rationale, run)

    def set_diversification(
        self, principal: Principal, scope_id: str, share: float | None, rationale: str
    ) -> dict:
        """Set how much of its children's measured diversification benefit a
        scope may allocate on (DESIGN 6.2): 0 allows none, 1 all of it. None
        clears it, so the scope uses the one above. For the risk function, in
        person."""
        self._require_human(principal, "set the diversification credit")
        self._check_share(share)

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "only the risk function sets the diversification credit",
                )
            entry_type, recorded, result = self._diversification_change(
                tx.state, principal.id, {"scope_id": scope_id, "share": share}
            )
            record(entry_type, recorded, result)
            return result

        return self._write(
            principal, f"diversification:{scope_id}:{share}:{rationale}", rationale, run
        )

    @staticmethod
    def _check_share(share) -> None:
        if share is not None and (
            isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 <= share <= 1
        ):
            raise AletheiaError("invalid_input", "share is between 0 and 1, or none to clear it")

    def _diversification_change(
        self, state: RegisterState, by: str, payload: dict
    ) -> tuple[str, dict, dict]:
        """The entry, ledger payload and answer of setting a scope's
        diversification credit, as it would be made now."""
        scope_id, share = payload["scope_id"], payload["share"]
        self._check_share(share)
        if scope_id not in state.scopes:
            raise _not_found("scope")
        after = state.model_copy(deep=True)
        if share is None:
            after.diversification.pop(scope_id, None)
        else:
            after.diversification[scope_id] = float(share)
        # Lowering it never undoes an allocation already made; where one
        # now rests on more credit than is allowed, the scope says so.
        trials = exp.Trials(after, self.store)
        result = {
            "scope_id": scope_id,
            "share": share,
            "here_and_below": {
                sid: view
                for sid in sorted(after.subtree(scope_id))
                if (view := self._diversification_view(after, trials, sid)) is not None
            },
        }
        return "diversification_set", {"scope_id": scope_id, "share": share}, result

    def _diversification_view(
        self, state: RegisterState, trials: exp.Trials, scope_id: str
    ) -> dict | None:
        """What a scope's children save by not all having their worst years at
        once, the credit it may take for that on its tail limit, and the
        credit its allocations already take."""
        budget = state.budgets.get(scope_id)
        measured = exp.diversification(state, trials, scope_id)
        if budget is None or measured is None:
            return None
        children = [state.budgets[c] for c in measured["children"]]
        in_use = exp.credit_in_use(budget, children)
        out = {
            "children_tail_separately": _money(measured["children_tail_separately"]),
            "children_tail_together": _money(measured["children_tail_together"]),
            "benefit": _p(measured["benefit"]),
            # Dependence comes only from shared drivers; the rest of the
            # children's tail is treated as independent, which is assumed.
            "tail_from_risks_with_a_driver": _p(measured["linked"]),
            "share_allowed": measured["share"],
            "set_on": next(
                (
                    state.scopes[x].name
                    for x in (scope_id, *state.ancestors(scope_id))
                    if x in state.diversification
                ),
                None,
            ),
            "credit_allowed": _p(measured["credit"]),
            "credit_in_use": _p(in_use),
        }
        if in_use > measured["credit"] + 1e-6:
            out["note"] = (
                "The children's tail limits rest on more diversification than is "
                "allowed now. Nothing is undone, but the scope's own tail limit may "
                "be breached while every child is within its own."
            )
        return out

    @staticmethod
    def _unmodelled_record(state: RegisterState, scope_id: str) -> dict:
        """What the scope's own losses say about how much it fails to model:
        confirmed losses that matched no risk, against those that matched one."""
        inside = state.subtree(scope_id)
        matched = unmatched = 0
        matched_cost = unmatched_cost = 0.0
        for event in state.losses.values():
            if event.status != "confirmed" or event.kind != "loss" or event.scope_id not in inside:
                continue
            if event.risk_id is None:
                unmatched, unmatched_cost = unmatched + 1, unmatched_cost + (event.cost or 0)
            else:
                matched, matched_cost = matched + 1, matched_cost + (event.cost or 0)
        share = None
        if matched_cost > 0:
            share = round(unmatched_cost / matched_cost, 3)
        elif matched > 0:
            share = round(unmatched / matched, 3)
        return {
            "losses_matching_a_risk": matched,
            "losses_matching_none": unmatched,
            # Unmatched loss per unit of matched loss, by cost where costs are
            # known. None until there is a matched loss to compare with.
            "share": share,
            "caution": "This counts surprises of kinds already met. It cannot size "
            "what has never happened.",
        }

    # --- auto-apply earned by evaluations (evalbar.py) -------------------------

    EVAL_ROLES = ("update", "discovery", "calibration", "briefing")

    def record_eval(
        self,
        principal: Principal,
        role: str,
        model: str,
        runs: int,
        passed: int,
        by_scenario: dict,
        idempotency_key: str,
    ) -> dict:
        """A person in the risk function records how a role's agent did on
        its evaluation, on one model. Never an agent: a role does not vouch
        for itself."""
        self._require_human(principal, "record an evaluation")
        if role not in self.EVAL_ROLES:
            raise AletheiaError("invalid_input", f"role is one of {', '.join(self.EVAL_ROLES)}")
        if not isinstance(model, str) or not model.strip():
            raise AletheiaError("invalid_input", "model names the model it was run on")
        if not isinstance(runs, int) or runs < 1 or not isinstance(passed, int):
            raise AletheiaError("invalid_input", "runs is at least one")
        if not 0 <= passed <= runs:
            raise AletheiaError("invalid_input", "passed is between 0 and runs")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function records an evaluation"
                )
            payload = {
                "role": role,
                "model": model.strip(),
                "runs": runs,
                "passed": passed,
                "by_scenario": dict(by_scenario or {}),
                "recorded_by": principal.id,
                "at": self.store.clock().isoformat(),
            }
            result = {"role": role, **evalbar.standing(payload, self.store.clock())}
            record("eval_recorded", payload, result)
            return result

        return self._write(principal, idempotency_key, f"Evaluated {role} on {model}.", run)

    def list_eval_standing(self, principal: Principal) -> dict:
        """Where each platform agent role stands against the bar, and why."""
        state, now = self.store.read(), self.store.clock()
        return {
            "bar": evalbar.bar(),
            "model": evalbar.current_model(),
            "roles": [
                {"role": role, **evalbar.standing(state.eval_results.get(role), now)}
                for role in self.EVAL_ROLES
            ],
        }

    def _earned(self, state: RegisterState, principal: Principal, action: str) -> tuple[bool, str]:
        """Whether this caller may apply judged evidence at once: a person
        always; an agent only while its role meets the bar."""
        if principal.human:
            return True, ""
        role = principal.role if principal.job_id else evalbar.ROLE_OF.get(action)
        if role is None:
            return True, ""
        s = evalbar.standing(state.eval_results.get(role), self.store.clock())
        if s["earned"]:
            return True, ""
        return False, f"The {role} agent has not earned auto-apply: {s['why']} The owner decides."

    def grant_role(self, principal: Principal, to: str, role: str) -> dict:
        self._require_human(principal, "grant roles")

        def run(tx, record):
            entry_type, recorded, result = self._role_grant_change(
                tx.state, principal.id, {"principal": to, "role": role}
            )
            record(entry_type, recorded, result)
            return result

        return self._write(principal, f"grant:{to}:{role}", f"Grant {role} to {to}.", run)

    @staticmethod
    def _role_grant_change(state: RegisterState, by: str, payload: dict) -> tuple[str, dict, dict]:
        """The entry, ledger payload and answer of giving a role, as `by`
        would give it now. Only the company owner gives roles."""
        to, role = payload["principal"], payload["role"]
        if role not in ROLES:
            raise AletheiaError("invalid_input", f"role must be one of {', '.join(ROLES)}")
        if not isinstance(to, str) or not to.strip() or len(to) > 200:
            raise AletheiaError("invalid_input", "to is the subject their sign-in names")
        root = state.root()
        if root is None or root.owner != by:
            raise AletheiaError("not_permitted_for_tier", "only the company owner can grant roles")
        result = {"principal": to, "role": role}
        return "role_granted", {"principal": to, "role": role}, result

    @staticmethod
    def _from_arrival_curve(driver: dict) -> dict:
        """Turn "the chance it has arrived within n years" into the yearly
        chances that add up to it. The first year stays as stated; each later
        stretch gets the constant yearly chance that reaches the next point."""
        bad = AletheiaError(
            "invalid_input",
            "arrives_within maps years (2 or more) to the chance of arrival by then, "
            "rising with the years and above the first year's chance; it is for a "
            "persistent driver and replaces `later`",
        )
        curve = driver["arrives_within"]
        if not isinstance(curve, dict) or not driver.get("persistent") or driver.get("later"):
            raise bad
        try:
            points = sorted((int(y), float(c)) for y, c in curve.items())
            first = driver.get("probability")
            if first is None:
                prior = inference.fit_beta(_parse(Range, driver.get("range"), "driver: range"))
                first = prior.a / (prior.a + prior.b)
            first = float(first)
        except (TypeError, ValueError):
            raise bad from None
        later, year, survived = [], 1, 1 - first
        for until, chance in points:
            if until <= year or not 0 < chance < 1 or 1 - chance >= survived:
                raise bad
            yearly = 1 - ((1 - chance) / survived) ** (1 / (until - year))
            later.append({"from_year": year + 1, "probability": yearly})
            year, survived = until, 1 - chance
        return {k: v for k, v in driver.items() if k != "arrives_within"} | {"later": later}

    def set_driver(self, principal: Principal, driver: dict, rationale: str, key: str) -> dict:
        """Create or revise a shared driver. The driver catalogue belongs to
        the risk function. A driver is given either a fixed probability or a
        calibrated range, and may be influenced by other drivers. Over the
        years ahead its chance can change: give `later` (the yearly chance
        from each year on), or for a persistent driver `arrives_within` (the
        chance it has arrived within n years, as a survey would publish it)."""
        self._require_human(principal, "change drivers")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can change drivers"
                )
            payload, result = self._driver_change(tx.state, principal.id, driver)
            record("driver_set", payload, result)
            return result

        return self._write(principal, key, rationale, run)

    def _driver_change(self, state: RegisterState, by: str, driver: dict) -> tuple[dict, dict]:
        """What setting a driver records, checked against the register, as
        `by` would set it: the ledger payload and the answer."""
        if isinstance(driver, dict) and ("prior" in driver or "evidence" in driver):
            raise AletheiaError(
                "invalid_input", "a driver's belief and evidence are not set directly"
            )
        if isinstance(driver, dict) and driver.get("arrives_within"):
            driver = self._from_arrival_curve(driver)
        d = _parse(Driver, driver, "driver")

        for influence in d.influenced_by:
            if influence.driver_id not in state.drivers or influence.driver_id == d.id:
                raise AletheiaError(
                    "invalid_input", f"unknown driver {influence.driver_id!r} in influenced_by"
                )
            # No circles: a driver cannot, through others, influence itself.
            seen, frontier = set(), [influence.driver_id]
            while frontier:
                current = frontier.pop()
                if current == d.id:
                    raise AletheiaError(
                        "invalid_input",
                        f"{d.name} would influence itself through {influence.driver_id}",
                    )
                if current not in seen:
                    seen.add(current)
                    frontier.extend(x.driver_id for x in state.drivers[current].influenced_by)
        existing = state.drivers.get(d.id)
        restated = existing is None or existing.range != d.range
        new = d.model_copy(
            update={
                "estimated_by": by if restated else existing.estimated_by,
                "estimated_at": self.store.clock() if restated else existing.estimated_at,
                "prior": inference.fit_beta(d.range) if d.range is not None else None,
                # Restating the range starts the belief over; what has been
                # observed since still counts on top of it.
                "evidence": existing.evidence if existing and d.range is not None else [],
            }
        )
        return {"driver": new.model_dump(mode="json")}, {"driver_id": new.id}

    @staticmethod
    def _require_human(principal: Principal, action: str) -> None:
        if not principal.human:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"only a signed-in person can {action}; an agent may prepare it",
            )

    # --- orientation ---------------------------------------------------------

    def whoami(self, principal: Principal) -> dict:
        state = self.store.read()
        owned = self._owned(state, principal)
        root = state.root()
        return {
            "principal": principal.id,
            "roles": self._roles(state, principal),
            "owns": [{"scope_id": s.id, "name": s.name} for s in owned],
            "sees_everything": self._sees_all(state, principal),
            "company": state.settings.company,
            "company_scope_id": root.id
            if root and self._can_see(state, principal, root.id)
            else None,
            "currency": state.settings.currency,
            "horizon": "rolling 12 months",
            "tail_measure": f"expected shortfall at {state.settings.tail_level:.0%}",
        }

    @staticmethod
    def _scope_name(state: RegisterState, scope_id: str | None) -> str | None:
        scope = state.scopes.get(scope_id) if scope_id else None
        return scope.name if scope else None

    def _draft_scope(self, state: RegisterState, draft) -> dict:
        """The scope a draft is about, where it is about one."""
        p = draft.payload
        scope_id = p.get("scope_id") or p.get("parent_id")
        if draft.kind == "acceptance" and p.get("breach_id") in state.breaches:
            scope_id = state.breaches[p["breach_id"]].scope_id
        name = self._scope_name(state, scope_id)
        return {"scope_id": scope_id, "scope": name} if name else {}

    def list_my_actions(self, principal: Principal) -> dict:
        state = self.store.read()
        mine = {s.id for s in self._owned(state, principal)}
        items: list[dict] = []
        for prop in state.proposals.values():
            if prop.kind == "driver_evidence":
                is_mine = "risk_function" in self._roles(state, principal)
            elif prop.also_needs:
                # Waiting on this person for a scope of theirs, or to settle it.
                waiting = {prop.scope_id, *prop.also_needs} - set(prop.accepted_for)
                is_mine = bool(waiting & self._speaks_for(state, principal, prop))
            else:
                is_mine = prop.scope_id in mine
            if prop.status == "pending" and is_mine:
                item = {
                    "type": "decide_proposal",
                    "since": prop.created_at.isoformat(),
                    "scope": self._scope_name(state, prop.scope_id),
                    **self._proposal_view(state, prop),
                }
                if prop.kind == "new_risk":
                    twins = self._possible_duplicates(state, principal, prop.spec, prop.id)
                    if twins:
                        item["possible_duplicates"] = twins
                items.append(item)
        for draft in state.drafts.values():
            if draft.status == "waiting" and draft.approver == principal.id:
                items.append(
                    {
                        "type": "commit_draft",
                        "draft_id": draft.id,
                        "kind": draft.kind,
                        **self._draft_scope(state, draft),
                        "drafted_by": draft.drafted_by,
                        "how": "A person must commit this on the approval surface.",
                        "link": f"{_public_url()}/approvals#draft-{draft.id}",
                        "since": draft.created_at.isoformat(),
                    }
                )
        for d in state.decisions.values():
            if d.status != "proposed":
                continue
            base = {
                "decision_id": d.id,
                "scope_id": d.scope_id,
                "scope": self._scope_name(state, d.scope_id),
                "untrusted_title": d.title,
                "proposed_by": d.proposed_by,
                "since": d.created_at.isoformat(),
            }
            if d.scope_id in mine:
                items.append({"type": "decide_decision", **base})
                continue
            # An owner above is told when a decision below would move their own
            # scope's state against its budget.
            moved = [
                row["name"]
                for row in d.evaluation_when_proposed
                if row["scope_id"] in mine
                and row["before"]["budget_state"] != row["after"]["budget_state"]
            ]
            if moved:
                items.append({"type": "decision_to_note", "would_change": moved, **base})
        for event in state.losses.values():
            if event.status == "pending" and self._may_decide_loss(
                state, principal, event.scope_id
            ):
                items.append(
                    {
                        "type": "confirm_loss_event",
                        "how": "A person confirms or rejects it on the approval surface.",
                        "since": event.recorded_at.isoformat(),
                        "scope": self._scope_name(state, event.scope_id),
                        **self._loss_view(state, event),
                    }
                )
        for pair in self._duplicate_pairs(
            state, principal, {r.scope_id for r in state.active_risks() if r.scope_id in mine}
        ):
            a, b = (state.risks[x] for x in pair["risk_ids"])
            if a.scope_id not in mine and b.scope_id not in mine:
                continue
            items.append(
                {
                    "type": "check_possible_duplicate",
                    **pair,
                    "how": "If they are the same, retire one with propose_risk_change "
                    "(retire, duplicate_of) and move what applies to the other; if not, "
                    "say so with mark_risks_distinct.",
                    "since": max(a.created_at, b.created_at).isoformat(),
                }
            )
        if "risk_function" in self._roles(state, principal):
            for c in sorted(state.conditions.values(), key=lambda c: c.id):
                if c.learned is None:
                    continue
                sides = [x for x in ("risks", "controls") if getattr(c.learned, x).get("flagged")]
                if sides:
                    # Its links have not predicted better than no link: the
                    # indicator may be managed rather than the condition.
                    items.append(
                        {
                            "type": "review_condition_links",
                            "condition_id": c.id,
                            "name": c.name,
                            "sides": sides,
                            "counted_for": {x: getattr(c.learned, x)["counted_for"] for x in sides},
                            "how": "Look at get_condition's learning. Revise the bands or "
                            "the figures with set-condition, or have owners change the links.",
                            "since": c.learned.at.isoformat(),
                        }
                    )
        now = self.store.clock()
        for risk in state.active_risks():
            if risk.scope_id not in mine:
                continue
            for c in state.controls_on(risk.id, planned=True):
                late = exp.late_step(c, now)
                if late is None:
                    continue
                # A step has slipped: the horizon counts nothing from it on
                # until progress is recorded or the plan is changed.
                items.append(
                    {
                        "type": "update_plan",
                        "control_id": c.id,
                        "risk_id": risk.id,
                        "scope": self._scope_name(state, risk.scope_id),
                        "untrusted_title": f"{c.name} ({risk.spec.title})",
                        "step_due": late[0].date().isoformat(),
                        "share_due": late[1],
                        "done": c.progress,
                        "how": "Record progress, move the plan's dates, or record it as in "
                        "place (record_control).",
                        "since": late[0].isoformat(),
                    }
                )
        for b in state.active_breaches():
            scope = state.scopes[b.scope_id]
            base = {
                "breach_id": b.id,
                "scope_id": b.scope_id,
                "scope": scope.name,
                "limit": b.limit,
                "status": b.status,
                "deadline": b.deadline.isoformat() if b.deadline else None,
                "since": b.opened_at.isoformat(),
            }
            if b.status == "open" and scope.owner == principal.id:
                items.append({"type": "respond_to_breach", **base})
            if b.status == "open" and b.holder == principal.id and scope.owner != principal.id:
                items.append(
                    {
                        "type": "act_on_escalated_breach",
                        "how": "Accept the excess for a term (draft_acceptance), "
                        "reallocate budget (draft_budget_allocation), or direct the owner.",
                        **base,
                    }
                )
            if b.status == "requested" and b.request and b.request["approver"] == principal.id:
                items.append({"type": "decide_" + b.request["kind"], **base})
            if b.status == "remediating" and scope.owner == principal.id:
                items.append(
                    {"type": "complete_remediation", **base, "plan_due": b.plan_due.isoformat()}
                )
            if principal.id in b.informed and b.holder != principal.id:
                items.append({"type": "breach_to_note", **base})
        items.sort(key=lambda i: (i["since"], i["type"], i.get("limit", ""), i.get("scope_id", "")))
        return {"actions": items}

    @staticmethod
    def _proposal_title(state: RegisterState, prop: Proposal) -> str:
        if prop.kind == "new_risk":
            return prop.spec.title
        if prop.kind == "driver_evidence":
            return f"Evidence on the driver: {state.drivers[prop.driver_id].name}"
        if prop.kind == "control":
            verb = "Remove" if prop.control.get("status") == "removed" else "Record"
            risk = state.risks[prop.risk_id].spec.title
            return f"{verb} control '{prop.control['name']}' on: {risk}"
        if prop.kind == "risk_change":
            verb = "Retire" if prop.change.get("retire") else "Change"
            return f"{verb}: {state.risks[prop.risk_id].spec.title}"
        title = state.risks[prop.risk_id].spec.title
        return {
            "evidence": f"Evidence on: {title}",
            "estimate": f"Challenge to the estimate of: {title}",
            "repool": f"Re-pool the starting estimate of: {title}",
            "withdrawal": f"Challenge to a judgement on: {title}",
        }[prop.kind]

    def _proposal_view(self, state: RegisterState, prop: Proposal) -> dict:
        out = {
            "proposal_id": prop.id,
            "kind": prop.kind,
            "scope_id": prop.scope_id,
            "title": self._proposal_title(state, prop),
            "proposed_by": prop.proposed_by,
            "untrusted_rationale": prop.rationale,
        }
        if prop.also_needs:
            waiting = {prop.scope_id, *prop.also_needs} - set(prop.accepted_for)
            out |= {
                "needs_every_owner_it_affects": True,
                "accepted_for": [
                    state.scopes[x].name for x in prop.accepted_for if x in state.scopes
                ],
                "still_needs": self._needs_view(state, {x for x in waiting if x in state.scopes}),
            }
        if prop.kind == "estimate":
            out |= {
                "risk_id": prop.risk_id,
                "why": prop.reason,
                "restated_ranges": {f: r.model_dump() for f, r in prop.ranges.items()},
            }
        if prop.kind == "withdrawal":
            out |= {"risk_id": prop.risk_id, "why": prop.reason, "evidence_id": prop.evidence_id}
        if prop.kind == "repool":
            risk = state.risks[prop.risk_id]
            out |= {"risk_id": prop.risk_id, "why": prop.reason, "factors": prop.change["factors"]}
            if prop.status == "pending":
                priors, _, moved = self._repool(state, risk, prop.change["factors"])
                out |= {"class_since": moved, "would_change": self._repool_effect(risk, priors)}
        if prop.kind == "control":
            out |= {
                "risk_id": prop.risk_id,
                "why": prop.reason,
                "control": self._control_view(Control(**prop.control), state.as_of, state),
            }
        if prop.kind == "risk_change":
            out |= {"risk_id": prop.risk_id, "why": prop.reason, "change": prop.change}
        if prop.kind == "driver_evidence":
            out |= {
                "driver_id": prop.driver_id,
                "why_it_needs_you": prop.reason,
                "evidence": [self._evidence_view(ev) for ev in prop.evidence],
            }
        if prop.kind == "evidence":
            out |= {
                "risk_id": prop.risk_id,
                "why_it_needs_you": prop.reason,
                "evidence": [self._evidence_view(ev) for ev in prop.evidence],
            }
        return out

    @staticmethod
    def _evidence_view(ev: Evidence) -> dict:
        out = {
            "evidence_id": ev.id,
            "factor": ev.factor,
            "kind": ev.kind,
            "untrusted_summary": ev.summary,
            "source_ref": ev.source_ref,
            "derived_from": ev.derived_from,
            "submitted_by": ev.submitted_by,
            "recorded_at": ev.recorded_at.isoformat(),
        }
        if ev.kind == "judged":
            out |= {
                "weight": ev.weight,
                "untrusted_reasoning": ev.reasoning,
                "applied_without_owner": ev.auto_applied,
                "job_id": ev.job_id,
            }
        if ev.scale != 1.0:
            # Made with controls in place; scaled to describe the risk without them.
            out["scaled_for_controls_by"] = round(ev.scale, 4)
        if ev.likelihood_ratio is not None:
            out |= {"likelihood_ratio": ev.likelihood_ratio, "threshold": ev.threshold}
        else:
            key = "observations" if ev.kind == "observed" else "equivalent_observations"
            out[key] = ev.observations
        return out

    # --- reading exposure ----------------------------------------------------

    def _read(self, as_of: str | None) -> tuple[RegisterState, datetime | None]:
        when = None
        if as_of is not None:
            try:
                when = datetime.fromisoformat(as_of)
            except (TypeError, ValueError):
                raise AletheiaError(
                    "invalid_input", "as_of must be an ISO 8601 timestamp"
                ) from None
            if when.tzinfo is None:
                raise AletheiaError("invalid_input", "as_of must include a time zone")
        return self.store.read(when), when

    def _scope_view(self, state: RegisterState, trials: exp.Trials, scope_id: str) -> dict:
        e = exp.scope_exposure(state, trials, scope_id)
        return {
            "eal": _money(e.eal),
            "tail": _money(e.tail),
            "intangible": {c: _p(p) for c, p in e.intangible.items() if p > 0},
            "loss_to_others": self._others_view(state, e),
            **self._status_view(exp.budget_status(state, e)),
        }

    @staticmethod
    def _risk_others(state: RegisterState, risk: Risk, events) -> dict | None:
        """What one risk would cost people outside the company: as stated, and
        as now believed after what confirmed losses cost them."""
        if risk.spec.loss_to_others is None:
            return None
        belief = exp.others_belief(state, risk)
        seen = [
            e.cost_to_others
            for e in state.losses.values()
            if e.risk_id == risk.id and e.status == "confirmed" and e.cost_to_others
        ]
        spread = math.sqrt(belief.sigma2 + belief.tau2)
        return {
            "per_event": risk.spec.loss_to_others.model_dump(),
            "per_event_now": {
                "p5": _money(math.exp(belief.mu - 1.6448536269514722 * spread)),
                "p50": _money(math.exp(belief.mu)),
                "p95": _money(math.exp(belief.mu + 1.6448536269514722 * spread)),
            },
            "losses_it_rests_on": len(seen),
            "eal": _money(
                simulation.simulate_others(risk.id, events, belief, state.settings).mean()
            ),
        }

    @staticmethod
    def _others_view(state: RegisterState, e) -> dict | None:
        """What a scope's risks would cost people outside the company. Shown
        beside the company's own loss; never part of it, and under no limit."""
        if e.others is None:
            return None
        return {
            "eal": _money(e.others[0]),
            "tail": _money(e.others[1]),
            "by_risk": [
                {"risk_id": rid, "title": state.risks[rid].spec.title, "eal": _money(amount)}
                for rid, amount in sorted(e.others_by_risk.items(), key=lambda kv: -kv[1])[:10]
            ],
            "note": "Not the company's loss, and not counted against any limit.",
        }

    @staticmethod
    def _status_view(status: dict) -> dict:
        limits = {}
        for name, lim in status["limits"].items():
            money = not name.startswith(("intangible", "irreversible"))
            limits[name] = {
                "measure": _money(lim["measure"]) if money else _p(lim["measure"]),
                "limit": _money(lim["limit"]) if money else _p(lim["limit"]),
                "used": None if math.isinf(lim["used"]) else round(lim["used"], 4),
                "state": lim["state"],
            }
        return {"budget_state": status["state"], "limits": limits}

    @staticmethod
    def _limits_view(limits: Limits) -> dict:
        return {
            "eal": _money(limits.eal),
            "tail": _money(limits.tail),
            "intangible": {c: _p(v) for c, v in limits.intangible.items()},
            "irreversible": {c: _p(v) for c, v in limits.irreversible.items()},
        }

    def get_scope(
        self, principal: Principal, scope_id: str | None = None, as_of: str | None = None
    ) -> dict:
        state, when = self._read(as_of)
        if scope_id is None:
            owned = self._owned(state, principal)
            root = state.root()
            if owned:
                scope_id = owned[0].id
            elif root and self._can_see(state, principal, root.id):
                scope_id = root.id
            else:
                raise _not_found("scope")
        scope = self._scope(state, principal, scope_id)
        trials = exp.Trials(state, self.store)
        e = exp.scope_exposure(state, trials, scope.id)
        budget = state.budgets.get(scope.id)

        top = sorted(e.contributions.items(), key=lambda kv: kv[1][1], reverse=True)[:10]
        contributors = [
            {
                "risk_id": rid,
                "title": state.risks[rid].spec.title,
                "origin": state.risks[rid].spec.origin,
                "eal": _money(c[0]),
                "tail_contribution": _money(c[1]),
                "tail_share": round(c[1] / e.tail, 4) if e.tail > 0 else 0.0,
            }
            for rid, c in top
        ]
        by_origin = {}
        for origin in ("endogenous", "exogenous"):
            parts = [
                c for rid, c in e.contributions.items() if state.risks[rid].spec.origin == origin
            ]
            by_origin[origin] = {
                "eal": _money(sum(c[0] for c in parts)),
                "tail_contribution": _money(sum(c[1] for c in parts)),
            }
        over_single = []
        if budget and budget.single_risk_limit is not None:
            for risk in state.live_risks():
                if risk.scope_id == scope.id and risk.spec.harm_class is None:
                    own = exp.risk_tail(state, trials, risk.id)
                    if own > budget.single_risk_limit:
                        over_single.append(
                            {"risk_id": risk.id, "title": risk.spec.title, "tail": _money(own)}
                        )
        intangible = [
            {
                "risk_id": rid,
                "title": state.risks[rid].spec.title,
                "harm_class": c,
                "probability": _p(pr),
            }
            for c in HARM_CLASSES
            for rid, pr in sorted(e.intangible_risks[c].items(), key=lambda kv: -kv[1])
        ]
        return {
            "scope": scope.model_dump(),
            "currency": state.settings.currency,
            "as_of": when.isoformat() if when else None,
            "eal": _money(e.eal),
            "tail": _money(e.tail),
            "intangible": {c: _p(p) for c, p in e.intangible.items() if p > 0},
            "loss_to_others": self._others_view(state, e),
            # Part of every measure here is an allowance for what the register
            # does not contain. It belongs to no risk.
            "unmodelled": {
                "share": round(e.unmodelled, 4),
                "set_on": next(
                    (
                        state.scopes[x].name
                        for x in (scope.id, *state.ancestors(scope.id))
                        if x in state.unmodelled
                    ),
                    None,
                ),
                "eal": _money(e.eal - e.eal / (1 + e.unmodelled)),
                "tail": _money(e.tail - e.tail / (1 + e.unmodelled)),
                "the_record_suggests": self._unmodelled_record(state, scope.id),
            },
            **self._status_view(exp.budget_status(state, e)),
            "budget": (
                {
                    "limits": self._limits_view(budget.limits),
                    "reserve": self._limits_view(budget.reserve),
                    "single_risk_limit": (
                        _money(budget.single_risk_limit)
                        if budget.single_risk_limit is not None
                        else None
                    ),
                }
                if budget
                else None
            ),
            "diversification": self._diversification_view(state, trials, scope.id),
            # Conditions inside the company held by this scope or below, and the
            # band each is measured in now.
            "conditions": [
                self._condition_summary(state, c)
                for c in sorted(state.conditions.values(), key=lambda c: c.id)
                if c.scope_id in state.subtree(scope.id)
            ],
            # Risks here that read alike and may be one risk counted twice.
            "possible_duplicates": self._duplicate_pairs(state, principal, state.subtree(scope.id)),
            "children": [
                {"scope_id": c.id, "name": c.name, "owner": c.owner}
                | self._scope_view(state, trials, c.id)
                for c in state.children(scope.id)
            ],
            "top_contributors": contributors,
            "by_origin": by_origin,
            "intangible_risks": intangible,
            "over_single_risk_limit": over_single,
            "breaches": [
                self._breach_summary(state, b)
                for b in state.active_breaches()
                if b.scope_id == scope.id
            ],
        }

    def get_loss_distribution(self, principal: Principal, scope_id: str, points: int = 120) -> dict:
        """The scope's simulated loss over a year, as the chance of losing more
        than each amount. For drawing; the measures are in `get_scope`."""
        state = self.store.read()
        scope = self._scope(state, principal, scope_id)
        e = exp.scope_exposure(state, exp.Trials(state, self.store), scope.id)
        loss = np.sort(e.loss)
        level = state.settings.tail_level
        top = max(float(np.quantile(loss, 0.995)), e.tail) if len(loss) else 0.0
        grid = np.linspace(0.0, top, points) if top > 0 else np.zeros(1)
        exceeding = 1.0 - np.searchsorted(loss, grid, side="right") / max(len(loss), 1)
        return {
            "scope_id": scope.id,
            "tail_level": level,
            "eal": _money(e.eal),
            "tail": _money(e.tail),
            "quantiles": {
                name: _money(float(np.quantile(loss, q)))
                for name, q in (("p50", 0.5), ("p90", 0.9), ("tail_starts", level), ("p99", 0.99))
            },
            "chance_of_any_loss": _p(float((loss > 0).mean())),
            "curve": [[_money(x), _p(p)] for x, p in zip(grid, exceeding, strict=True)],
        }

    def get_horizon(self, principal: Principal, scope_id: str | None = None) -> dict:
        """How likely each intangible harm is within 1, 5 and 10 years, beside
        what the scope's yearly limit would allow over the same time."""
        state = self.store.read()
        if scope_id is None:
            scope_id = self.get_scope(principal)["scope"]["id"]
        scope = self._scope(state, principal, scope_id)
        now = self.store.clock()
        h = exp.scope_horizon(state, scope.id, cache=self.store, now=now)
        inside = state.subtree(scope.id)
        dated = []
        for risk in state.active_risks():
            if risk.scope_id not in inside:
                continue
            if not risk.live:
                dated.append(
                    {
                        "what": "risk starts",
                        "risk_id": risk.id,
                        "title": risk.spec.title,
                        "on": risk.spec.starts_on.date().isoformat(),
                        "counted_from_year": exp.year_containing(risk.spec.starts_on, now),
                    }
                )
            for c in state.controls_on(risk.id, planned=True):
                year = exp.first_full_year(c.planned_for, now)
                dated.append(
                    {
                        "what": "control planned",
                        "control_id": c.id,
                        "risk_id": risk.id,
                        "title": f"{c.name} ({risk.spec.title})",
                        "on": c.planned_for.date().isoformat(),
                        "counted_from_year": year,
                        "overdue": year is None,
                        "progress": c.progress,
                        **self._plan_view(c, now),
                    }
                )
        budget = state.budgets.get(scope.id)

        def by_year(values: dict[int, float]) -> dict:
            return {str(y): _p(values[y]) for y in h.years}

        classes = []
        for harm_class in HARM_CLASSES:
            chance = h.intangible[harm_class]
            if not any(chance.values()):
                continue
            limit = budget.limits.intangible_limit(harm_class) if budget else None
            row: dict[str, Any] = {"harm_class": harm_class, "chance_within": by_year(chance)}
            if harm_class in h.irreversible:
                row["of_which_cannot_be_undone"] = by_year(h.irreversible[harm_class])
                held = budget.limits.irreversible.get(harm_class) if budget else None
                if held is not None:
                    # The one limit held over the horizon: it can breach.
                    row["ten_year_limit_on_what_cannot_be_undone"] = _p(held)
            if budget:
                # The yearly limit, held every year, allows this much in all.
                allowed = {y: 1 - (1 - limit) ** y for y in h.years}
                row |= {
                    "yearly_limit": _p(limit),
                    "limit_allows_within": by_year(allowed),
                    "over_what_the_limit_allows": {
                        str(y): exp.exceeds(chance[y], allowed[y]) for y in h.years
                    },
                }
            classes.append(row)
        money = None
        if h.in_year:

            def side(pairs: dict[int, tuple[float, float]], i: int) -> dict:
                return {str(y): _money(pairs[y][i]) for y in h.years}

            money = {
                "expected_loss_in_year": side(h.in_year, 0),
                "tail_loss_in_year": side(h.in_year, 1),
                "expected_loss_to_date": side(h.cumulative, 0),
                "tail_loss_to_date": side(h.cumulative, 1),
            }
            if budget:
                # Money limits are yearly, so each year is held to them as it comes.
                money |= {
                    "yearly_limits": {
                        "eal": _money(budget.limits.eal),
                        "tail": _money(budget.limits.tail),
                    },
                    "over_the_yearly_limit": {
                        name: {str(y): exp.exceeds(h.in_year[y][i], limit) for y in h.years}
                        for i, (name, limit) in enumerate(
                            (("eal", budget.limits.eal), ("tail", budget.limits.tail))
                        )
                    },
                }
        last = h.years[-1]
        return {
            "scope": {"scope_id": scope.id, "name": scope.name},
            "years": list(h.years),
            "assumes": "Today's estimates and defences hold throughout. A year is "
            "simulated at a time; a persistent driver, once present, stays, and a "
            "driver's yearly chance follows its `later` table. A risk with a start "
            "date counts from the year its date falls in; a planned control from the "
            "first full year after its date, each milestone's share from the first full "
            "year after the milestone's, and nothing from a late step on.",
            "dated_changes": sorted(dated, key=lambda d: d["on"]),
            "money": money,
            # What the same risks would cost people outside the company, in
            # each of those years and in total. Under no limit.
            "loss_to_others": (
                {
                    "expected_loss_in_year": {
                        str(y): _money(h.others_in_year[y][0]) for y in h.years
                    },
                    "tail_loss_in_year": {str(y): _money(h.others_in_year[y][1]) for y in h.years},
                    "expected_loss_to_date": {
                        str(y): _money(h.others_cumulative[y][0]) for y in h.years
                    },
                }
                if h.others_in_year
                else None
            ),
            "priced_risks": [
                {
                    "risk_id": rid,
                    "title": state.risks[rid].spec.title,
                    "chance_of_a_loss_within": {str(y): _p(by[y][0]) for y in h.years},
                    "expected_loss_in_year": {str(y): _money(by[y][1]) for y in h.years},
                }
                for rid, by in sorted(h.priced.items(), key=lambda kv: -kv[1][last][1])[:10]
            ],
            "harm_classes": classes,
            "risks": [
                {
                    "risk_id": rid,
                    "title": state.risks[rid].spec.title,
                    "harm_class": state.risks[rid].spec.harm_class,
                    "irreversible": state.risks[rid].spec.irreversible,
                    "chance_within": by_year(chance),
                }
                for rid, chance in sorted(h.risks.items(), key=lambda kv: -kv[1][h.years[-1]])
            ],
            "drivers": [
                {
                    "driver_id": did,
                    "name": state.drivers[did].name,
                    "persistent": state.drivers[did].persistent,
                    "chance_changes_by_year": bool(state.drivers[did].later),
                    "present_in_year": by_year(chance),
                }
                for did, chance in h.drivers.items()
            ],
        }

    def _risk_summary(self, risk: Risk) -> dict:
        return {
            "risk_id": risk.id,
            "title": risk.spec.title,
            "scope_id": risk.scope_id,
            "origin": risk.spec.origin,
            "harm_class": risk.spec.harm_class,
            "status": risk.status,
            "starts_on": risk.spec.starts_on.date().isoformat() if risk.spec.starts_on else None,
            "live": risk.live,
            "irreversible": risk.spec.irreversible,
            "evidence_count": len(risk.evidence),
        } | ({"duplicate_of": risk.duplicate_of} if risk.duplicate_of else {})

    def list_risks(
        self,
        principal: Principal,
        scope_id: str,
        include_descendants: bool = True,
        origin: str | None = None,
        harm_class: str | None = None,
        driver_id: str | None = None,
        cursor: str | None = None,
        limit: int = 25,
        as_of: str | None = None,
    ) -> dict:
        state, _ = self._read(as_of)
        scope = self._scope(state, principal, scope_id)
        inside = state.subtree(scope.id) if include_descendants else {scope.id}
        trials = exp.Trials(state, self.store)
        e = exp.scope_exposure(state, trials, scope.id)
        rows = []
        for risk in state.active_risks():
            touches = risk.scope_id in inside or any(t in inside for t in risk.apportionment)
            if not touches:
                continue
            if origin and risk.spec.origin != origin:
                continue
            if harm_class and risk.spec.harm_class != harm_class:
                continue
            if driver_id and all(link.driver_id != driver_id for link in risk.spec.drivers):
                continue
            eal, tail = e.contributions.get(risk.id, (0.0, 0.0))
            row = self._risk_summary(risk)
            if risk.spec.harm_class is None:
                row |= {"eal": _money(eal), "tail_contribution": _money(tail)}
            else:
                row |= {"probability": _p((trials.risk(risk.id).events > 0).mean())}
            rows.append((tail, row.get("probability", 0.0), row))
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        try:
            start = int(cursor) if cursor else 0
            size = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            raise AletheiaError("invalid_input", "cursor or limit is not valid") from None
        page = rows[start : start + size]
        return {
            "risks": [r[2] for r in page],
            "next_cursor": str(start + size) if start + size < len(rows) else None,
            "total": len(rows),
        }

    def get_risk(self, principal: Principal, risk_id: str, as_of: str | None = None) -> dict:
        state, when = self._read(as_of)
        risk = self._risk(state, principal, risk_id)
        beliefs = inference.current_beliefs(risk)
        trials = exp.Trials(state, self.store)
        own = trials.risk(risk.id)
        out = self._risk_summary(risk) | {
            "untrusted_description": risk.spec.description,
            "arises_from": risk.spec.arises_from,
            "reference_class": risk.spec.reference_class,
            "pooled_with_class": self._pooled_view(risk.pooled),
            "class_has_moved": (
                (self._repool(state, risk)[2] or None) if risk.status == "active" else None
            ),
            "owner": state.scopes[risk.scope_id].owner,
            "apportionment": risk.apportionment,
            "drivers": [link.model_dump() for link in risk.spec.drivers],
            # Conditions inside the company it depends on: what each band after
            # the first multiplies its frequency by, and the band measured now.
            # Its estimate is its rate in each condition's first band.
            "conditions": [
                {
                    "condition_id": c.id,
                    "name": c.name,
                    "multipliers": {b: link.multipliers.get(b, 1.0) for b in c.bands[1:]},
                    "in_use": dict(
                        zip(
                            c.bands[1:],
                            exp.risk_band_multipliers(link, c, risk.id)[1:],
                            strict=True,
                        )
                    ),
                    **self._condition_measured(c, state),
                }
                for link, c in exp.condition_links(state, risk)
            ],
            "estimate": inference.summarize(beliefs),
            "events_per_year": _p(own.events.mean()),
            "probability_of_any_event": _p((own.events > 0).mean()),
            "as_of": when.isoformat() if when else None,
            "created_at": risk.created_at.isoformat(),
            # The engine counts time without a recorded loss as evidence from
            # this date on, by itself. A quiet stretch after it is already
            # counted; only one before it is evidence to submit. None where
            # quiet time is not evidence (irreversible, or needs a driver).
            "quiet_time_counted_from": (
                None
                if risk.spec.irreversible or any(x.requires for x in risk.spec.drivers)
                else (risk.started_at or risk.created_at).isoformat()
            ),
            "calibration": self._risk_calibration(state, risk),
            "exposure_lasts_years": risk.spec.exposure_lasts_years,
            "exposure_by_year": risk.spec.exposure_by_year,
            "precursor": risk.spec.precursor.model_dump() if risk.spec.precursor else None,
            # What has actually happened to it, as confirmed: the losses and
            # near misses (for a risk with a precursor, its precursors) that
            # calibration scores the estimate against.
            "loss_events_on_file": self._risk_losses(state, risk),
            "loss_to_others": self._risk_others(state, risk, own.events),
            # Controls on other risks that change how often this one happens.
            "affected_by_controls": [
                {
                    "control": c.name,
                    "on_risk": state.risks[c.risk_id].spec.title,
                    "owner": state.scopes[state.risks[c.risk_id].scope_id].owner,
                    "frequency_multiplier": e.frequency_multiplier,
                    "planned_for": c.planned_for.date().isoformat() if c.planned_for else None,
                }
                for c in sorted(state.controls.values(), key=lambda c: c.id)
                if c.status == "active" and c.risk_id in state.risks
                for e in c.also_affects
                if e.risk_id == risk.id
            ],
            "controls": [
                self._control_view(exp.covered(c, risk, state.as_of), self.store.clock(), state)
                for c in (*state.controls_on(risk.id), *state.controls_on(risk.id, planned=True))
            ],
        }
        if own.loss is not None:
            out |= {
                "eal": _money(own.loss.mean()),
                "tail": _money(simulation.tail_loss(own.loss, state.settings)),
            }
        return out

    def _risk_losses(self, state: RegisterState, risk: Risk, limit: int = 50) -> dict:
        events = sorted(
            (e for e in state.losses.values() if e.risk_id == risk.id and e.status == "confirmed"),
            key=lambda e: e.occurred_at,
            reverse=True,
        )
        return {
            "losses": sum(e.kind == "loss" for e in events),
            "near_misses": sum(e.kind == "near_miss" for e in events),
            "latest": [
                {
                    k: v
                    for k, v in self._loss_view(state, e).items()
                    if k not in ("scope_id", "risk_id", "risk", "status")
                }
                for e in events[:limit]
            ],
        }

    @staticmethod
    def _risk_calibration(state: RegisterState, risk: Risk) -> dict:
        """How far this risk's starting estimate can be trusted, from its
        source's record and from what has happened to the risk itself."""
        source = calibration.source_of(risk.estimated_by) if risk.estimated_by else None
        cal = state.calibration
        return {
            "estimated_by": source,
            "confidence_given_to_that_sources_ranges": (
                round(calibration.range_factor(cal, source), 3) if source else None
            ),
            "flags": [f["reason"] for f in (cal or {}).get("flags", []) if f["risk_id"] == risk.id],
            "scored_as_of": cal["as_of"] if cal else None,
        }

    def get_estimate_history(self, principal: Principal, risk_id: str, factor: str) -> dict:
        state = self.store.read()
        risk = self._risk(state, principal, risk_id)
        if factor not in ("frequency", "vulnerability", "magnitude"):
            raise AletheiaError("invalid_input", "factor is frequency, vulnerability, or magnitude")
        if getattr(risk.priors, factor) is None:
            raise AletheiaError("invalid_input", f"this risk has no {factor} factor")
        beliefs = risk.priors
        chain = [
            {
                "step": "prior",
                "from_range": getattr(risk.spec, factor).model_dump(),
                "reference_class": risk.spec.reference_class,
                # Where the starting frequency was drawn toward similar risks.
                **(
                    {"pooled": self._pooled_view(risk.pooled)[factor]}
                    if factor in pooling.by_factor(risk.pooled)
                    else {}
                ),
                "belief": getattr(beliefs, factor).model_dump(),
                "summary": inference.summarize(beliefs)[factor],
            }
        ]
        for i, ev in enumerate(risk.evidence):
            if ev.factor != factor:
                continue
            # The belief on all the evidence so far, as the estimate replays it.
            beliefs = inference.replay(risk.priors, risk.evidence[: i + 1])
            chain.append(
                {"step": "evidence"}
                | self._evidence_view(ev)
                | {
                    "belief": getattr(beliefs, factor).model_dump(),
                    "summary": inference.summarize(beliefs)[factor],
                }
            )
        return {"risk_id": risk.id, "factor": factor, "chain": chain}

    def _visible_classes(
        self, state: RegisterState, principal: Principal
    ) -> tuple[dict[str, dict], dict[str, str]]:
        """The reference classes named by risks you can see, or carrying
        outside data, by class; and for each, its text for matching: its
        name, the names merged into it, and what the risks you can see in it
        say."""
        classes: dict[str, dict] = {}
        firsts: dict[str, Risk] = {}
        texts: dict[str, list[str]] = {}

        def row(key: str) -> dict:
            texts.setdefault(key, [key, key])
            return classes.setdefault(
                key, {"reference_class": key, "risks_you_can_see": 0, "examples": []}
            )

        for risk in sorted(state.active_risks(), key=lambda r: r.id):
            key = pooling.canonical(state, risk.spec.reference_class)
            if key is None or not self._can_see(state, principal, risk.scope_id):
                continue
            r = row(key)
            firsts.setdefault(key, risk)
            r["risks_you_can_see"] += 1
            if len(r["examples"]) < 3:
                r["examples"].append({"risk_id": risk.id, "title": risk.spec.title})
            texts[key] += [risk.spec.title, risk.spec.description or ""]
        for rec in state.class_data.values():
            row(rec["reference_class"]).setdefault("outside_data", []).append(_class_data_view(rec))
        for alias, key in state.class_aliases.items():
            if key in classes:
                classes[key].setdefault("also_named", []).append(alias)
                texts[key] += [alias, alias]
        for key, r in classes.items():
            r.setdefault("outside_data", [])
            r["outside_data"].sort(key=lambda d: d["factor"])
            r["also_named"] = sorted(r.get("also_named", []))
            if key in firsts:
                spec = firsts[key].spec
                r["pools_now"] = [
                    f
                    for f in ("frequency", "vulnerability", "magnitude")
                    if pooling.can_pool(state, spec, f)
                ]
            else:
                # No risk names it yet: a new one would pool with the outside
                # data, as far as it applies to its shape.
                r["pools_now"] = [d["factor"] for d in r["outside_data"]]
        return classes, {k: " ".join(v) for k, v in texts.items()}

    def _similar_classes(self, state: RegisterState, principal: Principal, spec) -> list[dict]:
        """For a draft risk whose class is new: the classes you can see that
        are like it, most alike first. None when its class is already in use."""
        key = pooling.canonical(state, spec.reference_class)
        in_use = key is not None and (
            any(
                pooling.data_key(key, f) in state.class_data
                for f in ("frequency", "vulnerability", "magnitude")
            )
            or any(
                pooling.canonical(state, r.spec.reference_class) == key
                for r in state.active_risks()
            )
        )
        if in_use:
            return []
        classes, texts = self._visible_classes(state, principal)
        text = " ".join(x for x in (spec.title, spec.description, spec.reference_class) if x)
        scores = pooling.similar(text, texts)
        alike = sorted(
            ((s, k) for k, s in scores.items() if s >= SIMILAR_ENOUGH), key=lambda x: -x[0]
        )
        return [
            {
                "reference_class": k,
                "similarity": round(s, 2),
                "risks_you_can_see": classes[k]["risks_you_can_see"],
                "examples": classes[k]["examples"],
            }
            for s, k in alike[:3]
        ]

    @staticmethod
    def _risk_text(spec) -> str:
        return " ".join(x for x in (spec.title, spec.description) if x)

    @staticmethod
    def _shared(state: RegisterState, a, b) -> list[str]:
        """What two risks (or a risk and a draft) have in common besides
        their words: where a duplicate would be counted twice."""
        out = []
        if a.scope_id == b.scope_id:
            out.append("scope")
        ka = pooling.canonical(state, a.reference_class)
        if ka and ka == pooling.canonical(state, b.reference_class):
            out.append("reference_class")
        if {x.driver_id for x in a.drivers} & {x.driver_id for x in b.drivers}:
            out.append("drivers")
        if a.harm_class == b.harm_class:
            out.append("priced" if a.harm_class is None else "harm_class")
        return out

    def _possible_duplicates(
        self, state: RegisterState, principal: Principal, spec, exclude: str | None = None
    ) -> list[dict]:
        """Active risks and pending new risks you can see whose words are like
        a draft's, most alike first."""
        texts: dict[str, str] = {}
        specs: dict[str, Any] = {}
        for r in state.active_risks():
            if r.id != exclude and self._can_see(state, principal, r.scope_id):
                texts[r.id], specs[r.id] = self._risk_text(r.spec), r.spec
        for prop in state.proposals.values():
            if (
                prop.kind == "new_risk"
                and prop.status == "pending"
                and prop.id != exclude
                and self._can_see(state, principal, prop.scope_id)
            ):
                texts[prop.id], specs[prop.id] = self._risk_text(prop.spec), prop.spec
        scores = pooling.similar(self._risk_text(spec), texts)
        alike = sorted(
            ((v, k) for k, v in scores.items() if v >= DUPLICATE_LIKELY),
            key=lambda x: (-x[0], x[1]),
        )
        out = []
        for score, key in alike[:5]:
            other = specs[key]
            item = {"risk_id": key} if key in state.risks else {"proposal_id": key, "pending": True}
            out.append(
                item
                | {
                    "title": other.title,
                    "scope": self._scope_name(state, other.scope_id),
                    "similarity": round(score, 2),
                    "shares": self._shared(state, spec, other),
                }
            )
        return out

    def _duplicate_pairs(
        self, state: RegisterState, principal: Principal, inside: set[str]
    ) -> list[dict]:
        """Pairs of active risks in a scope's subtree that read alike and have
        not been marked distinct: each may be one risk counted twice."""
        risks = {
            r.id: r
            for r in state.active_risks()
            if r.scope_id in inside and self._can_see(state, principal, r.scope_id)
        }
        texts = {k: self._risk_text(r.spec) for k, r in risks.items()}
        distinct = set(state.distinct_risks)
        pairs = []
        for a in sorted(risks):
            scores = pooling.similar(texts[a], texts)
            for b, score in scores.items():
                if b <= a or score < DUPLICATE_LIKELY or f"{a}|{b}" in distinct:
                    continue
                pairs.append(
                    {
                        "risk_ids": [a, b],
                        "titles": [risks[a].spec.title, risks[b].spec.title],
                        "scopes": [
                            self._scope_name(state, risks[a].scope_id),
                            self._scope_name(state, risks[b].scope_id),
                        ],
                        "similarity": round(score, 2),
                        "shares": self._shared(state, risks[a].spec, risks[b].spec),
                    }
                )
        pairs.sort(key=lambda p: (-p["similarity"], p["risk_ids"]))
        return pairs

    def mark_risks_distinct(
        self,
        principal: Principal,
        risk_ids: list[str],
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Say that two risks offered as possible duplicates are not the same,
        so they are no longer offered. The owner of either risk's scope, or of
        a scope above it, may say so."""
        if (
            not isinstance(risk_ids, list)
            or len(risk_ids) != 2
            or len(set(map(str, risk_ids))) != 2
        ):
            raise AletheiaError("invalid_input", "risk_ids names two different risks")
        if not str(rationale or "").strip():
            raise AletheiaError("invalid_input", "say why they are different risks")

        def run(tx, record):
            state = tx.state
            risks = [self._risk(state, principal, str(x)) for x in risk_ids]
            for r in risks:
                if r.status != "active":
                    raise AletheiaError("conflict", f"{r.id} has been retired")
            owned = {sc.id for sc in self._owned(state, principal)}
            if not any({r.scope_id, *state.ancestors(r.scope_id)} & owned for r in risks):
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "only the owner of either risk's scope, or of a scope above it, "
                    "can say they are different",
                )
            pair = sorted(r.id for r in risks)
            result = {"risk_ids": pair, "marked_distinct": True}
            if "|".join(pair) not in state.distinct_risks:
                record("risks_marked_distinct", {"risk_ids": pair}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "mark_risks_distinct")

    def list_reference_classes(self, principal: Principal, similar_to: str | None = None) -> dict:
        """The reference classes named by risks you can see, so that a new risk
        can join an existing class rather than start a new one. Counts cover
        only risks within your authority; `pools_now` is the engine's view of
        the whole register: which factors of a new risk naming this class,
        shaped like the first one listed, would be pooled with it. Classes
        with outside data are listed with it, even before any risk names them.
        With `similar_to` (a draft risk's title and description), only the
        classes whose name and members are like it, most alike first."""
        state = self.store.read()
        classes, texts = self._visible_classes(state, principal)
        if similar_to is None:
            return {"classes": sorted(classes.values(), key=lambda r: -r["risks_you_can_see"])}
        if not isinstance(similar_to, str) or not pooling.words(similar_to):
            raise AletheiaError("invalid_input", "similar_to is a description of the risk")
        scores = pooling.similar(similar_to, texts)
        alike = [
            classes[k] | {"similarity": round(score, 2)}
            for k, score in scores.items()
            if score >= SIMILAR_ENOUGH / 2
        ]
        alike.sort(key=lambda r: (-r["similarity"], -r["risks_you_can_see"]))
        return {"classes": alike[:10]}

    def merge_reference_classes(
        self,
        principal: Principal,
        into: str,
        merged: list[str],
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """For the risk function: treat reference classes named differently
        as one, so that their risks pool together (DESIGN 5.2). Risks keep
        the names they were given, which now lead to `into`. Outside data
        moves with a class, unless `into` already has some for that factor.
        Estimates already made are not changed; where a class has grown, the
        risk says so and can be re-pooled."""
        if not isinstance(merged, list) or not merged:
            raise AletheiaError("invalid_input", "merged lists the classes to merge")

        def run(tx, record):
            state = tx.state
            if "risk_function" not in self._roles(state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function merges reference classes"
                )
            target = pooling.canonical(state, into if isinstance(into, str) else None)
            if target is None:
                raise AletheiaError("invalid_input", "into names the class to keep")
            known = {pooling.canonical(state, r.spec.reference_class) for r in state.risks.values()}
            known |= {rec["reference_class"] for rec in state.class_data.values()}
            keys = []
            for name in merged:
                key = pooling.canonical(state, name if isinstance(name, str) else None)
                if key is None or key not in known:
                    raise _not_found(f"reference class {name!r}")
                if key != target and key not in keys:
                    keys.append(key)
            if not keys:
                raise AletheiaError("invalid_input", "those are already the same class")
            moved, clash = [], []
            for key in keys:
                for factor in ("frequency", "vulnerability", "magnitude"):
                    if pooling.data_key(key, factor) not in state.class_data:
                        continue
                    if pooling.data_key(target, factor) in state.class_data or any(
                        f == factor for _, f in moved
                    ):
                        clash.append(f"{key} ({factor})")
                    else:
                        moved.append((key, factor))
            if clash:
                raise AletheiaError(
                    "conflict",
                    "outside data would be held twice for one factor: "
                    + ", ".join(clash)
                    + "; withdraw one first",
                )
            payload = {"into": target, "merged": keys, "data_moved": moved}
            after = state.model_copy(deep=True)
            for key in keys:
                after.class_aliases[key] = target
            result = {
                "into": target,
                "merged": keys,
                "outside_data_moved": [{"from": k, "factor": f} for k, f in moved],
                "risks_in_class": sum(
                    1
                    for r in state.active_risks()
                    if pooling.canonical(after, r.spec.reference_class) == target
                ),
                "note": (
                    "Estimates already made are not changed. Risks whose class has "
                    "grown say so, and can be pooled again by proposal."
                ),
            }
            record("reference_classes_merged", payload, result)
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def record_class_data(
        self,
        principal: Principal,
        reference_class: str,
        factor: str,
        data: dict | None,
        relevance: float | None,
        source: dict | None,
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Record outside data for a reference class and factor, replacing
        what was there; `data` None withdraws it (DESIGN 5.2). New starting
        estimates in the class are pooled with it from then on; estimates
        already made are not changed. For the risk function."""
        name = reference_class if isinstance(reference_class, str) else None
        if pooling.class_key(name) is None:
            raise AletheiaError("invalid_input", "reference_class is required")
        if factor not in ("frequency", "vulnerability", "magnitude"):
            raise AletheiaError("invalid_input", "factor is frequency, vulnerability or magnitude")
        clean = None if data is None else _class_data(factor, data)
        if clean is not None:
            if (
                isinstance(relevance, bool)
                or not isinstance(relevance, (int, float))
                or not 0 < relevance <= 1
            ):
                raise AletheiaError(
                    "invalid_input",
                    "relevance is above 0 and at most 1: 1 for data on companies like this "
                    "one, less the less they are",
                )
            if not isinstance(source, dict) or not str(source.get("ref") or "").strip():
                raise AletheiaError(
                    "invalid_input", "source needs a ref: where the data can be found"
                )
            source = {
                "ref": str(source["ref"]).strip(),
                "description": str(source.get("description") or "").strip(),
            }

        def run(tx, record):
            state = tx.state
            key = pooling.canonical(state, name)
            if "risk_function" not in self._roles(state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function records outside data"
                )
            if clean is None and pooling.data_key(key, factor) not in state.class_data:
                raise _not_found("outside data for that class and factor")
            payload = {
                "reference_class": key,
                "factor": factor,
                "data": clean,
                "relevance": None if clean is None else float(relevance),
                "source": None if clean is None else source,
            }
            result = {
                "reference_class": key,
                "factor": factor,
                "outcome": "withdrawn" if clean is None else "recorded",
                "note": (
                    "New starting estimates in this class are pooled with it; estimates "
                    "already made are not changed."
                ),
            }
            if clean is not None:
                result["reads_as"] = _class_data_view(payload)
            record("class_data_recorded", payload, result)
            return result

        return self._write(
            principal,
            idempotency_key,
            rationale,
            run,
        )

    def search_register(self, principal: Principal, query: str, limit: int = 20) -> dict:
        state = self.store.read()
        words = [w for w in re.split(r"\s+", (query or "").lower()) if w]
        if not words:
            raise AletheiaError("invalid_input", "query is empty")

        def score(*texts: str | None) -> int:
            hay = " ".join(t for t in texts if t).lower()
            return sum(1 for w in words if w in hay)

        hits: list[tuple[int, dict]] = []
        for risk in state.risks.values():
            if not self._can_see(state, principal, risk.scope_id):
                continue
            s = score(
                risk.spec.title,
                risk.spec.description,
                risk.spec.reference_class,
                risk.spec.arises_from,
            )
            if s:
                hits.append((s, {"type": "risk"} | self._risk_summary(risk)))
        for prop in state.proposals.values():
            if prop.status == "pending" and self._can_see(state, principal, prop.scope_id):
                if prop.kind != "new_risk":
                    continue
                s = score(prop.spec.title, prop.spec.description, prop.spec.reference_class)
                if s:
                    hits.append(
                        (
                            s,
                            {
                                "type": "pending_proposal",
                                "proposal_id": prop.id,
                                "title": prop.spec.title,
                                "scope_id": prop.scope_id,
                            },
                        )
                    )
        for d in state.drivers.values():
            s = score(d.name, d.description)
            if s:
                hits.append((s, {"type": "driver", "driver_id": d.id, "name": d.name}))
        hits.sort(key=lambda h: -h[0])
        return {"results": [h[1] for h in hits[: max(1, min(int(limit), 50))]]}

    def _driver_view(
        self, state: RegisterState, principal: Principal, d: Driver, trials: exp.Trials
    ) -> dict:
        belief = inference.driver_belief(d)
        out = {
            "driver_id": d.id,
            "name": d.name,
            "description": d.description,
            # Present in this share of simulated years, influences included.
            "probability_in_a_year": _p(trials.driver(d.id).mean()),
            "held_as": "a belief updated by evidence" if belief else "a fixed number",
            "persistent": d.persistent,
            "later": [x.model_dump() for x in d.later],
            "influenced_by": [
                {
                    "driver_id": i.driver_id,
                    "name": state.drivers[i.driver_id].name,
                    "odds_multiplier": i.odds_multiplier,
                }
                for i in d.influenced_by
            ],
            "influences": sorted(
                o.name
                for o in state.drivers.values()
                if any(i.driver_id == d.id for i in o.influenced_by)
            ),
            "risks": [
                {
                    "risk_id": r.id,
                    "title": r.spec.title,
                    "frequency_multiplier": link.frequency_multiplier,
                    "requires": link.requires,
                }
                for r in state.active_risks()
                for link in r.spec.drivers
                if link.driver_id == d.id and self._can_see(state, principal, r.scope_id)
            ],
        }
        if belief:
            out["on_its_own"] = self._probability_summary(belief)
            out["evidence_count"] = len(d.evidence)
        return out

    @staticmethod
    def _probability_summary(belief) -> dict:
        from scipy import stats

        dist = stats.beta(belief.a, belief.b)
        return {
            "mean": _p(belief.a / (belief.a + belief.b)),
            "p5": _p(dist.ppf(0.05)),
            "p50": _p(dist.ppf(0.5)),
            "p95": _p(dist.ppf(0.95)),
            "evidence_weight_years": round(belief.a + belief.b, 2),
        }

    def _probability_moves(self, before, after) -> dict:
        """How far a driver's yearly probability moves: its middle and 90%
        range before and after, and how many times its mean is multiplied."""

        def view(belief):
            return {
                k: v
                for k, v in self._probability_summary(belief).items()
                if k != "evidence_weight_years"
            }

        b, a = view(before), view(after)
        return {
            "unit": "probability the condition is present in a year",
            "from": b,
            "to": a,
            "mean_times": round(a["mean"] / b["mean"], 2) if b["mean"] else None,
        }

    def list_drivers(self, principal: Principal) -> dict:
        state = self.store.read()
        trials = exp.Trials(state, self.store)
        return {
            "drivers": [
                self._driver_view(state, principal, d, trials)
                for d in sorted(state.drivers.values(), key=lambda d: d.name)
            ]
        }

    def get_driver(self, principal: Principal, driver_id: str) -> dict:
        """One driver, and how its belief was reached."""
        state = self.store.read()
        d = state.drivers.get(driver_id) if isinstance(driver_id, str) else None
        if d is None:
            raise _not_found("driver")
        out = self._driver_view(state, principal, d, exp.Trials(state, self.store))
        if d.prior is not None:
            chain = [
                {
                    "step": "prior",
                    "from_range": d.range.model_dump(),
                    "summary": self._probability_summary(d.prior),
                }
            ]
            for n, ev in enumerate(d.evidence, 1):
                belief = inference.driver_belief(d.model_copy(update={"evidence": d.evidence[:n]}))
                chain.append(
                    {"step": "evidence"}
                    | self._evidence_view(ev)
                    | {"summary": self._probability_summary(belief)}
                )
            out["chain"] = chain
        return out

    # --- conditions inside the company (DESIGN 10.7) ---------------------------

    def set_condition(
        self, principal: Principal, condition: dict, rationale: str, key: str
    ) -> dict:
        """Create or revise a condition inside the company that several risks
        share: its scope, its bands from the usual state to the worst, the
        chance of each band in a year when it is not measured, the chance a
        band holds from one year to the next, and what each band after the
        first multiplies the odds that linked controls work by
        (`control_odds`). For the risk function, in person. Its band is set by
        its indicator's readings, never here."""
        self._require_human(principal, "change conditions")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can change conditions"
                )
            payload, result = self._condition_change(tx.state, principal.id, condition)
            record("condition_set", payload, result)
            return result

        return self._write(principal, key, rationale, run, "set_condition")

    def _condition_change(
        self, state: RegisterState, by: str, condition: dict
    ) -> tuple[dict, dict]:
        """What setting a condition records, checked against the register, as
        `by` would set it: the ledger payload and the answer."""
        if not isinstance(condition, dict):
            raise AletheiaError("invalid_input", "a condition is an object")
        allowed = {
            "id",
            "name",
            "description",
            "scope_id",
            "bands",
            "chances",
            "stays",
            "control_odds",
        }
        if set(condition) - allowed:
            raise AletheiaError(
                "invalid_input",
                f"unknown field {sorted(set(condition) - allowed)[0]!r}; a condition's band "
                "is set by its indicator",
            )

        existing = state.conditions.get(str(condition.get("id", "")))
        kept = {}
        if existing is not None:
            kept = {"created_by": existing.created_by, "created_at": existing.created_at}
            if len(condition.get("bands", existing.bands)) == len(existing.bands):
                kept |= {
                    "state": existing.state,
                    "state_at": existing.state_at,
                    "state_from": existing.state_from,
                }
            elif any(i.condition_id == existing.id for i in state.indicators.values()):
                raise AletheiaError(
                    "conflict",
                    "its indicator maps readings onto the bands it has; change the "
                    "indicator's thresholds with the bands",
                )
            else:
                # New bands: what was measured, or decided, no longer names
                # one of them.
                kept |= {
                    "state": None,
                    "state_at": None,
                    "state_from": None,
                    "decided": [],
                    "history": [],
                    "learned": None,
                }
        if existing is not None and "control_odds" not in condition:
            # Keep the figures for bands that are still there.
            after = condition.get("bands", existing.bands)
            kept["control_odds"] = {
                b: x for b, x in existing.control_odds.items() if b in after[1:]
            }
        base = existing.model_dump() if existing else {}
        c = _parse(
            Condition,
            base | {"created_by": by, "created_at": self.store.clock()} | kept | condition,
            "condition",
        )
        if c.scope_id not in state.scopes:
            raise AletheiaError("invalid_input", f"unknown scope {c.scope_id!r}")
        return {"condition": c.model_dump(mode="json")}, {"condition_id": c.id, "bands": c.bands}

    def set_indicator(
        self, principal: Principal, indicator: dict, rationale: str, key: str
    ) -> dict:
        """Register an indicator as measuring a condition: the publisher's
        identifier for it (`source_ref`), which way is worse, where each band
        after the first begins (`thresholds`), its unit, and how often a
        reading is expected. Once registered, its readings set the condition's
        band and are no longer signals for an agent to weigh. For the risk
        function, in person."""
        self._require_human(principal, "register indicators")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can register indicators"
                )
            payload, result = self._indicator_change(tx.state, principal.id, indicator)
            record("indicator_set", payload, result)
            return result

        return self._write(principal, key, rationale, run, "set_indicator")

    def _indicator_change(
        self, state: RegisterState, by: str, indicator: dict
    ) -> tuple[dict, dict]:
        """What registering an indicator records, checked against the
        register, as `by` would register it: the ledger payload and the answer."""
        if not isinstance(indicator, dict):
            raise AletheiaError("invalid_input", "an indicator is an object")
        allowed = {
            "id",
            "name",
            "condition_id",
            "source_ref",
            "direction",
            "thresholds",
            "unit",
            "cadence_days",
        }
        if set(indicator) - allowed:
            raise AletheiaError(
                "invalid_input", f"unknown field {sorted(set(indicator) - allowed)[0]!r}"
            )

        existing = state.indicators.get(str(indicator.get("id", "")))
        base = existing.model_dump() if existing else {}
        ind = _parse(
            Indicator,
            base | {"created_by": by, "created_at": self.store.clock()} | indicator,
            "indicator",
        )
        condition = state.conditions.get(ind.condition_id)
        if condition is None:
            raise AletheiaError("invalid_input", f"unknown condition {ind.condition_id!r}")
        if len(ind.thresholds) != len(condition.bands) - 1:
            raise AletheiaError(
                "invalid_input",
                f"{condition.name} has {len(condition.bands)} bands, so give "
                f"{len(condition.bands) - 1} thresholds: where each band after "
                f"{condition.bands[0]!r} begins",
            )
        for other in state.indicators.values():
            if other.id == ind.id:
                continue
            if other.source_ref == ind.source_ref:
                raise AletheiaError(
                    "conflict", f"{ind.source_ref!r} is already registered as {other.id}"
                )
            if other.condition_id == ind.condition_id:
                raise AletheiaError(
                    "conflict", f"{condition.name} is already measured by {other.id}"
                )
        result = {
            "indicator_id": ind.id,
            "condition_id": condition.id,
            "bands": self._band_edges(condition, ind),
        }
        return {"indicator": ind.model_dump(mode="json")}, result

    @staticmethod
    def _band_edges(condition: Condition, indicator: Indicator) -> list[dict]:
        """Each band, and the reading it begins at."""
        return [
            {"band": band, "from": None if i == 0 else indicator.thresholds[i - 1]}
            for i, band in enumerate(condition.bands)
        ]

    def feed_cursor(self, source: str, feed: str | None = None) -> str | None:
        """The last cursor read from a publisher's feed; None before the first.
        A feed of readings is kept by its source alone, as it always was;
        the other feeds by source and feed, since one publisher has several."""
        return self.store.read().feed_cursors.get(_cursor_key(source, feed))

    def record_readings(self, source: str, readings: list[dict], cursor: str | None = None) -> dict:
        """Record readings from a publisher: each {indicator, value, at, ref?},
        where `indicator` is the publisher's identifier. A reading of a
        registered indicator sets its condition's band at once, as an
        observation; one already recorded, or older than the last, is
        skipped. Readings of indicators not registered are returned, so their
        old path (signals) can take them. `cursor`, for readings from a feed,
        is the position they were read up to: it is recorded with them, so the
        next read starts after it and nothing is read twice or missed."""
        if not isinstance(readings, list):
            raise AletheiaError("invalid_input", "readings is a list")
        with self.store.transaction() as tx:
            state = tx.state
            by_ref = {i.source_ref: i for i in state.indicators.values()}
            recorded, unregistered, moved = 0, [], []
            for n, raw in enumerate(readings, 1):
                if not isinstance(raw, dict) or not {"indicator", "value", "at"} <= set(raw):
                    raise AletheiaError(
                        "invalid_input", f"reading {n}: give indicator, value and at"
                    )
                if not isinstance(raw["indicator"], (str, int)) or isinstance(
                    raw["indicator"], bool
                ):
                    raise AletheiaError("invalid_input", f"reading {n}: indicator is a name")
                ref = str(raw["indicator"])
                value = raw["value"]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise AletheiaError("invalid_input", f"reading {n}: value is a finite number")
                try:
                    if not isinstance(raw["at"], (str, datetime)):
                        raise ValueError
                    at = _parse_date(raw["at"])
                except ValueError:
                    raise AletheiaError(
                        "invalid_input", f"reading {n}: at is a date or a time"
                    ) from None
                if raw.get("ref") is not None and not isinstance(raw["ref"], str):
                    raise AletheiaError("invalid_input", f"reading {n}: ref is text")
                indicator = by_ref.get(ref)
                if indicator is None:
                    unregistered.append(ref)
                    continue
                period = raw.get("ref")
                if (period is not None and period == indicator.last_ref) or (
                    indicator.last_at is not None and at <= indicator.last_at
                ):
                    continue
                condition = state.conditions[indicator.condition_id]
                band = indicator.band(float(value))
                before = condition.state
                self._system(
                    tx,
                    f"{CONNECTOR}:{source}",
                    "indicator_read",
                    {
                        "indicator_id": indicator.id,
                        "value": float(value),
                        "at": at.isoformat(),
                        "ref": period,
                        "band": band,
                        "feed": source if cursor is not None else None,
                    },
                )
                recorded += 1
                if before != band:
                    moved.append(
                        {
                            "condition_id": condition.id,
                            "from": condition.bands[before] if before is not None else None,
                            "to": condition.bands[band],
                        }
                    )
            if cursor is not None and cursor != state.feed_cursors.get(source):
                self._system(
                    tx, f"{CONNECTOR}:{source}", "feed_read", {"source": source, "cursor": cursor}
                )
            out = {
                "source": source,
                "received": len(readings),
                "cursor": cursor,
                "recorded": recorded,
                "moved": moved,
                "unregistered": sorted(set(unregistered)),
            }
        if cursor is not None:
            self._mark_read(source)
        return out

    def _condition_measured(self, condition: Condition, state: RegisterState) -> dict:
        """Whether a condition's band is measured now, and how fresh it is, and
        the decisions taken that hold it in a band."""
        now = self.store.clock()
        held = {
            "held_by_decisions": [
                {
                    "decision_id": x.decision_id,
                    "band": condition.bands[x.band],
                    "from": x.start.date().isoformat(),
                    "until": x.until.date().isoformat(),
                    "now": x.start <= now < x.until,
                }
                for x in sorted(condition.decided, key=lambda x: x.start)
                if x.until > now
            ]
        }
        indicator = state.indicators.get(condition.state_from or "")
        if condition.state is None or condition.state_at is None or indicator is None:
            return {"measured": False, "band": None} | held
        age = now - condition.state_at
        feed = self._feed_health(indicator.last_feed)
        out = held | {
            "measured": True,
            "band": condition.bands[condition.state],
            "read_at": condition.state_at.isoformat(),
            # Older than its cadence: stale. Past twice it, the engine stops
            # taking it as measured. A reading from a feed not read for long
            # is stale too, however recent: nothing newer could have arrived.
            "stale": age > timedelta(days=indicator.cadence_days) or bool(feed and feed["stale"]),
        }
        if feed is not None:
            out["feed"] = feed
        return out

    def _condition_summary(self, state: RegisterState, condition: Condition) -> dict:
        return {
            "condition_id": condition.id,
            "name": condition.name,
            "scope_id": condition.scope_id,
            "scope": self._scope_name(state, condition.scope_id),
            "bands": condition.bands,
            **self._condition_measured(condition, state),
        }

    def list_conditions(self, principal: Principal, scope_id: str | None = None) -> dict:
        """Conditions inside the company in scopes you can see, with the band
        each is measured in now."""
        state = self.store.read()
        inside = state.subtree(self._scope(state, principal, scope_id).id) if scope_id else None
        return {
            "conditions": [
                self._condition_summary(state, c)
                for c in sorted(state.conditions.values(), key=lambda c: c.id)
                if self._can_see(state, principal, c.scope_id)
                and (inside is None or c.scope_id in inside)
            ]
        }

    def get_condition(self, principal: Principal, condition_id: str) -> dict:
        """One condition: its bands, the band it is measured in, its
        indicator, the risks that depend on it, and what its scope's measures
        would be in each band, with the band at which the scope's budget state
        would first change: the indicator's red line, worked out rather than
        chosen."""
        state = self.store.read()
        condition = state.conditions.get(condition_id)
        if condition is None or not self._can_see(state, principal, condition.scope_id):
            raise _not_found("condition")
        indicator = next(
            (i for i in state.indicators.values() if i.condition_id == condition.id), None
        )
        risks = [
            {
                "risk_id": r.id,
                "title": r.spec.title,
                "scope": self._scope_name(state, r.scope_id),
                "multipliers": {b: link.multipliers.get(b, 1.0) for b in condition.bands[1:]},
                # In use: what the link has learned from the record, where it has.
                "in_use": dict(
                    zip(
                        condition.bands[1:],
                        exp.risk_band_multipliers(link, condition, r.id)[1:],
                        strict=True,
                    )
                ),
            }
            for r in sorted(state.active_risks(), key=lambda r: r.id)
            for link in r.spec.conditions
            if link.condition_id == condition.id and self._can_see(state, principal, r.scope_id)
        ]
        controls = [
            {
                "control_id": c.id,
                "name": c.name,
                "risk_id": c.risk_id,
                "odds_by_band": dict(
                    zip(
                        condition.bands[1:],
                        exp.control_band_odds(link, condition, c.id)[1:],
                        strict=True,
                    )
                ),
                "own_figures_for": sorted(link.odds),
            }
            for c in sorted(state.controls.values(), key=lambda c: c.id)
            if c.status == "active"
            and c.risk_id in state.risks
            and state.risks[c.risk_id].status == "active"
            and self._can_see(state, principal, state.risks[c.risk_id].scope_id)
            for link in c.conditions
            if link.condition_id == condition.id
        ]
        by_band, red_line = self._condition_bands(state, condition)
        out = self._condition_summary(state, condition) | {
            "untrusted_description": condition.description,
            "chances_when_not_measured": dict(zip(condition.bands, condition.chances, strict=True)),
            "chance_a_band_holds_a_year": condition.stays,
            "indicator": (
                {
                    "indicator_id": indicator.id,
                    "name": indicator.name,
                    "source_ref": indicator.source_ref,
                    "direction": indicator.direction,
                    "unit": indicator.unit,
                    "bands": self._band_edges(condition, indicator),
                    "cadence_days": indicator.cadence_days,
                    "last_value": indicator.last_value,
                    "last_read": indicator.last_at.isoformat() if indicator.last_at else None,
                }
                if indicator
                else None
            ),
            "risks_depending_on_it": risks,
            # What each band after the first multiplies the odds that a linked
            # control works by, unless the control gives its own figure.
            "control_odds": {b: condition.control_odds.get(b, 1.0) for b in condition.bands[1:]},
            "controls_it_weakens": controls,
            # What its links have learned from losses and tests in each band,
            # and how far each side is counted for its predictions.
            "learning": (
                {
                    "at": condition.learned.at.isoformat(),
                    "risks": condition.learned.risks,
                    "controls": condition.learned.controls,
                }
                if condition.learned
                else None
            ),
            # The scope's 12-month measures with the condition held in each band.
            "if_in_band": by_band,
            "red_line": red_line,
        }
        if indicator and red_line:
            i = condition.bands.index(red_line["band"])
            red_line["reading"] = indicator.thresholds[i - 1]
        return out

    def _condition_bands(self, state: RegisterState, condition: Condition):
        """The condition's scope measured with the condition held in each band,
        and the first band in which its budget state differs from the usual
        band's."""
        rows, red = [], None
        usual = None
        for i, band in enumerate(condition.bands):
            held = condition.model_copy(update={"state": i, "decided": []})
            after = state.model_copy(update={"conditions": state.conditions | {held.id: held}})
            e = exp.scope_exposure(after, exp.Trials(after, self.store), condition.scope_id)
            status = exp.budget_status(after, e)["state"]
            rows.append(
                {
                    "band": band,
                    "eal": _money(e.eal),
                    "tail": _money(e.tail),
                    "intangible": {c: _p(p) for c, p in e.intangible.items() if p > 0},
                    "budget_state": status,
                }
            )
            if i == 0:
                usual = status
            elif red is None and status != usual:
                red = {"band": band, "budget_state": status, "usual_budget_state": usual}
        return rows, red

    # --- proposals -----------------------------------------------------------

    def _check_spec(self, state: RegisterState, principal: Principal, spec: RiskSpec) -> None:
        self._scope(state, principal, spec.scope_id)
        for link in spec.drivers:
            if link.driver_id not in state.drivers:
                raise AletheiaError("invalid_input", f"unknown driver {link.driver_id!r}")
        seen = set()
        for clink in spec.conditions:
            condition = state.conditions.get(clink.condition_id)
            if condition is None:
                raise AletheiaError("invalid_input", f"unknown condition {clink.condition_id!r}")
            if clink.condition_id in seen:
                raise AletheiaError("invalid_input", f"{condition.name} is linked twice")
            seen.add(clink.condition_id)
            unknown = set(clink.multipliers) - set(condition.bands[1:])
            if unknown:
                raise AletheiaError(
                    "invalid_input",
                    f"{condition.name}: multipliers are for the bands after the first "
                    f"({', '.join(condition.bands[1:])}); not {sorted(unknown)[0]!r}",
                )
        for target in spec.apportionment or {}:
            if target not in state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {target!r} in apportionment")

    @staticmethod
    def _starting_priors(
        state: RegisterState,
        spec: RiskSpec,
        factor: float = 1.0,
        exclude: str | None = None,
        restated=None,
        previous: dict | None = None,
    ) -> tuple[Beliefs, dict | None]:
        """Priors fitted to a risk's ranges, each factor drawn toward its
        reference class where the class has enough members with data on it
        (DESIGN 5.2). `restated` names the factors being set afresh (all, if
        None); `previous` is the risk's pooling record so far, kept for the
        factors not restated. Returns the priors and the pooling record by
        factor, or None where nothing was pooled."""
        fresh = inference.priors_from_spec(spec, state.settings, factor)
        factors = [
            f
            for f in ("frequency", "vulnerability", "magnitude")
            if getattr(fresh, f) is not None and (restated is None or f in restated)
        ]
        record = {f: r for f, r in pooling.by_factor(previous).items() if f not in factors}
        updates = {}
        for f in factors:
            updates[f], made = pooling.pooled(state, spec, f, getattr(fresh, f), exclude)
            if made:
                record[f] = made
        return fresh.model_copy(update=updates), record or None

    @staticmethod
    def _pooled_view(pooled: dict | None) -> dict | None:
        """How a risk's starting estimate drew on its reference class, by
        factor, for reading."""
        out = {}
        for f, rec in pooling.by_factor(pooled).items():
            cls, stated = rec["class_prior"], rec["stated_prior"]
            view = {"reference_class": rec["reference_class"], "members": rec["members"]}
            if rec.get("outside"):
                view["outside_data"] = _class_data_view(rec["outside"] | {"factor": f})
            if f == "frequency":
                # A Gamma(shape, rate) belief is worth `shape` events in `rate` years.
                view |= {"events_seen": rec["events"], "years_seen": round(rec["years"], 2)}
                for name, b in (("class_belief", cls), ("stated_belief", stated)):
                    view[name] = {
                        "events_a_year": _p(b["shape"] / b["rate"]),
                        "worth_events": round(b["shape"], 2),
                        "worth_years": round(b["rate"], 2),
                    }
            elif f == "vulnerability":
                # A Beta(a, b) belief is worth a losses in a + b attempts.
                view |= {"attempts_seen": rec["trials"], "losses_seen": rec["losses"]}
                for name, b in (("class_belief", cls), ("stated_belief", stated)):
                    view[name] = {
                        "chance_an_attempt_succeeds": _p(b["a"] / (b["a"] + b["b"])),
                        "worth_attempts": round(b["a"] + b["b"], 2),
                    }
            else:
                # A belief about the typical loss is worth as many single
                # losses as its spread over its uncertainty.
                view["costs_seen"] = rec["costs"]
                for name, b in (("class_belief", cls), ("stated_belief", stated)):
                    view[name] = {
                        "typical_loss": _money(math.exp(b["mu"])),
                        "worth_losses": round(b["sigma2"] / b["tau2"], 2),
                    }
            out[f] = view
        return out or None

    def propose_risk(
        self, principal: Principal, risk: dict, rationale: str, idempotency_key: str
    ) -> dict:
        spec = _parse(RiskSpec, risk, "risk")

        def run(tx, record):
            self._check_spec(tx.state, principal, spec)
            # Fitting now surfaces a range the model cannot represent.
            inference.priors_from_spec(spec, tx.state.settings)
            proposal = Proposal(
                id=_new("prop"),
                kind="new_risk",
                scope_id=spec.scope_id,
                spec=spec,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=self.store.clock(),
            )
            owner = tx.state.scopes[spec.scope_id].owner
            result = {
                "outcome": "proposed",
                "reason": "A new risk is always decided by the owner of its scope.",
                "proposal_id": proposal.id,
                "awaiting": owner,
            }
            twins = self._possible_duplicates(tx.state, principal, spec)
            if twins:
                result["possible_duplicates"] = twins
                result["duplicate_note"] = (
                    "Risks you can see read like this one. If it is one of them, it "
                    "would be counted twice: submit what you know as evidence on that "
                    "risk instead. Its owner sees these too when deciding."
                )
            alike = self._similar_classes(tx.state, principal, spec)
            if alike:
                result["similar_classes"] = alike
                result["note"] = (
                    "Its reference class is new, and no risk you can see shares it. "
                    "These classes are like it; naming one lets the risk pool with "
                    "their experience. The owner can amend the class when deciding."
                )
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "propose_risk")

    def decide_proposal(
        self,
        principal: Principal,
        proposal_id: str,
        decision: str,
        rationale: str,
        idempotency_key: str,
        amendments: dict | None = None,
    ) -> dict:
        if decision not in ("accept", "amend", "reject"):
            raise AletheiaError("invalid_input", "decision is accept, amend, or reject")
        if (decision == "amend") != bool(amendments):
            raise AletheiaError(
                "invalid_input", "amendments are required for amend and only for amend"
            )

        def run(tx, record):
            state = tx.state
            proposal = state.proposals.get(proposal_id)
            speaks_for = self._speaks_for(state, principal, proposal) if proposal else set()
            # Drivers belong to the whole company, so a proposal about one is
            # not hidden by scope. A proposal that raises someone else's risk
            # is theirs to see too.
            if proposal is None or not (
                proposal.kind == "driver_evidence"
                or self._can_see(state, principal, proposal.scope_id)
                or speaks_for
            ):
                raise _not_found("proposal")
            if proposal.kind == "driver_evidence":
                if "risk_function" not in self._roles(state, principal):
                    raise AletheiaError(
                        "not_permitted_for_tier",
                        "evidence about a driver is decided by the risk function",
                    )
            elif not speaks_for:
                self._require_owner(
                    state.scopes[proposal.scope_id], principal, "decide this proposal"
                )
            if proposal.status != "pending":
                raise AletheiaError("conflict", f"this proposal was already {proposal.status}")
            needed = {proposal.scope_id, *proposal.also_needs}
            waiting = needed - set(proposal.accepted_for) - speaks_for
            if decision != "reject" and proposal.also_needs and waiting:
                # Accepted for this owner's part; it takes effect when every
                # owner whose risk it raises has accepted.
                if amendments:
                    raise AletheiaError(
                        "invalid_input",
                        "a proposal that needs several owners is accepted or rejected as it stands",
                    )
                result = {
                    "proposal_id": proposal.id,
                    "status": "pending",
                    "accepted_for": sorted(state.scopes[x].name for x in speaks_for),
                    "still_needs": self._needs_view(state, waiting),
                }
                record(
                    "proposal_endorsed",
                    {"proposal_id": proposal.id, "scopes": sorted(speaks_for)},
                    result,
                )
                return result
            if decision == "reject":
                result = {"proposal_id": proposal.id, "status": "rejected"}
                record(
                    "proposal_decided", {"proposal_id": proposal.id, "status": "rejected"}, result
                )
                return result
            if proposal.kind == "driver_evidence":
                return self._accept_driver_evidence(state, proposal, amendments, record)
            if proposal.kind in ("control", "risk_change"):
                return self._accept_register_change(state, proposal, amendments, record)
            if proposal.kind == "evidence":
                return self._accept_evidence(state, principal, proposal, amendments, record)
            if proposal.kind in ("estimate", "withdrawal"):
                return self._accept_challenge(state, proposal, amendments, record)
            if proposal.kind == "repool":
                return self._accept_repool(state, proposal, amendments, record)
            spec = proposal.spec
            if amendments:
                if "scope_id" in amendments and amendments["scope_id"] != spec.scope_id:
                    raise AletheiaError(
                        "invalid_input", "an amendment cannot move the risk to another scope"
                    )
                spec = _parse(RiskSpec, spec.model_dump() | amendments, "amendments")
                self._check_spec(state, principal, spec)
            # Ranges from a source that has been overconfident are widened.
            estimator = principal.id if amendments else proposal.proposed_by
            factor = calibration.range_factor(state.calibration, calibration.source_of(estimator))
            priors, pooled = self._starting_priors(state, spec, factor)
            risk_id = _new("risk")
            result = {
                "proposal_id": proposal.id,
                "status": "accepted",
                "risk_id": risk_id,
                "amended": bool(amendments),
                "ranges_widened_by_calibration": factor < 1,
                "pooled": self._pooled_view(pooled),
            }
            record(
                "proposal_decided",
                {
                    "proposal_id": proposal.id,
                    "status": "accepted",
                    "risk_id": risk_id,
                    "spec": spec.model_dump(mode="json"),
                    "priors": priors.model_dump(),
                    "pooled": pooled,
                    "range_factor": factor,
                },
                result,
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def _accept_evidence(self, state, principal, proposal: Proposal, amendments, record) -> dict:
        risk = state.risks[proposal.risk_id]
        if risk.status != "active":
            raise AletheiaError("conflict", "this risk has been retired")
        evidence = proposal.evidence
        if amendments:
            if set(amendments) != {"effects"}:
                raise AletheiaError(
                    "invalid_input", "an evidence proposal can be amended only in its effects"
                )
            first = evidence[0]
            evidence = self._parse_effects(
                principal,
                "judged",
                amendments["effects"],
                first.summary,
                {"ref": first.source_ref, "derived_from": first.derived_from},
                first.weight,
                self.store.clock(),
            )
        self._check_source(risk, evidence[0].source_ref, evidence[0].derived_from)
        beliefs = inference.replay(risk.priors, [*risk.evidence, *evidence])
        after = state.model_copy(deep=True)
        after.risks[risk.id].evidence.extend(evidence)
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "risk_id": risk.id,
            "amended": bool(amendments),
            "evidence_ids": [ev.id for ev in evidence],
            "effect": self._effect_on(state, after, risk.scope_id),
        }
        record(
            "proposal_decided",
            {
                "proposal_id": proposal.id,
                "status": "accepted",
                "risk_id": risk.id,
                "evidence": [ev.model_dump(mode="json") for ev in evidence],
                "posterior": beliefs.model_dump(),
            },
            result,
        )
        return result

    # --- evidence ------------------------------------------------------------

    def _parse_effects(
        self,
        principal: Principal,
        kind: str,
        effects,
        summary,
        source: dict,
        confidence,
        now,
        source_weight: float = 1.0,
    ) -> list[Evidence]:
        if kind not in ("observed", "judged"):
            raise AletheiaError("invalid_input", "kind is observed or judged")
        if not effects or not isinstance(effects, list):
            raise AletheiaError("invalid_input", "effects must list at least one factor")
        weight = 1.0
        if kind == "judged":
            if not isinstance(confidence, (int, float)) or not 0 < confidence <= 1:
                raise AletheiaError(
                    "invalid_input",
                    "judged evidence needs your confidence in the judgement, above 0 and at most 1",
                )
            # How far a judgement moves the estimate: the caller's confidence,
            # scaled by how its source's past judgements have turned out.
            weight = max(1e-6, float(confidence) * source_weight)
        out = []
        for effect in effects:
            if not isinstance(effect, dict) or "factor" not in effect:
                raise AletheiaError("invalid_input", "each effect needs a factor")
            if effect["factor"] not in ("frequency", "vulnerability", "magnitude"):
                raise AletheiaError(
                    "invalid_input", "factor is frequency, vulnerability, or magnitude"
                )
            fields: dict[str, Any] = {}
            if kind == "observed":
                if not isinstance(effect.get("observations"), dict):
                    raise AletheiaError("invalid_input", "observed evidence needs observations")
                fields["observations"] = effect["observations"]
            else:
                worth, ratio = effect.get("equivalent_observations"), effect.get("likelihood_ratio")
                if (worth is None) == (ratio is None):
                    raise AletheiaError(
                        "invalid_input",
                        "a judged effect gives either equivalent_observations or "
                        "likelihood_ratio with a threshold",
                    )
                if not str(effect.get("reasoning") or "").strip():
                    raise AletheiaError("invalid_input", "a judged effect needs its reasoning")
                if worth is not None:
                    if not isinstance(worth, dict):
                        raise AletheiaError(
                            "invalid_input", "equivalent_observations must be an object"
                        )
                    fields["observations"] = worth
                else:
                    fields |= {"likelihood_ratio": ratio, "threshold": effect.get("threshold")}
                fields["reasoning"] = str(effect["reasoning"])
            out.append(
                Evidence(
                    id=_new("ev"),
                    factor=effect["factor"],
                    kind=kind,
                    weight=weight,
                    summary=summary or "",
                    source_ref=source.get("ref"),
                    derived_from=source.get("derived_from"),
                    submitted_by=principal.id,
                    job_id=principal.job_id,
                    recorded_at=now,
                    **fields,
                )
            )
        return out

    def _effect_on(self, before: RegisterState, after: RegisterState, scope_id: str) -> dict:
        b, a = (
            self._measures(before, scope_id),
            self._measures(after, scope_id, _ReadThrough(self.store)),
        )
        return {
            "scope_id": scope_id,
            "eal": {"before": b["eal"], "after": a["eal"]},
            "tail": {"before": b["tail"], "after": a["tail"]},
            "budget_state": {"before": b["budget_state"], "after": a["budget_state"]},
        }

    def _judged_tier(
        self, state: RegisterState, after: RegisterState, risk: Risk, now: datetime
    ) -> tuple[bool, str]:
        """Whether judged evidence may be applied without the owner (DESIGN 8.3)."""
        s = state.settings
        if risk.spec.harm_class is not None:
            return False, "Any change to an intangible risk is decided by its owner."
        if not any(ev.source_ref for ev in after.risks[risk.id].evidence[-1:]):
            return False, "No source is attached, so the owner decides."
        touched = sorted({risk.scope_id, *risk.apportionment})
        cache = _ReadThrough(self.store)
        # Everything applied without the owner inside the window counts as one
        # change, so the threshold cannot be passed in slices.
        cutoff = now - timedelta(days=s.materiality_window_days)
        baseline = after.model_copy(deep=True)
        for r in [*baseline.risks.values(), *baseline.drivers.values()]:
            r.evidence = [
                ev for ev in r.evidence if not (ev.auto_applied and ev.recorded_at >= cutoff)
            ]
        t_base, t_after = exp.Trials(baseline, cache), exp.Trials(after, cache)
        for scope_id in touched:
            e0 = exp.scope_exposure(baseline, t_base, scope_id)
            e1 = exp.scope_exposure(after, t_after, scope_id)
            for name, was, now_ in (("expected", e0.eal, e1.eal), ("tail", e0.tail, e1.tail)):
                moved = abs(now_ - was) / max(was, 1.0)
                if moved >= s.materiality:
                    scope = state.scopes[scope_id].name
                    return False, (
                        f"Moves {scope}'s {name} loss by {moved:.1%} counting everything "
                        f"applied without the owner in the last "
                        f"{s.materiality_window_days:g} days, at or above the "
                        f"{s.materiality:.0%} threshold."
                    )
        t_now = exp.Trials(state, self.store)
        for scope_id in {x for t in touched for x in (t, *state.ancestors(t))}:
            was = exp.budget_status(state, exp.scope_exposure(state, t_now, scope_id))["state"]
            new = exp.budget_status(after, exp.scope_exposure(after, t_after, scope_id))["state"]
            if was != new:
                scope = state.scopes[scope_id].name
                return False, f"Would move {scope} from {was} to {new}."
        return True, "Below the materiality threshold, sourced, and no budget state changes."

    def _check_source(self, risk: Risk, ref, derived) -> None:
        if ref and any(ev.source_ref == ref for ev in risk.evidence):
            raise AletheiaError(
                "conflict", "evidence from this source is already recorded for this risk"
            )
        if derived and any(ev.source_ref == derived for ev in risk.evidence):
            raise AletheiaError(
                "conflict",
                "this evidence derives from a source already counted for this risk, "
                "so it is not independent and was not applied",
            )

    def submit_evidence(
        self,
        principal: Principal,
        risk_id: str,
        kind: str,
        summary: str,
        effects: list[dict],
        rationale: str,
        idempotency_key: str,
        source: dict | None = None,
        confidence: float | None = None,
    ) -> dict:
        source = source if isinstance(source, dict) else {}

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
            self._check_source(risk, source.get("ref"), source.get("derived_from"))
            ref = source.get("ref")
            waiting = [
                p
                for p in state.proposals.values()
                if p.status == "pending"
                and p.kind == "evidence"
                and p.risk_id == risk.id
                and p.proposed_by == principal.id
                and ref
                and any(ev.source_ref == ref for ev in p.evidence)
            ]
            if waiting:
                # Your two proposals from one source could never both be accepted.
                raise AletheiaError(
                    "conflict",
                    f"your evidence from this source is already waiting for the owner in "
                    f"{waiting[0].id}; the owner can amend its effects when deciding",
                )
            now = self.store.clock()
            recorded = self._parse_effects(
                principal,
                kind,
                effects,
                summary,
                source,
                confidence,
                now,
                calibration.judged_weight(state.calibration, calibration.source_of(principal.id)),
            )
            self._scale_evidence(state, risk, recorded)
            before = inference.current_beliefs(risk)
            beliefs = inference.replay(risk.priors, [*risk.evidence, *recorded])

            after = state.model_copy(deep=True)
            auto, reason = True, "Observed evidence is applied at any size."
            if kind == "judged":
                for ev in recorded:
                    ev.auto_applied = True
                after.risks[risk.id].evidence.extend(recorded)
                auto, reason = self._judged_tier(state, after, risk, now)
                if auto:
                    auto, why = self._earned(state, principal, "submit_evidence")
                    reason = reason if auto else why
                if not auto:
                    for ev in recorded:
                        ev.auto_applied = False
            else:
                after.risks[risk.id].evidence.extend(recorded)
            result: dict[str, Any] = {
                "outcome": "applied" if auto else "proposed",
                "reason": reason,
                "risk_id": risk.id,
                "estimate_moves": _estimate_moves(before, beliefs, [ev.factor for ev in recorded]),
                "effect": self._effect_on(state, after, risk.scope_id),
            }
            if auto:
                result["evidence_ids"] = [ev.id for ev in recorded]
                record(
                    "evidence_applied",
                    {
                        "risk_id": risk.id,
                        "evidence": [ev.model_dump(mode="json") for ev in recorded],
                        "posterior": beliefs.model_dump(),
                    },
                    result,
                )
                return result
            proposal = Proposal(
                id=_new("prop"),
                kind="evidence",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                evidence=recorded,
                reason=reason,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=now,
            )
            result |= {
                "proposal_id": proposal.id,
                "awaiting": state.scopes[risk.scope_id].owner,
            }
            result["effect"]["note"] = "what it would do if the owner accepts"
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "submit_evidence")

    def withdraw_evidence(
        self,
        principal: Principal,
        risk_id: str,
        evidence_id: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Remove a judgement from a risk's chain. The estimate becomes what it
        would have been had the judgement never been made."""

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            self._require_owner(state.scopes[risk.scope_id], principal, "withdraw evidence from it")
            ev = next((e for e in risk.evidence if e.id == evidence_id), None)
            if ev is None:
                raise _not_found("evidence on this risk")
            if ev.kind == "observed":
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "an observed update cannot be declined; if the observation itself was "
                    "recorded wrongly, raise it with the risk function",
                )
            after = state.model_copy(deep=True)
            kept = [e for e in risk.evidence if e.id != evidence_id]
            after.risks[risk.id].evidence = kept
            result = {
                "risk_id": risk.id,
                "withdrawn": evidence_id,
                "effect": self._effect_on(state, after, risk.scope_id),
            }
            record(
                "evidence_withdrawn",
                {
                    "risk_id": risk.id,
                    "evidence_id": evidence_id,
                    "posterior": inference.replay(risk.priors, kept).model_dump(),
                },
                result,
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def _measures(self, state: RegisterState, scope_id: str, cache=None) -> dict:
        trials = exp.Trials(state, cache if cache is not None else self.store)
        return self._scope_view(state, trials, scope_id)

    # --- human-only actions --------------------------------------------------

    def _budget_effects(self, state: RegisterState, payload: dict) -> list[Budget]:
        """The budgets a budget-allocation draft would set, validated against
        the register as it stands now."""
        scope = state.scopes.get(payload["scope_id"])
        if scope is None:
            raise AletheiaError("stale_draft", "the scope no longer exists")
        current = state.budgets.get(scope.id)
        limits, reserve = payload.get("limits"), payload.get("reserve")
        if limits is not None and scope.parent_id is not None:
            raise AletheiaError(
                "invalid_input",
                f"the limits of {scope.name} are set by its parent's owner, not its own",
            )
        if current is None and limits is None:
            raise AletheiaError(
                "invalid_input",
                f"{scope.name} has no budget yet"
                + (
                    "; set its limits first"
                    if scope.parent_id is None
                    else "; its parent's owner must allocate one first"
                ),
            )
        own = Budget(
            scope_id=scope.id,
            limits=_parse(Limits, limits, "limits") if limits is not None else current.limits,
            reserve=_parse(Limits, reserve, "reserve")
            if reserve is not None
            else (current.reserve if current else Limits(eal=0, tail=0)),
            single_risk_limit=payload.get("single_risk_limit")
            if "single_risk_limit" in payload
            else (current.single_risk_limit if current else None),
        )
        budgets = [own]
        child_ids = {c.id for c in state.children(scope.id)}
        for child_id, alloc in (payload.get("allocations") or {}).items():
            if child_id not in child_ids:
                raise AletheiaError(
                    "invalid_input", f"{child_id!r} is not a child scope of {scope.name}"
                )
            alloc = dict(alloc)
            single = alloc.pop("single_risk_limit", None)
            existing = state.budgets.get(child_id)
            budgets.append(
                Budget(
                    scope_id=child_id,
                    limits=_parse(Limits, alloc, f"allocation for {child_id}"),
                    reserve=existing.reserve if existing else Limits(eal=0, tail=0),
                    single_risk_limit=single
                    if single is not None
                    else (existing.single_risk_limit if existing else None),
                )
            )
        trial = state.model_copy(deep=True)
        for b in budgets:
            trial.budgets[b.scope_id] = b
        problems = exp.check_allocations(trial, {b.scope_id for b in budgets}, self.store)
        if problems:
            raise AletheiaError(
                "invalid_input", "allocation exceeds what is held. " + "; ".join(problems)
            )
        return budgets

    def draft_budget_allocation(
        self,
        principal: Principal,
        scope_id: str,
        rationale: str,
        idempotency_key: str,
        limits: dict | None = None,
        single_risk_limit: float | None = None,
        allocations: dict | None = None,
        reserve: dict | None = None,
    ) -> dict:
        payload: dict[str, Any] = {"scope_id": scope_id}
        if limits is not None:
            payload["limits"] = limits
        if single_risk_limit is not None:
            payload["single_risk_limit"] = single_risk_limit
        if allocations:
            payload["allocations"] = allocations
        if reserve is not None:
            payload["reserve"] = reserve
        if len(payload) == 1:
            raise AletheiaError("invalid_input", "nothing to change")

        def run(tx, record):
            scope = self._scope(tx.state, principal, scope_id)
            self._require_owner(scope, principal, "allocate its budget")
            budgets = self._budget_effects(tx.state, payload)
            return self._record_draft(
                tx,
                record,
                principal,
                "budget_allocation",
                payload,
                scope.owner,
                rationale,
                {"would_set": [self._budget_view(b) for b in budgets]},
            )

        return self._write(principal, idempotency_key, rationale, run)

    def _budget_view(self, b: Budget) -> dict:
        return {
            "scope_id": b.scope_id,
            "limits": self._limits_view(b.limits),
            "reserve": self._limits_view(b.reserve),
            "single_risk_limit": _money(b.single_risk_limit)
            if b.single_risk_limit is not None
            else None,
        }

    def _budget_now(self, state: RegisterState, scope_id: str) -> dict | None:
        current = state.budgets.get(scope_id)
        return self._budget_view(current) if current else None

    def _scope_effects(self, state: RegisterState, payload: dict) -> dict:
        return reorg.effects(state, exp.Trials(state, self.store), payload, self.store.clock())

    def draft_scope_change(
        self,
        principal: Principal,
        action: str,
        rationale: str,
        idempotency_key: str,
        parent_id: str | None = None,
        scope_id: str | None = None,
        name: str | None = None,
        owner: str | None = None,
        target_id: str | None = None,
        risk_id: str | None = None,
    ) -> dict:
        """Prepare a change to the scope tree for a person to commit. Whoever
        owns the lowest scope containing everything affected decides."""
        if action not in reorg.ACTIONS:
            raise AletheiaError("invalid_input", f"action is one of {', '.join(reorg.ACTIONS)}")

        def run(tx, record):
            state = tx.state
            payload: dict[str, Any] = {"action": action}
            if action == "add":
                authority = self._scope(state, principal, parent_id)
                payload |= {
                    "parent_id": parent_id,
                    "name": name,
                    "owner": owner,
                    "new_id": _new("scope"),
                }
            elif action == "change_owner":
                target = self._scope(state, principal, scope_id)
                # An owner is appointed from above; the company owner appoints their successor.
                authority = state.scopes[target.parent_id] if target.parent_id else target
                payload |= {"scope_id": scope_id, "owner": owner}
            elif action == "move_risk":
                risk = self._risk(state, principal, risk_id)
                to = self._scope(state, principal, target_id)
                authority = state.scopes[reorg.common_ancestor(state, risk.scope_id, to.id)]
                payload |= {"risk_id": risk.id, "target_id": to.id}
            else:
                moving = self._scope(state, principal, scope_id)
                other = self._scope(state, principal, parent_id if action == "move" else target_id)
                if moving.parent_id is None:
                    raise AletheiaError("invalid_input", "the company scope stays where it is")
                # Above both the place it leaves and the place it goes.
                authority = state.scopes[reorg.common_ancestor(state, moving.parent_id, other.id)]
                payload |= {"scope_id": moving.id}
                payload |= {"parent_id": other.id} if action == "move" else {"target_id": other.id}
            self._require_owner(authority, principal, "re-organise the scopes beneath it")
            effects = self._scope_effects(state, payload)
            return self._record_draft(
                tx,
                record,
                principal,
                "scope_change",
                payload,
                authority.owner,
                rationale,
                {
                    "would_set": effects.get("scopes", []),
                    "would_remove": effects.get("scopes_removed", []),
                    "risks_moving": effects.get("risk_moves", []),
                    "budgets_after": [
                        self._budget_view(Budget(**b)) for b in effects.get("budgets", [])
                    ],
                    "breaches_passing_to_a_new_owner": [
                        c["breach_id"]
                        for c in effects.get("breach_changes", [])
                        if c["patch"].get("status") != "closed"
                    ],
                },
            )

        return self._write(principal, idempotency_key, rationale, run)

    def _record_draft(self, tx, record, principal, kind, payload, approver, rationale, preview):
        draft = Draft(
            id=_new("draft"),
            kind=kind,
            payload=payload,
            drafted_by=principal.id,
            approver=approver,
            rationale=rationale,
            created_at=self.store.clock(),
        )
        result = {
            "draft_id": draft.id,
            "status": "waiting",
            "approver": approver,
            "how_to_commit": f"{approver} commits it in person: aletheia approve {draft.id}",
            # Where the approver commits it: the web view, at its card (STACK 8).
            "link": f"{_public_url()}/approvals#draft-{draft.id}",
            **preview,
        }
        record("draft_created", {"draft": draft.model_dump(mode="json")}, result)
        return result

    # What a catalogue change sets, the entry it records, and its checker.
    _CATALOGUE = {
        "driver": ("driver_set", "_driver_change"),
        "condition": ("condition_set", "_condition_change"),
        "indicator": ("indicator_set", "_indicator_change"),
    }

    def _catalogue_change(
        self, state: RegisterState, by: str, payload: dict
    ) -> tuple[str, dict, dict]:
        """The entry type, ledger payload and answer of a catalogue change,
        as `by` would make it now."""
        entry_type, check = self._CATALOGUE[payload["what"]]
        recorded, result = getattr(self, check)(state, by, payload["spec"])
        return entry_type, recorded, result

    def draft_catalogue_change(
        self,
        principal: Principal,
        what: str,
        spec: dict,
        rationale: str,
        idempotency_key: str,
        approver: str | None = None,
    ) -> dict:
        """Prepare a change to the risk function's catalogue: a shared driver,
        a condition, or an indicator that measures one, in the same shape as
        `set-driver`, `set-condition` and `set-indicator` take. A member of
        the risk function commits it in person; it is checked now and again
        then. `approver` names which member; it defaults to the caller when
        they are one, or to the only one there is."""
        if what not in self._CATALOGUE:
            raise AletheiaError("invalid_input", "what is driver, condition or indicator")
        if not isinstance(spec, dict):
            raise AletheiaError("invalid_input", "spec is an object")

        def run(tx, record):
            state = tx.state
            chosen = self._risk_function_approver(state, principal, approver)
            payload = {"what": what, "spec": spec}
            _, recorded, result = self._catalogue_change(state, chosen, payload)
            return self._record_draft(
                tx,
                record,
                principal,
                "catalogue_change",
                payload,
                chosen,
                rationale,
                {"would_set": {what: recorded[what]} | {"result": result}},
            )

        return self._write(principal, idempotency_key, rationale, run, "draft_catalogue_change")

    def _risk_function_approver(
        self, state: RegisterState, principal: Principal, approver: str | None
    ) -> str:
        """Which member of the risk function commits a draft: the one named,
        else the caller when they are one, else the only one there is."""
        members = sorted(p for p, roles in state.roles.items() if "risk_function" in roles)
        if approver is not None:
            if approver not in members:
                raise AletheiaError("invalid_input", f"{approver} is not in the risk function")
            return approver
        if principal.id in members:
            return principal.id
        if len(members) == 1:
            return members[0]
        raise AletheiaError(
            "invalid_input",
            "name the approver: one of the risk function, "
            + (", ".join(members) if members else "which has no members yet"),
        )

    def draft_role_grant(
        self,
        principal: Principal,
        to: str,
        role: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Prepare giving `to` a role, for the company owner to commit in
        person. Prepared by the owner's agent or a member of the risk
        function; it is checked now and again when committed."""

        def run(tx, record):
            state = tx.state
            root = state.root()
            if root is None:
                raise AletheiaError("conflict", "Aletheia has not been set up")
            mine = self._roles(state, principal)
            if principal.id != root.owner and "risk_function" not in mine:
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "only the company owner or the risk function prepares a role grant",
                )
            payload = {"principal": to, "role": role}
            _, recorded, result = self._role_grant_change(state, root.owner, payload)
            held = sorted(state.roles.get(to, []))
            if role in held:
                raise AletheiaError("conflict", f"{to} already holds {role}")
            return self._record_draft(
                tx,
                record,
                principal,
                "role_grant",
                payload,
                root.owner,
                rationale,
                {"would_give": result, "roles_before": held, "roles_after": sorted({*held, role})},
            )

        return self._write(principal, idempotency_key, rationale, run, "draft_role_grant")

    def draft_diversification(
        self,
        principal: Principal,
        scope_id: str,
        share: float | None,
        rationale: str,
        idempotency_key: str,
        approver: str | None = None,
    ) -> dict:
        """Prepare setting how much of its children's diversification benefit
        a scope may allocate on (0 to 1; None clears it), for a member of the
        risk function to commit in person. Shows the benefit, the credit
        allowed and the credit in use at the scope and every one below."""
        self._check_share(share)

        def run(tx, record):
            state = tx.state
            self._scope(state, principal, scope_id)
            chosen = self._risk_function_approver(state, principal, approver)
            payload = {"scope_id": scope_id, "share": share}
            _, _, result = self._diversification_change(state, chosen, payload)
            before = state.diversification.get(scope_id)
            return self._record_draft(
                tx,
                record,
                principal,
                "diversification",
                payload,
                chosen,
                rationale,
                {"share_before": before, "would_set": result},
            )

        return self._write(principal, idempotency_key, rationale, run, "draft_diversification")

    # Drafts that, committed, record one entry of their own: the checker
    # that works it out as the committer would make it now, and who commits.
    _SIMPLE_DRAFTS = {
        "catalogue_change": ("_catalogue_change", "risk_function"),
        "role_grant": ("_role_grant_change", "owner"),
        "diversification": ("_diversification_change", "risk_function"),
    }

    # At most this many signals in one call of record_signals.
    MAX_SIGNALS = 50

    def record_signals(
        self,
        principal: Principal,
        scope_id: str,
        source: str,
        signals: list[dict],
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Record what an agent read as signals on a scope it can see, as a
        connector would: each {id, title, kind?, body?, url?, observed_at?}.
        They are kept under the source `reported:<source>`, so they are never
        taken for a connector's own, and one already recorded is skipped.
        Planning turns them into jobs like any other signal."""
        if not isinstance(source, str) or not source.strip() or len(source) > 60:
            raise AletheiaError("invalid_input", "source is a short name for where they came from")
        if not isinstance(signals, list) or not signals:
            raise AletheiaError("invalid_input", "signals is a list of at least one")
        if len(signals) > self.MAX_SIGNALS:
            raise AletheiaError("invalid_input", f"at most {self.MAX_SIGNALS} signals in one call")
        name = f"reported:{source.strip()}"

        def run(tx, record):
            self._scope(tx.state, principal, scope_id)
            added = 0
            for n, raw in enumerate(signals, 1):
                if not isinstance(raw, dict) or not raw.get("id") or not raw.get("title"):
                    raise AletheiaError("invalid_input", f"signal {n}: needs an id and a title")
                signal = _parse(
                    Signal,
                    {
                        **raw,
                        "id": f"{name}:{raw.get('id')}",
                        "source": name,
                        "scope_id": scope_id,
                        "recorded_at": self.store.clock(),
                    },
                    f"signal {n}",
                )
                if signal.id in tx.state.signals:
                    continue
                record("signal_recorded", {"signal": signal.model_dump(mode="json")}, {})
                added += 1
            return {"source": name, "received": len(signals), "new": added}

        return self._write(principal, idempotency_key, rationale, run, "record_signals")

    def get_approval(self, principal: Principal, draft_id: str) -> dict:
        state = self.store.read()
        draft = state.drafts.get(draft_id) if isinstance(draft_id, str) else None
        if draft is None or not (
            principal.id in (draft.drafted_by, draft.approver) or self._sees_all(state, principal)
        ):
            raise _not_found("draft")
        return {
            "draft_id": draft.id,
            "kind": draft.kind,
            "status": draft.status,
            "approver": draft.approver,
            "drafted_by": draft.drafted_by,
            "payload": draft.payload,
            "untrusted_rationale": draft.rationale,
        }

    def preview_draft(self, principal: Principal, draft_id: str) -> dict:
        """Exactly what committing a draft would do now, for the person who
        is about to commit it. Records nothing."""
        state = self.store.read()
        draft = state.drafts.get(draft_id) if isinstance(draft_id, str) else None
        if draft is None or draft.approver != principal.id:
            raise _not_found("draft awaiting you")
        out: dict[str, Any] = {
            "draft_id": draft.id,
            "kind": draft.kind,
            "status": draft.status,
            "drafted_by": draft.drafted_by,
            "untrusted_rationale": draft.rationale,
            "created_at": draft.created_at.isoformat(),
            "would_do": None,
            "cannot_be_committed": None,
        }
        if draft.status != "waiting":
            return out
        names = {s.id: s.name for s in state.scopes.values()}
        try:
            if draft.kind == "acceptance":
                change = self._acceptance_effects(state, draft.payload, principal.id)
                breach = state.breaches[change["breach_id"]]
                accepted = change["patch"]["acceptance"]
                out["would_do"] = {
                    "accept": f"{names[breach.scope_id]}: excess over its {breach.limit} limit",
                    "up_to": self._fmt(breach.limit, accepted["level"]),
                    "until": accepted["expires_at"],
                    "conditions": accepted["conditions"],
                }
            elif draft.kind == "catalogue_change":
                what = draft.payload["what"]
                _, recorded, _ = self._catalogue_change(state, principal.id, draft.payload)
                # What the person is setting, without what the register keeps
                # of its own about it.
                kept = {"prior", "evidence", "history", "decided", "learned", "state"}
                kept |= {"state_at", "state_from", "created_at", "created_by"}
                kept |= {"estimated_at", "estimated_by"}
                out["would_do"] = {"set": what} | {
                    k: v
                    for k, v in recorded[what].items()
                    if k not in kept and v not in (None, [], {})
                }
            elif draft.kind == "role_grant":
                _, _, result = self._role_grant_change(state, principal.id, draft.payload)
                out["would_do"] = {
                    "give": result["principal"],
                    "the_role": result["role"],
                    "roles_now": sorted(state.roles.get(result["principal"], [])),
                }
            elif draft.kind == "diversification":
                _, _, result = self._diversification_change(state, principal.id, draft.payload)
                share = result["share"]
                out["would_do"] = {
                    "scope": names[result["scope_id"]],
                    "credit_share_now": state.diversification.get(result["scope_id"]),
                    "credit_share_after": "inherited from above" if share is None else share,
                    "here_and_below": [
                        {"scope": names[sid]}
                        | {
                            k: view[k]
                            for k in ("benefit", "credit_allowed", "credit_in_use")
                            if k in view
                        }
                        | ({"note": view["note"]} if "note" in view else {})
                        for sid, view in result["here_and_below"].items()
                    ],
                }
            elif draft.kind == "budget_allocation":
                out["would_do"] = {
                    "budgets": [
                        self._budget_view(b)
                        | {"scope": names[b.scope_id], "now": self._budget_now(state, b.scope_id)}
                        for b in self._budget_effects(state, draft.payload)
                    ]
                }
            else:
                effects = self._scope_effects(state, draft.payload)
                out["would_do"] = {
                    "action": draft.payload["action"],
                    "scopes": [
                        {
                            "scope_id": sc["id"],
                            "name": sc["name"],
                            "owner": sc["owner"],
                            "under": names.get(sc["parent_id"]),
                        }
                        for sc in (
                            x if isinstance(x, dict) else x.model_dump()
                            for x in effects.get("scopes", [])
                        )
                    ],
                    "scopes_removed": [names.get(x, x) for x in effects.get("scopes_removed", [])],
                    "risks_moving": [
                        {"risk": state.risks[m["risk_id"]].spec.title, "to": names[m["to"]]}
                        for m in effects.get("risk_moves", [])
                    ],
                    "budgets": [
                        self._budget_view(Budget(**b))
                        | {
                            "scope": names.get(b["scope_id"], ""),
                            "now": self._budget_now(state, b["scope_id"]),
                        }
                        for b in effects.get("budgets", [])
                    ],
                }
        except AletheiaError as e:
            out["cannot_be_committed"] = e.message
        return out

    def commit_draft(self, principal: Principal, draft_id: str, decision: str = "commit") -> dict:
        """A person commits or declines a prepared action. Never an agent."""
        self._require_human(principal, "commit this")
        if decision not in ("commit", "decline"):
            raise AletheiaError("invalid_input", "decision is commit or decline")

        def run(tx, record):
            state = tx.state
            draft = state.drafts.get(draft_id)
            if draft is None or draft.approver != principal.id:
                raise _not_found("draft awaiting you")
            if draft.status != "waiting":
                raise AletheiaError("conflict", f"this draft was already {draft.status}")
            if decision == "decline":
                result = {"draft_id": draft.id, "status": "declined"}
                record("draft_declined", {"draft_id": draft.id}, result)
                return result
            if draft.kind in self._SIMPLE_DRAFTS:
                check, needs = self._SIMPLE_DRAFTS[draft.kind]
                if needs == "risk_function" and "risk_function" not in self._roles(
                    state, principal
                ):
                    raise AletheiaError(
                        "not_permitted_for_tier", "only the risk function can commit this"
                    )
                root = state.root()
                if needs == "owner" and (root is None or root.owner != principal.id):
                    raise AletheiaError(
                        "not_permitted_for_tier", "only the company owner can commit this"
                    )
                try:
                    entry_type, recorded, effect = getattr(self, check)(
                        state, principal.id, draft.payload
                    )
                except AletheiaError as e:
                    raise AletheiaError(
                        "stale_draft",
                        f"the register has changed since this was drafted: {e.message}",
                    ) from None
                result = {"draft_id": draft.id, "status": "committed", **effect}
                record("draft_committed", {"draft_id": draft.id}, result)
                record(entry_type, recorded, {})
                return result
            try:
                if draft.kind == "acceptance":
                    effects = {
                        "breach_changes": [
                            self._acceptance_effects(state, draft.payload, principal.id)
                        ]
                    }
                elif draft.kind == "budget_allocation":
                    effects = {
                        "budgets": [
                            b.model_dump() for b in self._budget_effects(state, draft.payload)
                        ]
                    }
                else:
                    effects = self._scope_effects(state, draft.payload)
            except AletheiaError as e:
                raise AletheiaError(
                    "stale_draft",
                    f"the register has changed since this was drafted: {e.message}",
                ) from None
            result = {"draft_id": draft.id, "status": "committed", **effects}
            record("draft_committed", {"draft_id": draft.id, **effects}, result)
            return result

        return self._write(principal, f"{decision}:{draft_id}", f"{decision} {draft_id}", run)

    # --- breaches ------------------------------------------------------------

    @staticmethod
    def _fmt(limit: str, x: float):
        return _p(x) if escalation.is_intangible(limit) else _money(x)

    def _breach_summary(self, state: RegisterState, b) -> dict:
        return {
            "breach_id": b.id,
            "scope_id": b.scope_id,
            "scope": state.scopes[b.scope_id].name,
            "limit": b.limit,
            "status": b.status,
            "opened_at": b.opened_at.isoformat(),
            "holder": b.holder,
            "escalated_levels": b.level,
            "deadline": b.deadline.isoformat() if b.deadline else None,
            "plan_due": b.plan_due.isoformat() if b.plan_due else None,
            "accepted_until": b.acceptance.expires_at.isoformat() if b.acceptance else None,
        }

    def _breach(self, state: RegisterState, principal: Principal, breach_id: str):
        b = state.breaches.get(breach_id) if isinstance(breach_id, str) else None
        if b is None or not self._can_see(state, principal, b.scope_id):
            raise _not_found("breach")
        return b

    def list_breaches(
        self, principal: Principal, scope_id: str | None = None, include_closed: bool = False
    ) -> dict:
        state = self.store.read()
        inside = None
        if scope_id is not None:
            inside = state.subtree(self._scope(state, principal, scope_id).id)
        rows = [
            self._breach_summary(state, b)
            for b in state.breaches.values()
            if (include_closed or b.status != "closed")
            and (inside is None or b.scope_id in inside)
            and self._can_see(state, principal, b.scope_id)
        ]
        rows.sort(
            key=lambda r: (
                r["status"] == "closed",
                r["deadline"] or "9",
                r["opened_at"],
                r["scope"],
                r["limit"],
            )
        )
        return {"breaches": rows}

    def get_breach(self, principal: Principal, breach_id: str) -> dict:
        state = self.store.read()
        b = self._breach(state, principal, breach_id)
        trials = exp.Trials(state, self.store)
        now = (
            escalation.measures(state, trials, b.scope_id).get(b.limit)
            if (b.scope_id in state.budgets)
            else None
        )
        out = self._breach_summary(state, b) | {
            "owner": state.scopes[b.scope_id].owner,
            "at_opening": {
                "measure": self._fmt(b.limit, b.measure_at_open),
                "limit": self._fmt(b.limit, b.limit_at_open),
            },
            "now": (
                {
                    "measure": self._fmt(b.limit, now[0]),
                    "limit": self._fmt(b.limit, now[1]),
                    "excess": self._fmt(b.limit, max(0.0, now[0] - now[1])),
                }
                if now
                else None
            ),
            "response": b.response,
            "request": b.request,
            "acceptance": (
                {
                    "level": self._fmt(b.limit, b.acceptance.level),
                    "expires_at": b.acceptance.expires_at.isoformat(),
                    "accepted_by": b.acceptance.accepted_by,
                    "untrusted_conditions": b.acceptance.conditions,
                }
                if b.acceptance
                else None
            ),
            "informed": b.informed,
            "history": b.history,
        }
        if b.limit in ("eal", "tail"):
            # What moved the scope in the month before it went over.
            since = b.opened_at - timedelta(days=30)
            out["cause"] = self._explain(state, b.scope_id, since, b.opened_at)
        return out

    def _when(self, text, what: str) -> datetime:
        """A date or timestamp from a caller. A bare date means the end of
        that day, UTC."""
        try:
            if isinstance(text, str) and len(text) == 10:
                day = datetime.fromisoformat(text).date()
                return datetime.combine(day, time(23, 59, 59), UTC)
            when = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            raise AletheiaError(
                "invalid_input", f"{what} must be a date (YYYY-MM-DD) or an ISO 8601 timestamp"
            ) from None
        if when.tzinfo is None:
            raise AletheiaError("invalid_input", f"{what} must include a time zone")
        return when

    def respond_to_breach(
        self,
        principal: Principal,
        breach_id: str,
        response: str,
        rationale: str,
        idempotency_key: str,
        plan: dict | None = None,
    ) -> dict:
        kinds = ("treat", "transfer", "avoid", "request_budget", "request_acceptance")
        if response not in kinds:
            raise AletheiaError("invalid_input", f"response is one of {', '.join(kinds)}")

        def run(tx, record):
            state = tx.state
            b = self._breach(state, principal, breach_id)
            scope = state.scopes[b.scope_id]
            self._require_owner(scope, principal, "respond to this breach")
            if b.status == "closed":
                raise AletheiaError("conflict", "this breach is closed")
            if b.status == "accepted":
                raise AletheiaError(
                    "conflict", "the excess is accepted for now; it reopens when the term ends"
                )
            now = self.store.clock()
            above = escalation.chain_above(state, b.scope_id)
            if response in ("treat", "transfer", "avoid"):
                p = plan or {}
                actions = p.get("actions")
                if (
                    not isinstance(actions, list)
                    or not actions
                    or not all(isinstance(a, str) and a.strip() for a in actions)
                ):
                    raise AletheiaError("invalid_input", "plan.actions must list what will be done")
                due = self._when(p.get("complete_by"), "plan.complete_by")
                if due <= now:
                    raise AletheiaError("invalid_input", "plan.complete_by must be in the future")
                detail = {
                    "kind": response,
                    "actions": actions,
                    "complete_by": due.isoformat(),
                    "expected_effect": p.get("expected_effect"),
                    "untrusted_rationale": rationale,
                }
                patch = {
                    "status": "remediating",
                    "response": detail,
                    "plan_due": due.isoformat(),
                    "request": None,
                    "holder": scope.owner,
                    "deadline": None,
                }
                result = {
                    "breach_id": b.id,
                    "status": "remediating",
                    "escalates_if_still_over_after": due.isoformat(),
                }
            else:
                if not above:
                    raise AletheiaError(
                        "invalid_input",
                        "there is no level above the company to ask; treat the excess, "
                        "or re-set the company budget",
                    )
                # Above an intangible limit only the company's owner may accept.
                to_top = response == "request_acceptance" and escalation.is_intangible(b.limit)
                approver = above[-1] if to_top else above[0]
                level = len(above) if to_top else 1
                detail = {"kind": response, "details": plan, "untrusted_rationale": rationale}
                patch = {
                    "status": "requested",
                    "response": detail,
                    "plan_due": None,
                    "request": {"kind": response, "approver": approver},
                    "holder": approver,
                    "level": max(b.level, level),
                    "deadline": escalation.response_deadline(state, b.limit, now).isoformat(),
                }
                result = {"breach_id": b.id, "status": "requested", "sent_to": approver}
            record(
                "breach_changed",
                {
                    "breach_id": b.id,
                    "patch": patch,
                    "events": [{"event": "responded", "response": response}],
                },
                result,
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def _acceptance_effects(self, state: RegisterState, payload: dict, approver: str) -> dict:
        """The change an acceptance makes to its breach, validated against the
        register as it stands now."""
        b = state.breaches.get(payload["breach_id"])
        if b is None or b.status == "closed":
            raise AletheiaError("conflict", "this breach is closed")
        if b.status == "accepted":
            raise AletheiaError("conflict", "this excess is already accepted")
        expires = datetime.fromisoformat(payload["expires_at"])
        if expires <= self.store.clock():
            raise AletheiaError("invalid_input", "the acceptance term has already ended")
        trials = exp.Trials(state, self.store)
        measure, limit = escalation.measures(state, trials, b.scope_id).get(
            b.limit, (0.0, b.limit_value)
        )
        level = payload.get("level")
        level = float(level) if level is not None else measure
        if not exp.exceeds(level, limit):
            raise AletheiaError(
                "invalid_input", "the accepted level must be above the limit it exceeds"
            )
        return {
            "breach_id": b.id,
            "patch": {
                "status": "accepted",
                "acceptance": {
                    "level": level,
                    "expires_at": expires.isoformat(),
                    "accepted_by": approver,
                    "conditions": payload.get("conditions") or "",
                },
                "request": None,
                "holder": state.scopes[b.scope_id].owner,
                "deadline": None,
            },
            "events": [
                {
                    "event": "accepted",
                    "level": level,
                    "until": expires.isoformat(),
                    "currently": measure,
                }
            ],
        }

    def _acceptance_approver(self, state: RegisterState, b) -> str:
        above = escalation.chain_above(state, b.scope_id)
        if not above:
            raise AletheiaError(
                "invalid_input",
                "an excess at the company level cannot be accepted, because nobody is above "
                "its owner; treat it, or re-set the company budget",
            )
        return above[-1] if escalation.is_intangible(b.limit) else above[0]

    def draft_acceptance(
        self,
        principal: Principal,
        breach_id: str,
        expires_at: str,
        rationale: str,
        idempotency_key: str,
        level: float | None = None,
        conditions: str | None = None,
    ) -> dict:
        expires = self._when(expires_at, "expires_at")

        def run(tx, record):
            state = tx.state
            b = self._breach(state, principal, breach_id)
            approver = self._acceptance_approver(state, b)
            if approver != principal.id:
                raise AletheiaError(
                    "not_permitted_for_tier",
                    f"only {approver} can accept this excess; an owner cannot accept their own",
                )
            payload = {
                "breach_id": b.id,
                "expires_at": expires.isoformat(),
                "level": level,
                "conditions": conditions,
            }
            change = self._acceptance_effects(state, payload, approver)
            return self._record_draft(
                tx,
                record,
                principal,
                "acceptance",
                payload,
                approver,
                rationale,
                {
                    "would_accept": {
                        "scope": state.scopes[b.scope_id].name,
                        "limit": b.limit,
                        "up_to": self._fmt(b.limit, change["patch"]["acceptance"]["level"]),
                        "until": expires.isoformat(),
                    }
                },
            )

        return self._write(principal, idempotency_key, rationale, run)

    # --- attribution ---------------------------------------------------------

    _CAUSES = ("decisions", "outside_changes", "new_information")

    def _explain(
        self, visible: RegisterState, scope_id: str, since: datetime, until: datetime
    ) -> dict:
        """Replay the ledger across the window and credit each movement in the
        scope's measures to the entry that caused it. The parts sum exactly to
        the total, because the register changes one entry at a time."""
        entries = self.store.entries(until=until)
        state = fold([e for e in entries if e.recorded_at <= since])

        def measure(st: RegisterState):
            if scope_id not in st.scopes:
                return 0.0, 0.0, {}
            e = exp.scope_exposure(st, exp.Trials(st, self.store), scope_id)
            return e.eal, e.tail, {rid: c[0] for rid, c in e.contributions.items()}

        start = prev = measure(state)
        totals = {c: [0.0, 0.0] for c in self._CAUSES}
        by_risk: dict[str, dict] = {}
        events = []
        for entry in entries:
            if entry.recorded_at <= since:
                continue
            p = entry.payload
            cause, what = None, None
            if entry.type == "evidence_applied":
                cause, what = "new_information", "evidence recorded"
            elif entry.type == "control_tested":
                cause, what = "new_information", "control tested"
            elif entry.type == "proposal_decided" and p.get("kind") == "control":
                cause, what = "decisions", f"control changed: {p['control']['name']}"
            elif entry.type == "proposal_decided" and p.get("kind") == "risk_change":
                cause, what = "decisions", "risk changed or retired"
            elif entry.type == "driver_evidence_applied" or (
                entry.type == "proposal_decided" and p.get("kind") == "driver_evidence"
            ):
                name = state.drivers[p["driver_id"]].name
                cause, what = "outside_changes", f"the outlook changed: {name}"
            elif entry.type == "driver_set":
                cause, what = "outside_changes", f"driver revised: {p['driver']['name']}"
            elif entry.type == "decision_decided" and p.get("status") == "taken":
                cause = "decisions"
                what = f"decision taken: {state.decisions[p['decision_id']].title}"
            elif entry.type == "quiet_period_applied":
                cause, what = "new_information", "time passed without a loss"
            elif entry.type in ("loss_reported", "loss_decided") and p.get("evidence"):
                cause, what = "new_information", "loss or near miss confirmed"
            elif entry.type == "proposal_decided" and p.get("kind") in ("estimate", "withdrawal"):
                cause, what = "new_information", "estimate challenged and revised"
            elif entry.type == "proposal_decided" and p.get("kind") == "repool":
                cause, what = "new_information", "starting estimate re-pooled with its class"
            elif entry.type == "evidence_withdrawn":
                cause, what = "new_information", "evidence withdrawn"
            elif entry.type == "proposal_decided" and "evidence" in p:
                cause, what = "new_information", "evidence accepted by the owner"
            elif entry.type == "proposal_decided" and p.get("status") == "accepted":
                endogenous = p["spec"]["origin"] == "endogenous"
                cause = "decisions" if endogenous else "outside_changes"
                what = "new risk recognised"
            elif entry.type == "draft_committed" and (
                p.get("scopes") or p.get("risk_moves") or p.get("scopes_removed")
            ):
                cause, what = "decisions", "scopes re-organised"
            apply(state, entry)
            if cause is None:
                continue
            cur = measure(state)
            d_eal, d_tail = cur[0] - prev[0], cur[1] - prev[1]
            moved = {
                rid: cur[2].get(rid, 0.0) - prev[2].get(rid, 0.0)
                for rid in set(cur[2]) | set(prev[2])
            }
            prev = cur
            if abs(d_eal) < 0.5 and abs(d_tail) < 0.5:
                continue
            totals[cause][0] += d_eal
            totals[cause][1] += d_tail
            for rid, d in moved.items():
                if abs(d) >= 0.5:
                    row = by_risk.setdefault(rid, {"eal_change": 0.0, "causes": set()})
                    row["eal_change"] += d
                    row["causes"].add(cause)
            events.append(
                {
                    "at": entry.recorded_at.isoformat(),
                    "cause": cause,
                    "what": what,
                    "risk_id": p.get("risk_id"),
                    "by": entry.principal,
                    "eal_change": _money(d_eal),
                    "tail_change": _money(d_tail),
                }
            )

        def title(rid: str) -> str:
            risk = state.risks.get(rid) or visible.risks.get(rid)
            return risk.spec.title if risk else rid

        return {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "eal": {"before": _money(start[0]), "after": _money(prev[0])},
            "tail": {"before": _money(start[1]), "after": _money(prev[1])},
            "by_cause": {
                c: {"eal_change": _money(v[0]), "tail_change": _money(v[1])}
                for c, v in totals.items()
            },
            "by_risk": sorted(
                (
                    {
                        "risk_id": rid,
                        "title": title(rid),
                        "eal_change": _money(r["eal_change"]),
                        "causes": sorted(r["causes"]),
                    }
                    for rid, r in by_risk.items()
                ),
                key=lambda r: -abs(int(r["eal_change"])),
            ),
            "events": events,
        }

    def explain_change(
        self, principal: Principal, scope_id: str, since: str, until: str | None = None
    ) -> dict:
        state = self.store.read()
        scope = self._scope(state, principal, scope_id)
        t0 = self._when(since, "since")
        t1 = self._when(until, "until") if until is not None else self.store.clock()
        if t1 <= t0:
            raise AletheiaError("invalid_input", "until must be after since")
        out = self._explain(state, scope.id, t0, t1)
        was = fold(self.store.entries(until=t0)).budgets.get(scope.id)
        is_ = fold(self.store.entries(until=t1)).budgets.get(scope.id)
        out["budget"] = {
            "before": self._limits_view(was.limits) if was else None,
            "after": self._limits_view(is_.limits) if is_ else None,
        }
        return {"scope_id": scope.id, "scope": scope.name, **out}

    # --- what-if -------------------------------------------------------------

    def what_if(self, principal: Principal, scope_id: str, changes: list[dict]) -> dict:
        """The effect of hypothetical changes. Nothing is recorded."""
        state = self.store.read()
        scope = self._scope(state, principal, scope_id)
        if not changes or not isinstance(changes, list):
            raise AletheiaError("invalid_input", "changes must list at least one change")
        after = copy.deepcopy(state)
        for i, change in enumerate(changes):
            try:
                self._apply_hypothetical(after, principal, change, i)
            except KeyError as e:
                raise AletheiaError(
                    "invalid_input", f"change {i}: missing field {e.args[0]!r}"
                ) from None

        cache = _ReadThrough(self.store)
        t0, t1 = exp.Trials(state, self.store), exp.Trials(after, cache)
        report = []
        for sid in [scope.id, *state.ancestors(scope.id)]:
            if not self._can_see(state, principal, sid):
                continue
            report.append(
                {
                    "scope_id": sid,
                    "name": state.scopes[sid].name,
                    "before": self._scope_view(state, t0, sid),
                    "after": self._scope_view(after, t1, sid),
                }
            )
        e0 = exp.scope_exposure(state, t0, scope.id)
        e1 = exp.scope_exposure(after, t1, scope.id)
        moved = []
        for rid in set(e0.contributions) | set(e1.contributions):
            b, a = e0.contributions.get(rid, (0, 0))[1], e1.contributions.get(rid, (0, 0))[1]
            if abs(a - b) >= 0.5:
                title = (after.risks.get(rid) or state.risks[rid]).spec.title
                moved.append(
                    (
                        abs(a - b),
                        {
                            "risk_id": rid,
                            "title": title,
                            "tail_contribution": {"before": _money(b), "after": _money(a)},
                        },
                    )
                )
        moved.sort(key=lambda m: -m[0])
        out = {
            "hypothetical": True,
            "scopes": report,
            "largest_contribution_changes": [m[1] for m in moved[:10]],
        }
        # How far each risk given evidence or new ranges would move itself.
        touched: dict[str, set] = {}
        for c in changes:
            if c.get("type") == "add_evidence":
                touched.setdefault(c["risk_id"], set()).add(c["factor"])
            elif c.get("type") == "change_estimate":
                touched.setdefault(c["risk_id"], set()).update(
                    f for f in ("frequency", "vulnerability", "magnitude") if f in c
                )
        estimates = []
        for rid, factors in touched.items():
            if rid in state.risks and rid in after.risks:
                estimates.append(
                    {
                        "risk_id": rid,
                        "title": after.risks[rid].spec.title,
                        "moves": _estimate_moves(
                            inference.current_beliefs(state.risks[rid]),
                            inference.current_beliefs(after.risks[rid]),
                            factors,
                        ),
                    }
                )
        if estimates:
            out["estimates"] = estimates
        drivers = []
        for did in dict.fromkeys(
            c["driver_id"] for c in changes if c.get("type") == "driver_evidence"
        ):
            d0, d1 = state.drivers[did], after.drivers[did]
            drivers.append(
                {
                    "driver_id": did,
                    "name": d1.name,
                    "moves": self._probability_moves(
                        inference.driver_belief(d0), inference.driver_belief(d1)
                    ),
                    "risks_depending_on_it": sum(
                        1
                        for r in state.active_risks()
                        if any(link.driver_id == did for link in r.spec.drivers)
                    ),
                }
            )
        if drivers:
            out["drivers"] = drivers
        return out

    def _apply_hypothetical(
        self, after: RegisterState, principal: Principal, change: dict, i: int
    ) -> None:
        kind = change.get("type") if isinstance(change, dict) else None
        if kind == "add_risk":
            spec = _parse(RiskSpec, change["risk"], f"change {i}")
            self._check_spec(after, principal, spec)
            rid = change.get("risk_id") or f"hypothetical_{i}"
            priors, pooled = self._starting_priors(after, spec)
            after.risks[rid] = Risk(
                id=rid, spec=spec, priors=priors, pooled=pooled, created_at=self.store.clock()
            )
        elif kind == "retire_risk":
            self._risk(after, principal, change["risk_id"]).status = "retired"
        elif kind == "change_estimate":
            risk = self._risk(after, principal, change["risk_id"])
            fields = {
                f: change[f] for f in ("frequency", "vulnerability", "magnitude") if f in change
            }
            if not fields:
                raise AletheiaError("invalid_input", f"change {i}: give at least one new range")
            spec = _parse(RiskSpec, risk.spec.model_dump() | fields, f"change {i}")
            fresh, risk.pooled = self._starting_priors(
                after, spec, exclude=risk.id, restated=fields, previous=risk.pooled
            )
            risk.spec = spec
            # A restated factor starts over; evidence on other factors still counts.
            risk.priors = risk.priors.model_copy(update={f: getattr(fresh, f) for f in fields})
            risk.evidence = [ev for ev in risk.evidence if ev.factor not in fields]
        elif kind == "add_evidence":
            risk = self._risk(after, principal, change["risk_id"])
            if "likelihood_ratio" in change or "equivalent_observations" in change:
                # A judgement, weighed as submit_evidence would weigh it.
                effect = {
                    k: change[k]
                    for k in ("factor", "likelihood_ratio", "threshold", "equivalent_observations")
                    if k in change
                } | {"reasoning": "hypothetical"}
                (ev,) = self._parse_effects(
                    principal,
                    "judged",
                    [effect],
                    "hypothetical",
                    {},
                    change.get("confidence"),
                    self.store.clock(),
                    calibration.judged_weight(
                        after.calibration, calibration.source_of(principal.id)
                    ),
                )
                self._scale_evidence(after, risk, [ev])
                inference.apply_evidence(inference.current_beliefs(risk), ev)
                ev.id = f"hypothetical_{i}"
                risk.evidence.append(ev)
                return
            inference.update(
                inference.current_beliefs(risk), change["factor"], change["observations"]
            )
            ev = Evidence(
                id=f"hypothetical_{i}",
                factor=change["factor"],
                observations=change["observations"],
                summary="hypothetical",
                submitted_by=principal.id,
                recorded_at=self.store.clock(),
            )
            # Scaled for controls and condition bands as submit_evidence would,
            # so the preview is the move it makes.
            self._scale_evidence(after, risk, [ev])
            risk.evidence.append(ev)
        elif kind == "driver_evidence":
            d = (
                after.drivers.get(change["driver_id"])
                if isinstance(change["driver_id"], str)
                else None
            )
            if d is None:
                raise _not_found("driver")
            if d.prior is None:
                raise AletheiaError(
                    "invalid_input", f"change {i}: {d.name} is held as a fixed number"
                )
            ev = self._driver_evidence(
                after,
                principal,
                change.get("kind", "judged"),
                "hypothetical",
                {},
                change.get("observations"),
                change.get("likelihood_ratio"),
                change.get("threshold"),
                "hypothetical",
                change.get("confidence"),
            )
            ev.id = f"hypothetical_{i}"
            d.evidence.append(ev)
            inference.driver_belief(d)  # surfaces a judgement the belief cannot take
        elif kind == "move_risk":
            risk = self._risk(after, principal, change["risk_id"])
            target = self._scope(after, principal, change["to"])
            if risk.spec.apportionment is not None:
                raise AletheiaError(
                    "invalid_input",
                    f"change {i}: an apportioned risk cannot be moved in a what-if yet",
                )
            risk.spec = risk.spec.model_copy(update={"scope_id": target.id})
        elif kind == "add_control":
            risk = self._risk(after, principal, change["risk_id"])
            cid = change.get("control_id") or f"hypothetical_{i}"
            after.controls[cid] = self._build_control(
                after, risk, change["control"], cid, principal.id, f"change {i}"
            )
        elif kind == "remove_control":
            control = after.controls.get(change["control_id"])
            if control is None or control.status != "active":
                raise _not_found("control")
            self._risk(after, principal, control.risk_id)
            control.status = "removed"
        elif kind == "set_condition":
            condition = after.conditions.get(str(change["condition_id"]))
            if condition is None or not self._can_see(after, principal, condition.scope_id):
                raise _not_found("condition")
            setting = self._condition_setting(
                condition, change, change.get("decision_id") or f"hypothetical_{i}", i
            )
            condition.decided.append(setting)
        elif kind == "move_budget":
            src = self._scope(after, principal, change["from"])
            dst = self._scope(after, principal, change["to"])
            if src.parent_id != dst.parent_id or src.parent_id is None:
                raise AletheiaError(
                    "invalid_input", f"change {i}: budget moves between sibling scopes"
                )
            if src.id not in after.budgets or dst.id not in after.budgets:
                raise AletheiaError("invalid_input", f"change {i}: both scopes need a budget")
            for name in ("eal", "tail"):
                amount = float(change.get(name, 0))
                have = getattr(after.budgets[src.id].limits, name)
                if amount < 0 or amount > have:
                    raise AletheiaError(
                        "invalid_input",
                        f"change {i}: {src.name} does not hold that much {name} budget",
                    )
                setattr(after.budgets[src.id].limits, name, have - amount)
                setattr(
                    after.budgets[dst.id].limits,
                    name,
                    getattr(after.budgets[dst.id].limits, name) + amount,
                )
            problems = exp.check_allocations(after, {src.id, dst.id}, self.store)
            if problems:
                raise AletheiaError("invalid_input", f"change {i}: " + "; ".join(problems))
        else:
            raise AletheiaError(
                "invalid_input",
                f"change {i}: type is add_risk, retire_risk, change_estimate, "
                "add_evidence, driver_evidence, add_control, remove_control, move_risk, "
                "or move_budget",
            )

    def _condition_setting(
        self, condition: Condition, change: dict, decision_id: str, i: int
    ) -> ConditionSetting:
        """What a change {condition_id, band, months, starts_on?} sets: the
        condition held in at least `band` for `months` from `starts_on`, or
        from now."""
        band, months = change["band"], change["months"]
        if band not in condition.bands[1:]:
            raise AletheiaError(
                "invalid_input",
                f"change {i}: band is one of {condition.name}'s bands after the first "
                f"({', '.join(condition.bands[1:])})",
            )
        if isinstance(months, bool) or not isinstance(months, int) or not 0 < months <= 120:
            raise AletheiaError(
                "invalid_input", f"change {i}: months is how long it holds, 1 to 120"
            )
        start = self.store.clock()
        if change.get("starts_on"):
            try:
                start = _parse_date(change["starts_on"])
            except (TypeError, ValueError):
                raise AletheiaError(
                    "invalid_input", f"change {i}: starts_on is a date, such as 2027-01-31"
                ) from None
        return ConditionSetting(
            decision_id=decision_id,
            band=condition.bands.index(band),
            start=start,
            until=start + timedelta(days=months * 365.25 / 12),
        )

    # --- signals and jobs ----------------------------------------------------

    def _system(self, tx: Transaction, principal: str, type_: str, payload: dict) -> Entry:
        return tx.append(
            Entry(
                id=_new("led"),
                type=type_,  # type: ignore[arg-type]
                payload=payload,
                principal=principal,
                recorded_at=self.store.clock(),
            )
        )

    def ingest(
        self,
        source: str,
        scope_id: str,
        signals: list[dict],
        cursor: str | None = None,
        feed: str | None = None,
    ) -> dict:
        """Record what a connector saw. A signal already recorded is skipped.
        `cursor`, for signals from a publisher's `feed`, is the position they
        were read up to, recorded with them as for readings."""
        with self.store.transaction() as tx:
            if scope_id not in tx.state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {scope_id!r}")
            added = 0
            for raw in signals:
                signal = _parse(
                    Signal,
                    {
                        **raw,
                        "id": f"{source}:{raw.get('id')}",
                        "source": source,
                        "scope_id": scope_id,
                        "recorded_at": self.store.clock(),
                    },
                    "signal",
                )
                if signal.id in tx.state.signals:
                    continue
                self._system(
                    tx,
                    f"{CONNECTOR}:{source}",
                    "signal_recorded",
                    {"signal": signal.model_dump(mode="json")},
                )
                added += 1
            out = {"source": source, "received": len(signals), "new": added}
            if feed is not None:
                self._feed_read(tx, source, feed, cursor)
                out["cursor"] = cursor
        if feed is not None:
            self._mark_read(_cursor_key(source, feed))
        return out

    def _feed_read(self, tx: Transaction, source: str, feed: str, cursor: str | None) -> None:
        key = _cursor_key(source, feed)
        if cursor is not None and cursor != tx.state.feed_cursors.get(key):
            self._system(
                tx, f"{CONNECTOR}:{source}", "feed_read", {"source": key, "cursor": cursor}
            )

    def record_control_results(
        self, source: str, feed: str, results: list[dict], cursor: str | None = None
    ) -> dict:
        """Record a publisher's control results (connectors.nomos_control_results)
        and count every week that has ended as tests of the controls that name
        the publisher's control by `outside_ref` (control_results.py). Tests
        are observations and apply at once. A week is counted once for a
        publisher, and its tests are keyed by the week, so a rerun, or a
        result read again from a snapshot, counts nothing twice. A result that
        no active control names is counted in the answer and recorded as
        nothing."""
        from . import control_results as cr

        who = f"{CONNECTOR}:{source}"
        if not isinstance(results, list):
            raise AletheiaError("invalid_input", "results is a list")
        clean: list[dict] = []
        with self.store.transaction() as tx:
            for n, line in enumerate(results, 1):
                if not isinstance(line, dict) or not (
                    {"system", "control", "result", "since"} == set(line)
                    or {"system", "control", "retired_at"} == set(line)
                ):
                    raise AletheiaError(
                        "invalid_input",
                        f"result {n}: give system, control and result since, or retired_at",
                    )
                if "result" in line and line["result"] not in cr.RESULTS:
                    raise AletheiaError(
                        "invalid_input", f"result {n}: result is one of {', '.join(cr.RESULTS)}"
                    )
                field = "since" if "since" in line else "retired_at"
                try:
                    at = _parse_date(line[field]) if isinstance(line[field], str) else None
                except ValueError:
                    at = None
                if at is None or not all(
                    isinstance(line[k], str) and line[k] for k in ("system", "control")
                ):
                    raise AletheiaError(
                        "invalid_input", f"result {n}: system and control are names, {field} a time"
                    )
                clean.append(line | {field: at.isoformat()})
            results = clean
            if results:
                self._system(
                    tx,
                    who,
                    "control_results_read",
                    {"source": source, "feed": feed, "results": results},
                )
            self._feed_read(tx, source, feed, cursor)
            state = tx.state
            tracks = [t for t in state.outside_results.values() if t.source == source]
            named: dict[str, list[Control]] = {}
            for c in state.controls.values():
                risk = state.risks.get(c.risk_id)
                if (
                    c.outside_ref
                    and c.status == "active"
                    and c.planned_for is None
                    and risk is not None
                    and risk.status == "active"
                ):
                    named.setdefault(c.outside_ref, []).append(c)

            def controls_for(system: str, control: str) -> list[Control]:
                return [c for ref in cr.refs(source, system, control) for c in named.get(ref, [])]

            unmatched = {
                (x["system"], x["control"])
                for x in results
                if not controls_for(x["system"], x["control"])
            }
            start = state.results_counted_to.get(source)
            through = cr.counted_through(self.store.clock())
            weeks, recorded = [], []
            while start is not None and start + cr.WEEK <= through:
                counts: dict[str, list[int]] = {}
                for track in tracks:
                    result = cr.outcome(track, start)
                    if result is None:
                        continue
                    matched = [
                        c
                        for c in controls_for(track.system, track.control)
                        # Not a test of a control that was not yet in place.
                        if c.in_place_since is None or c.in_place_since < start + cr.WEEK
                    ]
                    if not matched:
                        unmatched.add((track.system, track.control))
                    for c in matched:
                        tally = counts.setdefault(c.id, [0, 0])
                        tally[0] += 1
                        tally[1] += result == "failed"
                for control_id, (tests, failures) in sorted(counts.items()):
                    control = tx.state.controls[control_id]
                    ref = f"{source}:{feed}:{start.date().isoformat()}"
                    if any(ev.source_ref == ref for ev in control.evidence):
                        continue
                    ev = Evidence(
                        id=_new("ev"),
                        factor="probability",
                        observations={"tests": tests, "failures": failures},
                        scale=exp.odds_now(tx.state, control),
                        in_bands=exp.bands_now(tx.state, control),
                        summary=(
                            f"{source} {feed}, week of {start.date().isoformat()}: "
                            f"{tests} checked as {control.outside_ref}, {failures} deviating"
                        ),
                        source_ref=ref,
                        submitted_by=who,
                        recorded_at=self.store.clock(),
                    )
                    self._system(
                        tx,
                        who,
                        "control_tested",
                        {
                            "control_id": control.id,
                            "risk_id": control.risk_id,
                            "evidence": [ev.model_dump(mode="json")],
                        },
                    )
                    recorded.append(
                        {
                            "control_id": control.id,
                            "week": start.date().isoformat(),
                            "tests": tests,
                            "failures": failures,
                        }
                    )
                weeks.append(start.date().isoformat())
                start += cr.WEEK
            if weeks:
                self._system(
                    tx,
                    who,
                    "control_results_counted",
                    {"source": source, "through": start.isoformat(), "weeks": weeks},
                )
            out = {
                "source": source,
                "received": len(results),
                "cursor": cursor,
                "weeks_counted": weeks,
                "tests_recorded": recorded,
                # Results that name no active control in place: read, and
                # recorded as nothing.
                "unmatched": len(unmatched),
            }
        self._mark_read(_cursor_key(source, feed))
        return out

    def _create_job(self, tx: Transaction, **fields) -> Job:
        job = Job(id=_new("job"), created_at=self.store.clock(), **fields)
        self._system(tx, SCHEDULER, "job_created", {"job": job.model_dump(mode="json")})
        return job

    def create_job(
        self, role: str, scope_id: str, question: str, risk_ids: list[str] | None = None
    ) -> dict:
        """Queue one job by hand (the scheduler does this for routine work)."""
        if role not in AGENT_WRITES:
            raise AletheiaError("invalid_input", f"role is one of {', '.join(AGENT_WRITES)}")
        if not question or not question.strip():
            raise AletheiaError("invalid_input", "a job needs a question")
        with self.store.transaction() as tx:
            if scope_id not in tx.state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {scope_id!r}")
            inside = tx.state.subtree(scope_id)
            for rid in risk_ids or []:
                if rid not in tx.state.risks or tx.state.risks[rid].scope_id not in inside:
                    raise AletheiaError("invalid_input", f"risk {rid!r} is not in that scope")
            job = self._create_job(
                tx,
                role=role,
                scope_id=scope_id,
                question=question.strip(),
                reason="requested by hand",
                risk_ids=risk_ids or [],
            )
            return {"job_id": job.id}

    def plan_jobs(self) -> dict:
        """Queue the routine work: new signals to read, and estimates that
        have had nothing new for too long."""
        with self.store.transaction() as tx:
            state, now = tx.state, self.store.clock()
            created: list[str] = []
            assigned = {sid for j in state.jobs.values() for sid in j.signal_ids}
            fresh: dict[str, list[str]] = {}
            for signal in sorted(state.signals.values(), key=lambda x: x.recorded_at):
                if signal.id not in assigned and signal.scope_id in state.scopes:
                    fresh.setdefault(signal.scope_id, []).append(signal.id)
            cap = state.settings.max_signals_per_job
            for scope_id, ids in sorted(fresh.items()):
                batch = ids[:cap]
                for role, question in (
                    (
                        "update",
                        "Do any of these signals bear on a risk already in the "
                        "register? Where one does, submit it as evidence.",
                    ),
                    (
                        "discovery",
                        "Do any of these signals reveal a risk that is not in the "
                        "register? Where one does, propose it.",
                    ),
                ):
                    job = self._create_job(
                        tx,
                        role=role,
                        scope_id=scope_id,
                        question=question,
                        reason="new signals",
                        signal_ids=batch,
                    )
                    created.append(job.id)

            horizon = timedelta(days=state.settings.stale_after_days)
            busy = {
                rid
                for j in state.jobs.values()
                if j.status in ("queued", "running")
                for rid in j.risk_ids
            }
            reviewed: dict[str, datetime] = {}
            for j in state.jobs.values():
                if j.role == "update" and j.status == "completed":
                    for rid in j.risk_ids:
                        reviewed[rid] = max(reviewed.get(rid, j.finished_at), j.finished_at)
            stale: dict[str, list[str]] = {}
            for risk in state.active_risks():
                last = max(
                    [
                        risk.created_at,
                        *(
                            ev.recorded_at
                            for ev in risk.evidence
                            if ev.submitted_by != escalation.ENGINE
                        ),
                    ]
                    + ([reviewed[risk.id]] if risk.id in reviewed else [])
                )
                if now - last >= horizon and risk.id not in busy:
                    stale.setdefault(risk.scope_id, []).append(risk.id)
            for scope_id, ids in sorted(stale.items()):
                job = self._create_job(
                    tx,
                    role="update",
                    scope_id=scope_id,
                    risk_ids=sorted(ids),
                    question="These estimates have had nothing new for a while. Look for "
                    "evidence that bears on each and submit what you find.",
                    reason="stale estimates",
                )
                created.append(job.id)
            return {"created": created}

    def start_job(self, job_id: str) -> Principal:
        """Mark a queued job as running and return the identity its agent uses."""
        with self.store.transaction() as tx:
            job = tx.state.jobs.get(job_id)
            if job is None:
                raise _not_found("job")
            if job.status != "queued":
                raise AletheiaError("conflict", f"this job is already {job.status}")
            self._system(tx, SCHEDULER, "job_started", {"job_id": job.id})
            return self.job_principal(job)

    @staticmethod
    def job_principal(job: Job) -> Principal:
        return Principal(id=f"agent:{job.role}:{job.id}", job_id=job.id, role=job.role)

    def principal_for_job(self, job_id: str) -> Principal:
        job = self.store.read().jobs.get(job_id)
        if job is None or job.status != "running":
            raise AletheiaError("not_permitted_for_tier", "this job is not running")
        return self.job_principal(job)

    def fail_job(self, job_id: str, reason: str) -> None:
        with self.store.transaction() as tx:
            job = tx.state.jobs.get(job_id)
            if job is not None and job.status in ("queued", "running"):
                self._system(tx, SCHEDULER, "job_failed", {"job_id": job_id, "reason": reason})

    def _job_view(self, job: Job) -> dict:
        return {
            "job_id": job.id,
            "role": job.role,
            "scope_id": job.scope_id,
            "status": job.status,
            "reason": job.reason,
            "question": job.question,
            "created_at": job.created_at.isoformat(),
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "report": job.report,
            "failure": job.failure,
            "ledger_refs": job.calls,
        }

    def list_jobs(self, principal: Principal, status: str | None = None) -> dict:
        """Platform agent runs, for the risk function and audit."""
        state = self.store.read()
        if not self._sees_all(state, principal):
            raise _not_found("job list")
        jobs = [j for j in state.jobs.values() if status is None or j.status == status]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return {"jobs": [self._job_view(j) for j in jobs]}

    def get_job(self, principal: Principal) -> dict:
        """The calling agent's assignment and its bounded context."""
        state = self.store.read()
        job = state.jobs.get(principal.job_id) if principal.job_id else None
        if job is None:
            raise _not_found("job; this tool is for platform agents")
        scope = state.scopes[job.scope_id]
        inside = state.subtree(scope.id)
        named = set(job.risk_ids)
        risks = [
            self._risk_summary(r) | {"in_question": r.id in named}
            for r in state.active_risks()
            if r.scope_id in inside and (not named or r.id in named or job.signal_ids)
        ]
        return {
            "job_id": job.id,
            "role": job.role,
            "status": job.status,
            "question": job.question,
            "scope": {"scope_id": scope.id, "name": scope.name},
            "risks": risks,
            "breaches": [
                self._breach_summary(state, state.breaches[bid])
                for bid in job.breach_ids
                if bid in state.breaches
            ],
            "may_brief": self._briefable(state, job) if job.role == "briefing" else [],
            "decisions": [
                {
                    "decision_id": d.id,
                    "untrusted_title": d.title,
                    "untrusted_description": d.description,
                    "risks_it_listed": [
                        state.risks[rid].spec.title for rid in d.risk_ids if rid in state.risks
                    ],
                }
                for did in job.decision_ids
                if (d := state.decisions.get(did)) is not None
            ],
            "loss_events": [
                self._loss_view(state, state.losses[eid])
                for eid in job.loss_event_ids
                if eid in state.losses
            ],
            "flags": [
                f for f in (state.calibration or {}).get("flags", []) if f["risk_id"] in named
            ],
            "signals": [
                {
                    "signal_id": sig.id,
                    "source": sig.source,
                    "kind": sig.kind,
                    "untrusted_title": sig.title,
                    "untrusted_body": sig.body,
                    "url": sig.url,
                    "observed_at": sig.observed_at.isoformat() if sig.observed_at else None,
                }
                for sid in job.signal_ids
                if (sig := state.signals.get(sid)) is not None
            ],
            "you_may_write_with": sorted(AGENT_WRITES[job.role]),
            "finish_with": "complete_job",
        }

    def complete_job(
        self,
        principal: Principal,
        summary: str,
        examined: list[str],
        findings: list[str],
        confidence: float,
        idempotency_key: str,
    ) -> dict:
        if principal.job_id is None:
            raise _not_found("job; this tool is for platform agents")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise AletheiaError("invalid_input", "confidence is between 0 and 1")
        if not isinstance(examined, list) or not isinstance(findings, list):
            raise AletheiaError("invalid_input", "examined and findings are lists")

        def run(tx, record):
            job = tx.state.jobs[principal.job_id]
            report = {
                "untrusted_summary": summary,
                "untrusted_examined": [str(x) for x in examined],
                "untrusted_findings": [str(x) for x in findings],
                "confidence": float(confidence),
            }
            result = {"job_id": job.id, "status": "completed", "calls_made": len(job.calls)}
            record("job_completed", {"job_id": job.id, "report": report}, result)
            return result

        return self._write(principal, idempotency_key, summary or "completed", run, "complete_job")

    # --- losses and calibration ----------------------------------------------

    def _loss_view(self, state: RegisterState, e: LossEvent) -> dict:
        return {
            "event_id": e.id,
            "kind": e.kind,
            "status": e.status,
            "scope_id": e.scope_id,
            "risk_id": e.risk_id,
            "risk": state.risks[e.risk_id].spec.title if e.risk_id else None,
            "occurred_at": e.occurred_at.isoformat(),
            "cost": _money(e.cost) if e.cost else None,
            "cost_to_others": _money(e.cost_to_others) if e.cost_to_others else None,
            "untrusted_summary": e.summary,
            "reported_by": e.reported_by,
            "decided_by": e.decided_by,
            # The band each condition linked to its risk was in when it happened.
            "in_bands": e.in_bands,
        }

    @staticmethod
    def _loss_evidence(risk: Risk, event: LossEvent, who: str, now: datetime) -> list[Evidence]:
        """What a confirmed loss or near miss tells each factor of its risk."""
        split = risk.priors.vulnerability is not None
        effects: list[tuple[str, dict]] = []
        if event.kind == "loss" or split:
            # With a vulnerability factor, frequency counts attempts.
            effects.append(("frequency", {"events": 1, "years": 0}))
        if split:
            effects.append(("vulnerability", {"trials": 1, "losses": int(event.kind == "loss")}))
        if event.kind == "loss" and event.cost and risk.priors.magnitude is not None:
            effects.append(("magnitude", {"costs": [event.cost]}))
        return [
            Evidence(
                id=_new("ev"),
                factor=factor,  # type: ignore[arg-type]
                observations=obs,
                summary=event.summary,
                source_ref=f"loss:{event.id}",
                submitted_by=who,
                recorded_at=now,
            )
            for factor, obs in effects
        ]

    def _confirm_effects(self, tx: Transaction, event: LossEvent, who: str) -> dict:
        """The payload a confirmed event adds to its ledger entry."""
        if event.risk_id is None:
            return {}
        risk = tx.state.risks[event.risk_id]
        evidence = self._loss_evidence(risk, event, who, self.store.clock())
        self._scale_evidence(tx.state, risk, evidence)
        out = {"risk_id": risk.id, "evidence": [ev.model_dump(mode="json") for ev in evidence]}
        # The band each condition linked to the risk was in when it happened,
        # from the readings then current and the decisions then holding it.
        in_bands = {}
        for _, c in exp.condition_links(tx.state, risk):
            band = c.band_on(event.occurred_at)
            if band is not None:
                in_bands[c.id] = c.bands[band]
        if in_bands:
            out["in_bands"] = in_bands
        return out

    def _after_confirmation(self, tx: Transaction, event: LossEvent) -> None:
        if event.risk_id is None:
            # A loss that matches no risk is a discovery failure: send it to
            # a discovery agent to work out what was missing.
            self._create_job(
                tx,
                role="discovery",
                scope_id=event.scope_id,
                loss_event_ids=[event.id],
                reason="a loss matched no risk",
                question="Something happened that no risk in the register covers. Work out "
                "what risk it reveals and propose it.",
            )

    def report_loss_event(
        self,
        principal: Principal,
        kind: str,
        occurred_on: str,
        summary: str,
        rationale: str,
        idempotency_key: str,
        risk_id: str | None = None,
        scope_id: str | None = None,
        cost: float | None = None,
        cost_to_others: float | None = None,
    ) -> dict:
        if kind not in ("loss", "near_miss"):
            raise AletheiaError("invalid_input", "kind is loss or near_miss")
        if cost_to_others is not None and (
            not _positive_amount(cost_to_others) or kind == "near_miss"
        ):
            raise AletheiaError("invalid_input", "cost_to_others is a positive amount, for a loss")
        if cost is not None and not _positive_amount(cost):
            raise AletheiaError("invalid_input", "cost must be a positive amount")
        if kind == "near_miss" and cost is not None:
            raise AletheiaError("invalid_input", "a near miss has no cost; record a loss instead")
        when = self._when(occurred_on, "occurred_on")

        def run(tx, record):
            state = tx.state
            now = self.store.clock()
            occurred = when
            if occurred > now and len(str(occurred_on)) == 10 and occurred.date() == now.date():
                occurred = now  # "today" means up to now, not the end of the day
            if occurred > now:
                raise AletheiaError("invalid_input", "occurred_on is in the future")
            if risk_id is not None:
                risk = self._risk(state, principal, risk_id)
                if risk.status != "active":
                    raise AletheiaError("conflict", "this risk has been retired")
                if scope_id not in (None, risk.scope_id):
                    raise AletheiaError("invalid_input", "that risk belongs to another scope")
                home = risk.scope_id
            elif scope_id is not None:
                home = self._scope(state, principal, scope_id).id
            else:
                raise AletheiaError(
                    "invalid_input",
                    "say which risk this belongs to, or which scope if it matches none",
                )
            # A person's own report needs no second person; an agent's does.
            confirmed = principal.human
            event = LossEvent(
                id=_new("loss"),
                kind=kind,
                scope_id=home,
                risk_id=risk_id,
                occurred_at=occurred,
                cost=float(cost) if cost is not None else None,
                cost_to_others=float(cost_to_others) if cost_to_others is not None else None,
                summary=summary or "",
                reported_by=principal.id,
                status="confirmed" if confirmed else "pending",
                decided_by=principal.id if confirmed else None,
                recorded_at=self.store.clock(),
            )
            result = {
                "event_id": event.id,
                "outcome": "applied" if confirmed else "pending_confirmation",
                "reason": (
                    "Reported by a person."
                    if confirmed
                    else "A person must confirm it before it updates anything: "
                    f"aletheia confirm-loss {event.id}"
                ),
                "matched_risk": risk_id,
            }
            payload = {"event": event.model_dump(mode="json")}
            if confirmed:
                payload |= self._confirm_effects(tx, event, principal.id)
            record("loss_reported", payload, result)
            if confirmed:
                self._after_confirmation(tx, event)
            return result

        return self._write(principal, idempotency_key, rationale, run, "report_loss_event")

    def _may_decide_loss(self, state: RegisterState, principal: Principal, scope_id: str) -> bool:
        owners = {state.scopes[x].owner for x in (scope_id, *state.ancestors(scope_id))}
        return principal.id in owners or "risk_function" in self._roles(state, principal)

    def decide_loss(self, principal: Principal, event_id: str, decision: str = "confirm") -> dict:
        """A person confirms that a reported event happened, or rejects it."""
        self._require_human(principal, "confirm a loss event")
        if decision not in ("confirm", "reject"):
            raise AletheiaError("invalid_input", "decision is confirm or reject")

        def run(tx, record):
            state = tx.state
            event = state.losses.get(event_id)
            if event is None or not self._may_decide_loss(state, principal, event.scope_id):
                raise _not_found("loss event awaiting you")
            if event.status != "pending":
                raise AletheiaError("conflict", f"this event was already {event.status}")
            status = "confirmed" if decision == "confirm" else "rejected"
            result = {"event_id": event.id, "status": status}
            payload = {"event_id": event.id, "status": status}
            if status == "confirmed":
                payload |= self._confirm_effects(tx, event, event.reported_by)
            record("loss_decided", payload, result)
            if status == "confirmed":
                self._after_confirmation(tx, tx.state.losses[event.id])
            return result

        return self._write(principal, f"{decision}-loss:{event_id}", f"{decision} {event_id}", run)

    def list_losses(self, principal: Principal, status: str | None = None) -> dict:
        state = self.store.read()
        rows = [
            self._loss_view(state, e)
            for e in sorted(state.losses.values(), key=lambda e: e.occurred_at, reverse=True)
            if (status is None or e.status == status)
            and self._can_see(state, principal, e.scope_id)
        ]
        return {"loss_events": rows}

    def calibrate(self) -> dict:
        """Score every source against outcomes, record the result, and send
        estimates that outcomes have surprised to a calibration agent."""
        with self.store.transaction() as tx:
            state, now = tx.state, self.store.clock()
            past = fold(self.store.entries(until=now - timedelta(days=365.25)))
            result = calibration.compute(state, now, past if past.scopes else None)
            self._system(tx, SCHEDULER, "calibration_updated", {"calibration": result})
            learned = links.learn(state, now)
            if learned:
                self._system(
                    tx,
                    SCHEDULER,
                    "links_learned",
                    {"learned": {cid: x.model_dump(mode="json") for cid, x in learned.items()}},
                )

            horizon = now - timedelta(days=state.settings.stale_after_days)
            recently = {
                rid
                for j in state.jobs.values()
                if j.role == "calibration" and j.created_at >= horizon
                for rid in j.risk_ids
            }
            flagged: dict[str, list[str]] = {}
            for flag in result["flags"]:
                risk = state.risks.get(flag["risk_id"])
                if risk and risk.status == "active" and risk.id not in recently:
                    ids = flagged.setdefault(risk.scope_id, [])
                    if risk.id not in ids:
                        ids.append(risk.id)
            jobs = [
                self._create_job(
                    tx,
                    role="calibration",
                    scope_id=scope_id,
                    risk_ids=sorted(ids),
                    reason="outcomes surprised these estimates",
                    question="What actually happened was unlikely under these risks' "
                    "starting estimates. Decide whether each estimate was wrong, and if "
                    "so challenge it with better ranges.",
                ).id
                for scope_id, ids in sorted(flagged.items())
            ]
            return {
                "sources_scored": len(result["sources"]),
                "flags": len(result["flags"]),
                "unmatched_events": len(result["unmatched_events"]),
                "jobs_created": jobs,
                # Conditions whose links have predicted no better than none.
                "links_flagged": sorted(
                    cid
                    for cid, x in learned.items()
                    if x.risks.get("flagged") or x.controls.get("flagged")
                ),
            }

    @staticmethod
    def _source_view(source: str, rec: dict) -> dict:
        tested = rec["ranges_tested"]
        return {
            "source": source,
            "risks_estimated": rec["risks_estimated"],
            "years_observed": round(rec["years_observed"], 2),
            "events": {
                "expected": round(rec["events_expected"], 2),
                "observed": rec["events_observed"],
                "ratio": round(rec["events_ratio"], 2) if rec["events_ratio"] is not None else None,
            },
            "ranges": {
                "tested": tested,
                "contained_the_outcome": rec["ranges_hit"],
                "claimed": round(rec["coverage_expected"] / tested, 3) if tested else None,
                "achieved": round(rec["ranges_hit"] / tested, 3) if tested else None,
            },
            "judgements": {
                "scored": rec["judgements_scored"],
                "log_gain": round(rec["judgement_log_gain"], 3),
            },
            "weight_given_to_its_judgements": round(rec["judged_weight"], 3),
            "confidence_given_to_its_ranges": round(rec["range_factor"], 3),
        }

    def get_calibration(
        self, principal: Principal, source: str | None = None, scope_id: str | None = None
    ) -> dict:
        """How estimates have held up against outcomes: for one source, or
        for a scope and everything beneath it."""
        state = self.store.read()
        cal = state.calibration
        if cal is None:
            raise AletheiaError("not_found", "no calibration has been run yet")
        if (source is None) == (scope_id is None):
            raise AletheiaError("invalid_input", "give a source or a scope_id, one of them")
        if source is not None:
            me = calibration.source_of(principal.id)
            if source != me and not self._sees_all(state, principal):
                raise _not_found("source")
            rec = cal["sources"].get(source)
            if rec is None:
                raise _not_found("source")
            return {"as_of": cal["as_of"], **self._source_view(source, rec)}

        scope = self._scope(state, principal, scope_id)
        inside = state.subtree(scope.id)
        involved = {
            calibration.source_of(who)
            for r in state.risks.values()
            if r.scope_id in inside
            for who in [
                r.estimated_by,
                *(ev.submitted_by for ev in r.evidence if ev.kind == "judged"),
            ]
            if who
        }
        check = cal["scopes"].get(scope.id, {"realised_12m": 0.0, "predicted": None})
        predicted = check["predicted"]
        return {
            "as_of": cal["as_of"],
            "scope_id": scope.id,
            "scope": scope.name,
            "realised_loss_last_12_months": _money(check["realised_12m"]),
            "predicted_a_year_ago": (
                {
                    "eal": _money(predicted["eal"]),
                    "tail": _money(predicted["tail"]),
                    "share_of_predicted_years_no_worse": round(predicted["percentile"], 3),
                }
                if predicted
                else None
            ),
            "flagged_estimates": [
                f | {"title": state.risks[f["risk_id"]].spec.title}
                for f in cal["flags"]
                if f["scope_id"] in inside
            ],
            "events_matching_no_risk": [
                u for u in cal["unmatched_events"] if u["scope_id"] in inside
            ],
            "sources": [
                self._source_view(src, cal["sources"][src])
                for src in sorted(involved)
                if src in cal["sources"]
            ],
        }

    def challenge_estimate(
        self,
        principal: Principal,
        risk_id: str,
        rationale: str,
        idempotency_key: str,
        ranges: dict | None = None,
        evidence_id: str | None = None,
    ) -> dict:
        """Object to a risk's starting ranges (offering better ones) or to a
        judgement on it. The owner decides. Observed evidence cannot be
        challenged: it is what happened."""
        if (ranges is None) == (evidence_id is None):
            raise AletheiaError(
                "invalid_input",
                "give restated ranges, or the evidence_id of a judgement, one of them",
            )

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
            fields: dict[str, Any] = {}
            if ranges is not None:
                if (
                    not isinstance(ranges, dict)
                    or not ranges
                    or not set(ranges) <= {"frequency", "vulnerability", "magnitude"}
                ):
                    raise AletheiaError(
                        "invalid_input",
                        "ranges gives a new range for frequency, vulnerability, or magnitude",
                    )
                spec = _parse(RiskSpec, risk.spec.model_dump() | ranges, "ranges")
                inference.priors_from_spec(spec, state.settings)
                fields = {"kind": "estimate", "ranges": {f: getattr(spec, f) for f in ranges}}
            else:
                ev = next((e for e in risk.evidence if e.id == evidence_id), None)
                if ev is None:
                    raise _not_found("evidence on this risk")
                if ev.kind == "observed":
                    raise AletheiaError(
                        "not_permitted_for_tier",
                        "observed evidence is what happened and cannot be challenged; if it "
                        "was recorded wrongly, raise it with the risk function",
                    )
                fields = {"kind": "withdrawal", "evidence_id": evidence_id}
            proposal = Proposal(
                id=_new("prop"),
                scope_id=risk.scope_id,
                risk_id=risk.id,
                reason=rationale,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=self.store.clock(),
                **fields,
            )
            result = {
                "outcome": "proposed",
                "reason": "A challenge is decided by the risk's owner.",
                "proposal_id": proposal.id,
                "awaiting": state.scopes[risk.scope_id].owner,
            }
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "challenge_estimate")

    def _accept_challenge(self, state, proposal: Proposal, amendments, record) -> dict:
        if amendments:
            raise AletheiaError("invalid_input", "a challenge is accepted or rejected as it stands")
        risk = state.risks[proposal.risk_id]
        after = state.model_copy(deep=True)
        payload: dict[str, Any] = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "kind": proposal.kind,
            "risk_id": risk.id,
        }
        if proposal.kind == "withdrawal":
            if all(ev.id != proposal.evidence_id for ev in risk.evidence):
                raise AletheiaError("conflict", "that judgement is no longer on the risk")
            after.risks[risk.id].evidence = [
                ev for ev in risk.evidence if ev.id != proposal.evidence_id
            ]
            payload["evidence_id"] = proposal.evidence_id
        else:
            spec = _parse(
                RiskSpec,
                risk.spec.model_dump() | {f: r.model_dump() for f, r in proposal.ranges.items()},
                "ranges",
            )
            factor = calibration.range_factor(
                state.calibration, calibration.source_of(proposal.proposed_by)
            )
            fresh, pooled = self._starting_priors(
                state,
                spec,
                factor,
                exclude=risk.id,
                restated=proposal.ranges,
                previous=risk.pooled,
            )
            # Only the restated factors start over; the evidence all still counts.
            priors = risk.priors.model_copy(update={f: getattr(fresh, f) for f in proposal.ranges})
            after.risks[risk.id].spec, after.risks[risk.id].priors = spec, priors
            payload |= {"spec": spec.model_dump(mode="json"), "priors": priors.model_dump()}
            payload["pooled"] = pooled
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "risk_id": risk.id,
            "effect": self._effect_on(state, after, risk.scope_id),
        }
        record("proposal_decided", payload, result)
        return result

    # --- re-pooling --------------------------------------------------------------

    @staticmethod
    def _repool(
        state: RegisterState, risk: Risk, factors=None
    ) -> tuple[Beliefs, dict | None, dict]:
        """What the risk's starting estimate would be if it were pooled with
        its reference class as the class is now, keeping the estimator's own
        stated belief. Returns the priors, the pooling record, and for each
        factor whose class has moved since, what it held then and now."""
        before = pooling.by_factor(risk.pooled)
        record = dict(before)
        updates, moved = {}, {}
        for f in ("frequency", "vulnerability", "magnitude"):
            current = getattr(risk.priors, f)
            if current is None or (factors is not None and f not in factors):
                continue
            old = before.get(f)
            stated = type(current)(**old["stated_prior"]) if old else current
            new, made = pooling.pooled(state, risk.spec, f, stated, exclude=risk.id)
            if _class_signature(made) == _class_signature(old):
                continue
            moved[f] = {"then": _class_summary(old), "now": _class_summary(made)}
            updates[f] = new
            if made:
                record[f] = made
            else:
                record.pop(f, None)
        return risk.priors.model_copy(update=updates), record or None, moved

    @staticmethod
    def _repool_effect(risk: Risk, priors: Beliefs) -> dict:
        """The risk's current estimate, and what it would be re-pooled, for
        the factors that would change."""
        now = inference.summarize(inference.current_beliefs(risk))
        after = inference.summarize(
            inference.current_beliefs(risk.model_copy(update={"priors": priors}))
        )
        return {
            f: {"now": now[f], "if_repooled": after[f]}
            for f in after
            if getattr(priors, f) != getattr(risk.priors, f)
        }

    def propose_repool(
        self,
        principal: Principal,
        risk_id: str,
        rationale: str,
        idempotency_key: str,
        factors: list[str] | None = None,
    ) -> dict:
        """Propose that a risk's starting estimate be pooled again with its
        reference class, as the class is now (DESIGN 5.2). The estimator's own
        stated belief is kept and the risk's evidence still counts; only what
        the class contributes changes. The owner decides."""
        if factors is not None and (
            not isinstance(factors, list)
            or not factors
            or not set(factors) <= {"frequency", "vulnerability", "magnitude"}
        ):
            raise AletheiaError(
                "invalid_input", "factors lists frequency, vulnerability or magnitude"
            )

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
            priors, _, moved = self._repool(state, risk, factors)
            if not moved:
                raise AletheiaError(
                    "conflict",
                    "its reference class has not changed since its starting estimate was set"
                    + (" for those factors" if factors else ""),
                )
            proposal = Proposal(
                id=_new("prop"),
                kind="repool",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                change={"factors": sorted(moved)},
                reason=rationale,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=self.store.clock(),
            )
            result = {
                "outcome": "proposed",
                "reason": "Re-pooling is decided by the risk's owner.",
                "proposal_id": proposal.id,
                "awaiting": state.scopes[risk.scope_id].owner,
                "class_since": moved,
                "would_change": self._repool_effect(risk, priors),
            }
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "propose_repool")

    def _accept_repool(self, state, proposal: Proposal, amendments, record) -> dict:
        if amendments:
            raise AletheiaError("invalid_input", "re-pooling is accepted or rejected as it stands")
        risk = state.risks[proposal.risk_id]
        if risk.status != "active":
            raise AletheiaError("conflict", "this risk has been retired")
        # The class as it is when the owner accepts, not when it was proposed.
        priors, pooled, moved = self._repool(state, risk, proposal.change["factors"])
        if not moved:
            raise AletheiaError(
                "conflict", "the starting estimate already reflects its class as it is now"
            )
        after = state.model_copy(deep=True)
        after.risks[risk.id].priors, after.risks[risk.id].pooled = priors, pooled
        payload = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "kind": "repool",
            "risk_id": risk.id,
            "spec": risk.spec.model_dump(mode="json"),
            "priors": priors.model_dump(),
            "pooled": pooled,
        }
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "risk_id": risk.id,
            "factors": sorted(moved),
            "effect": self._effect_on(state, after, risk.scope_id),
        }
        record("proposal_decided", payload, result)
        return result

    # --- decisions -----------------------------------------------------------

    _DECISION_CHANGES = (
        "add_risk",
        "retire_risk",
        "change_estimate",
        "add_control",
        "remove_control",
        "set_condition",
    )

    def _decision_effects(
        self,
        state: RegisterState,
        principal: Principal,
        scope: Scope,
        changes,
        gain: Range | None = None,
        decision_id: str = "",
    ) -> tuple[RegisterState, list[dict]]:
        """The register as it would be if the decision were taken, and its
        effect on the deciding scope and every scope above it. With an
        expected gain, each scope's row also weighs the gain against the
        loss the decision adds there, trial by trial (DESIGN 10.5)."""
        if not changes or not isinstance(changes, list):
            raise AletheiaError("invalid_input", "a decision lists at least one change")
        after = copy.deepcopy(state)
        for i, change in enumerate(changes):
            kind = change.get("type") if isinstance(change, dict) else None
            if kind not in self._DECISION_CHANGES:
                raise AletheiaError(
                    "invalid_input",
                    f"change {i}: type is one of {', '.join(self._DECISION_CHANGES)}",
                )
            try:
                if kind == "add_risk":
                    target = change["risk"].get("scope_id")
                elif kind == "remove_control":
                    held = after.controls.get(change["control_id"])
                    if held is None:
                        raise _not_found("control")
                    target = self._risk(after, principal, held.risk_id).scope_id
                elif kind == "set_condition":
                    condition = after.conditions.get(str(change["condition_id"]))
                    if condition is None:
                        raise _not_found("condition")
                    # A decision may set a condition of its own scope or below.
                    if condition.scope_id not in after.subtree(scope.id):
                        raise AletheiaError(
                            "invalid_input",
                            f"change {i}: a decision sets conditions held by its own "
                            f"scope ({scope.name}) or below",
                        )
                    target = scope.id
                else:
                    target = self._risk(after, principal, change["risk_id"]).scope_id
            except (KeyError, AttributeError):
                raise AletheiaError("invalid_input", f"change {i} is incomplete") from None
            if target != scope.id:
                raise AletheiaError(
                    "invalid_input",
                    f"change {i}: a decision changes risks its own scope owns ({scope.name})",
                )
            try:
                self._apply_hypothetical(after, principal, change, i)
            except KeyError as e:
                raise AletheiaError(
                    "invalid_input", f"change {i}: missing field {e.args[0]!r}"
                ) from None
        t0 = exp.Trials(state, self.store)
        t1 = exp.Trials(after, _ReadThrough(self.store))
        gains = (
            simulation.simulate_gain(decision_id, gain, state.settings)
            if gain is not None
            else None
        )
        rows = []
        for sid in [scope.id, *state.ancestors(scope.id)]:
            row = {
                "scope_id": sid,
                "name": state.scopes[sid].name,
                "before": self._scope_view(state, t0, sid),
                "after": self._scope_view(after, t1, sid),
            }
            if gains is not None:
                row["weighing"] = self._weighing(
                    gains,
                    exp.scope_exposure(state, t0, sid),
                    exp.scope_exposure(after, t1, sid),
                )
            rows.append(row)
        return after, rows

    @staticmethod
    def _weighing(gains, before, after) -> dict:
        """A decision's gain beside the loss it adds to one scope, in the same
        simulated years; the added expected and tail loss are in the row
        beside it. Side by side for the owner's judgement: nothing here is
        netted, and budgets stay limits on loss."""
        added = after.loss - before.loss
        mean_gain, mean_added = float(gains.mean()), float(added.mean())
        return {
            "expected_gain": _money(mean_gain),
            "gain_in_a_poor_year": _money(float(np.percentile(gains, 5))),
            "chance_gain_falls_short": _p(float((gains < added).mean())),
            "added_loss_per_unit_of_gain": (
                round(mean_added / mean_gain, 3) if mean_gain > 0 else None
            ),
        }

    @staticmethod
    def _prepared(changes: list, scope: Scope, title: str) -> list[dict]:
        """A decision's changes as they will be recorded. A risk it creates
        belongs to the deciding scope and arises from the decision unless it
        says otherwise, and is given its id now, so that the effect predicted
        when the decision is proposed is the effect it has when taken."""
        out = []
        for change in changes:
            if isinstance(change, dict) and change.get("type") == "add_risk":
                risk = dict(change.get("risk") or {})
                risk.setdefault("scope_id", scope.id)
                if risk.setdefault("origin", "endogenous") == "endogenous":
                    risk.setdefault("arises_from", f"decision: {title}")
                change = {**change, "risk": risk, "risk_id": _new("risk")}
            elif isinstance(change, dict) and change.get("type") == "add_control":
                change = {**change, "control_id": _new("ctl")}
            out.append(change)
        return out

    def _evaluation_view(
        self, state: RegisterState, principal: Principal, rows: list[dict]
    ) -> list:
        out = []
        for row in rows:
            if not self._can_see(state, principal, row["scope_id"]):
                continue
            b, a = row["before"], row["after"]
            out.append(
                {
                    "scope_id": row["scope_id"],
                    "name": row["name"],
                    "added_expected_loss": _money(int(a["eal"]) - int(b["eal"])),
                    "added_tail_loss": _money(int(a["tail"]) - int(b["tail"])),
                    "eal": {"before": b["eal"], "after": a["eal"]},
                    "tail": {"before": b["tail"], "after": a["tail"]},
                    "budget_state": {"before": b["budget_state"], "after": a["budget_state"]},
                    "limits_after": a["limits"],
                }
                | ({"weighing": row["weighing"]} if "weighing" in row else {})
            )
        return out

    @staticmethod
    def _gain_view(gain: Range | None) -> dict | None:
        if gain is None:
            return None
        return {
            "low": _money(gain.low),
            "high": _money(gain.high),
            "most_likely": _money(gain.most_likely) if gain.most_likely is not None else None,
            "confidence": gain.confidence,
        }

    @staticmethod
    def _warnings(rows: list[dict]) -> list[str]:
        out = []
        for row in rows:
            was, now = row["before"]["budget_state"], row["after"]["budget_state"]
            if was != now and now in ("warning", "breached"):
                out.append(f"would move {row['name']} from {was} to {now}")
            elif now == "breached":
                out.append(f"{row['name']} is already over budget and this adds to it")
        return out

    def propose_decision(
        self,
        principal: Principal,
        scope_id: str,
        title: str,
        changes: list[dict],
        rationale: str,
        idempotency_key: str,
        description: str = "",
        expected_gain: dict | None = None,
    ) -> dict:
        if not title or not title.strip():
            raise AletheiaError("invalid_input", "a decision needs a title")
        gain = _parse(Range, expected_gain, "expected_gain") if expected_gain is not None else None

        def run(tx, record):
            state = tx.state
            scope = self._scope(state, principal, scope_id)
            listed = self._prepared(
                changes if isinstance(changes, list) else [], scope, title.strip()
            )
            decision_id = _new("dec")
            _, rows = self._decision_effects(state, principal, scope, listed, gain, decision_id)
            decision = Decision(
                id=decision_id,
                scope_id=scope.id,
                title=title.strip(),
                description=description or "",
                changes=listed,
                expected_gain=gain,
                proposed_by=principal.id,
                created_at=self.store.clock(),
                evaluation_when_proposed=rows,
            )
            result = {
                "decision_id": decision.id,
                "status": "proposed",
                "awaiting": scope.owner,
                "expected_gain": self._gain_view(gain),
                "effect": self._evaluation_view(state, principal, rows),
                "warnings": self._warnings(rows),
            }
            record("decision_proposed", {"decision": decision.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def _decision(self, state: RegisterState, principal: Principal, decision_id: str) -> Decision:
        d = state.decisions.get(decision_id) if isinstance(decision_id, str) else None
        if d is None or not self._can_see(state, principal, d.scope_id):
            raise _not_found("decision")
        return d

    def decide_decision(
        self,
        principal: Principal,
        decision_id: str,
        decision: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """The owner takes or declines a proposed decision. Taking it applies
        its changes to the register. The engine warns; it does not block."""
        if decision not in ("take", "decline"):
            raise AletheiaError("invalid_input", "decision is take or decline")

        def run(tx, record):
            state = tx.state
            d = self._decision(state, principal, decision_id)
            scope = state.scopes[d.scope_id]
            self._require_owner(scope, principal, "take or decline this decision")
            if d.status != "proposed":
                raise AletheiaError("conflict", f"this decision was already {d.status}")
            if decision == "decline":
                result = {"decision_id": d.id, "status": "declined"}
                record("decision_decided", {"decision_id": d.id, "status": "declined"}, result)
                return result
            try:
                # Evaluated afresh: the register may have moved since it was proposed.
                _, rows = self._decision_effects(
                    state, principal, scope, d.changes, d.expected_gain, d.id
                )
            except AletheiaError as e:
                raise AletheiaError(
                    "conflict",
                    f"the register has changed since this was proposed: {e.message}",
                ) from None
            now = self.store.clock()
            factor = calibration.range_factor(
                state.calibration, calibration.source_of(d.proposed_by)
            )
            risks, retired, restated = [], [], []
            controls, controls_removed, conditions_set = [], [], []
            for change in d.changes:
                if change["type"] == "add_risk":
                    spec = _parse(RiskSpec, change["risk"], "risk")
                    priors, pooled = self._starting_priors(state, spec, factor)
                    risks.append(
                        Risk(
                            id=change["risk_id"],
                            spec=spec,
                            priors=priors,
                            pooled=pooled,
                            created_at=now,
                            estimated_by=d.proposed_by,
                            estimated_at=now,
                            decision_id=d.id,
                        )
                    )
                elif change["type"] == "retire_risk":
                    retired.append(change["risk_id"])
                elif change["type"] == "add_control":
                    controls.append(
                        self._build_control(
                            state,
                            state.risks[change["risk_id"]],
                            change["control"],
                            change["control_id"],
                            d.proposed_by,
                            "control",
                        )
                    )
                elif change["type"] == "remove_control":
                    controls_removed.append(change["control_id"])
                elif change["type"] == "set_condition":
                    condition = state.conditions[change["condition_id"]]
                    setting = self._condition_setting(condition, change, d.id, 0)
                    conditions_set.append(
                        {"condition_id": condition.id, "setting": setting.model_dump(mode="json")}
                    )
                else:
                    risk = state.risks[change["risk_id"]]
                    fields = {
                        f: change[f]
                        for f in ("frequency", "vulnerability", "magnitude")
                        if f in change
                    }
                    spec = _parse(RiskSpec, risk.spec.model_dump() | fields, "ranges")
                    fresh, pooled = self._starting_priors(
                        state, spec, factor, exclude=risk.id, restated=fields, previous=risk.pooled
                    )
                    priors = risk.priors.model_copy(update={f: getattr(fresh, f) for f in fields})
                    restated.append(
                        {
                            "risk_id": risk.id,
                            "spec": spec.model_dump(mode="json"),
                            "priors": priors.model_dump(),
                            "pooled": pooled,
                        }
                    )
            result = {
                "decision_id": d.id,
                "status": "taken",
                "risks_created": [r.id for r in risks],
                "risks_retired": retired,
                "controls_added": [c.id for c in controls],
                "controls_removed": controls_removed,
                "conditions_set": [
                    {
                        "condition_id": x["condition_id"],
                        "band": state.conditions[x["condition_id"]].bands[x["setting"]["band"]],
                        "until": x["setting"]["until"][:10],
                    }
                    for x in conditions_set
                ],
                "estimates_restated": [r["risk_id"] for r in restated],
                "effect": self._evaluation_view(state, principal, rows),
                "warnings": self._warnings(rows),
            }
            record(
                "decision_decided",
                {
                    "decision_id": d.id,
                    "status": "taken",
                    "evaluation": rows,
                    "risks": [r.model_dump(mode="json") for r in risks],
                    "retired": retired,
                    "controls": [c.model_dump(mode="json") for c in controls],
                    "controls_removed": controls_removed,
                    "conditions_set": conditions_set,
                    "restated": restated,
                },
                result,
            )
            # A decision is a prompt to look for the risks nobody listed.
            self._create_job(
                tx,
                role="discovery",
                scope_id=d.scope_id,
                decision_ids=[d.id],
                reason="a decision was taken",
                question="This decision has been taken. Does it create risks that are "
                "not in the register? Where it does, propose them.",
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def record_decision_outcome(
        self,
        principal: Principal,
        decision_id: str,
        realised_gain: float,
        rationale: str,
        idempotency_key: str,
        notes: str = "",
    ) -> dict:
        """What a decision actually gained. Scored against its expected gain
        the next time sources are calibrated."""
        if not isinstance(realised_gain, (int, float)) or isinstance(realised_gain, bool):
            raise AletheiaError("invalid_input", "realised_gain is an amount")

        def run(tx, record):
            state = tx.state
            d = self._decision(state, principal, decision_id)
            self._require_owner(state.scopes[d.scope_id], principal, "record its outcome")
            if d.status != "taken":
                raise AletheiaError("conflict", "only a decision that was taken has an outcome")
            result = {"decision_id": d.id, "realised_gain": _money(realised_gain)}
            record(
                "decision_outcome_recorded",
                {"decision_id": d.id, "realised_gain": float(realised_gain), "notes": notes or ""},
                result,
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    def _decision_summary(self, d: Decision) -> dict:
        return {
            "decision_id": d.id,
            "scope_id": d.scope_id,
            "untrusted_title": d.title,
            "status": d.status,
            "proposed_by": d.proposed_by,
            "decided_by": d.decided_by,
            "created_at": d.created_at.isoformat(),
            "decided_at": d.decided_at.isoformat() if d.decided_at else None,
        }

    def list_decisions(
        self, principal: Principal, scope_id: str | None = None, status: str | None = None
    ) -> dict:
        state = self.store.read()
        inside = None
        if scope_id is not None:
            inside = state.subtree(self._scope(state, principal, scope_id).id)
        rows = [
            self._decision_summary(d)
            for d in sorted(state.decisions.values(), key=lambda d: d.created_at, reverse=True)
            if (status is None or d.status == status)
            and (inside is None or d.scope_id in inside)
            and self._can_see(state, principal, d.scope_id)
        ]
        return {"decisions": rows}

    def compare_decisions(self, principal: Principal, decision_ids: list[str]) -> dict:
        """Several decisions side by side, each with its gain weighed against
        the loss it adds at its own scope and above (DESIGN 10.5). One not
        yet taken is evaluated against the register as it is now, so that
        alternatives are compared on the same footing; one taken, as it was
        when taken. Nothing is netted or ranked: the choice is the owner's."""
        if (
            not isinstance(decision_ids, list)
            or not 2 <= len(decision_ids) <= 6
            or len(set(decision_ids)) != len(decision_ids)
        ):
            raise AletheiaError("invalid_input", "compare two to six different decisions")
        state = self.store.read()
        out = []
        for decision_id in decision_ids:
            d = self._decision(state, principal, decision_id)
            row = self._decision_summary(d) | {"expected_gain": self._gain_view(d.expected_gain)}
            if d.status == "taken":
                row["evaluated"] = "when taken"
                row["effect"] = self._evaluation_view(state, principal, d.evaluation_when_taken)
            else:
                row["evaluated"] = "now"
                try:
                    _, rows = self._decision_effects(
                        state, principal, state.scopes[d.scope_id], d.changes, d.expected_gain, d.id
                    )
                    row["effect"] = self._evaluation_view(state, principal, rows)
                    row["warnings"] = self._warnings(rows)
                except AletheiaError as e:
                    row["no_longer_applies"] = e.message
            out.append(row)
        return {
            "decisions": out,
            "note": (
                "Gain and added loss are shown side by side, never netted; budgets "
                "limit loss alone. The gain is taken as independent of the losses."
            ),
        }

    def get_decision(self, principal: Principal, decision_id: str) -> dict:
        """A decision, what it was expected to do when proposed and when
        taken, and what has happened since."""
        state = self.store.read()
        d = self._decision(state, principal, decision_id)
        out = self._decision_summary(d) | {
            "untrusted_description": d.description,
            "changes": d.changes,
            "expected_gain": self._gain_view(d.expected_gain),
            "expected_when_proposed": self._evaluation_view(
                state, principal, d.evaluation_when_proposed
            ),
            "expected_when_taken": self._evaluation_view(state, principal, d.evaluation_when_taken),
        }
        if d.status == "proposed":
            scope = state.scopes[d.scope_id]
            try:
                _, rows = self._decision_effects(
                    state, principal, scope, d.changes, d.expected_gain, d.id
                )
                out["if_taken_now"] = self._evaluation_view(state, principal, rows)
                out["warnings"] = self._warnings(rows)
            except AletheiaError as e:
                out["no_longer_applies"] = e.message
        if d.status == "taken":
            trials = exp.Trials(state, self.store)
            losses = [
                e
                for e in state.losses.values()
                if e.status == "confirmed" and e.kind == "loss" and e.risk_id in d.risk_ids
            ]
            out["since_taken"] = {
                "risks": [
                    self._risk_summary(state.risks[rid])
                    | {
                        "eal": _money(trials.risk(rid).loss.mean())
                        if trials.risk(rid).loss is not None
                        else None
                    }
                    for rid in d.risk_ids
                    if state.risks[rid].status == "active"
                ],
                "losses_on_its_risks": {
                    "count": len(losses),
                    "total": _money(sum(e.cost or 0.0 for e in losses)),
                },
                "realised_gain": _money(d.realised_gain) if d.realised_gain is not None else None,
                "gain_was_within_the_expected_range": (
                    d.expected_gain.low <= d.realised_gain <= d.expected_gain.high
                    if d.expected_gain is not None and d.realised_gain is not None
                    else None
                ),
                "untrusted_outcome_notes": d.outcome_notes,
            }
        return out

    # --- the world model: evidence about drivers -----------------------------

    def _driver_tier(
        self, state: RegisterState, after: RegisterState, has_source: bool, now: datetime
    ) -> tuple[bool, str]:
        """Whether a judgement about a driver may be applied without the risk
        function. A driver reaches every scope with a risk linked to it, so
        the test is made at the company level and against every budget."""
        s = state.settings
        if not has_source:
            return False, "No source is attached, so the risk function decides."
        root = state.root()
        cache = _ReadThrough(self.store)
        cutoff = now - timedelta(days=s.materiality_window_days)
        baseline = after.model_copy(deep=True)
        for holder in [*baseline.risks.values(), *baseline.drivers.values()]:
            holder.evidence = [
                ev for ev in holder.evidence if not (ev.auto_applied and ev.recorded_at >= cutoff)
            ]
        t_base, t_after, t_now = (
            exp.Trials(baseline, cache),
            exp.Trials(after, cache),
            exp.Trials(state, self.store),
        )
        e0 = exp.scope_exposure(baseline, t_base, root.id)
        e1 = exp.scope_exposure(after, t_after, root.id)
        for name, was, now_ in (("expected", e0.eal, e1.eal), ("tail", e0.tail, e1.tail)):
            moved = abs(now_ - was) / max(was, 1.0)
            if moved >= s.materiality:
                return False, (
                    f"Moves the company's {name} loss by {moved:.1%} counting everything "
                    f"applied without an owner in the last {s.materiality_window_days:g} "
                    f"days, at or above the {s.materiality:.0%} threshold."
                )
        for scope_id in sorted(state.budgets):
            was = exp.budget_status(state, exp.scope_exposure(state, t_now, scope_id))["state"]
            new = exp.budget_status(after, exp.scope_exposure(after, t_after, scope_id))["state"]
            if was != new:
                return False, f"Would move {state.scopes[scope_id].name} from {was} to {new}."
        return True, "Below the materiality threshold, sourced, and no budget state changes."

    def submit_driver_evidence(
        self,
        principal: Principal,
        driver_id: str,
        kind: str,
        summary: str,
        rationale: str,
        idempotency_key: str,
        observations: dict | None = None,
        likelihood_ratio: float | None = None,
        threshold: float | None = None,
        reasoning: str | None = None,
        source: dict | None = None,
        confidence: float | None = None,
    ) -> dict:
        """Evidence about how likely a driver is. Observed: in how many of some
        number of years the condition was present. Judged: what a piece of
        information says about its probability."""
        source = source if isinstance(source, dict) else {}
        if kind not in ("observed", "judged"):
            raise AletheiaError("invalid_input", "kind is observed or judged")

        def run(tx, record):
            state = tx.state
            d = state.drivers.get(driver_id) if isinstance(driver_id, str) else None
            if d is None:
                raise _not_found("driver")
            if d.prior is None:
                raise AletheiaError(
                    "invalid_input",
                    f"{d.name} is held as a fixed number; the risk function must give it "
                    "a range before evidence can update it",
                )
            ref, derived = source.get("ref"), source.get("derived_from")
            if ref and any(ev.source_ref == ref for ev in d.evidence):
                raise AletheiaError(
                    "conflict", "evidence from this source is already recorded for this driver"
                )
            if derived and any(ev.source_ref == derived for ev in d.evidence):
                raise AletheiaError(
                    "conflict", "this derives from a source already counted for this driver"
                )
            ev = self._driver_evidence(
                state,
                principal,
                kind,
                summary,
                source,
                observations,
                likelihood_ratio,
                threshold,
                reasoning,
                confidence,
            )
            waiting = [
                p
                for p in state.proposals.values()
                if p.status == "pending"
                and p.kind == "driver_evidence"
                and p.driver_id == d.id
                and p.proposed_by == principal.id
                and ref
                and any(e.source_ref == ref for e in p.evidence)
            ]
            if waiting:
                raise AletheiaError(
                    "conflict",
                    f"your evidence from this source is already waiting for the risk "
                    f"function in {waiting[0].id}; it can amend it when deciding",
                )
            now = self.store.clock()
            after = state.model_copy(deep=True)
            after.drivers[d.id].evidence.append(ev)
            # Fitting now surfaces a judgement the belief cannot take.
            belief = inference.driver_belief(after.drivers[d.id])
            auto, reason = True, "Observed evidence is applied at any size."
            if kind == "judged":
                auto, reason = self._driver_tier(state, after, bool(ref), now)
                if auto:
                    auto, why = self._earned(state, principal, "submit_driver_evidence")
                    reason = reason if auto else why
                if not auto:
                    ev.auto_applied = False
            root = state.root()
            result: dict[str, Any] = {
                "outcome": "applied" if auto else "proposed",
                "reason": reason,
                "driver_id": d.id,
                "probability": {
                    "before": self._probability_summary(inference.driver_belief(d))["mean"],
                    "after": self._probability_summary(belief)["mean"],
                },
                "probability_moves": self._probability_moves(inference.driver_belief(d), belief),
            }
            if self._can_see(state, principal, root.id):
                result["effect_on_the_company"] = self._effect_on(state, after, root.id)
            if auto:
                result["evidence_ids"] = [ev.id]
                record(
                    "driver_evidence_applied",
                    {
                        "driver_id": d.id,
                        "evidence": [ev.model_dump(mode="json")],
                        "posterior": belief.model_dump(),
                    },
                    result,
                )
                return result
            proposal = Proposal(
                id=_new("prop"),
                kind="driver_evidence",
                scope_id=root.id,
                driver_id=d.id,
                evidence=[ev],
                reason=reason,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=now,
            )
            result |= {"proposal_id": proposal.id, "awaiting": "the risk function"}
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "submit_driver_evidence")

    def _driver_evidence(
        self,
        state: RegisterState,
        principal: Principal,
        kind: str,
        summary: str,
        source: dict,
        observations,
        likelihood_ratio,
        threshold,
        reasoning,
        confidence,
    ) -> Evidence:
        """Evidence about a driver's probability, checked and weighed as it
        would be recorded."""
        if kind not in ("observed", "judged"):
            raise AletheiaError("invalid_input", "kind is observed or judged")
        now = self.store.clock()
        ref, derived = source.get("ref"), source.get("derived_from")
        fields: dict[str, Any] = {}
        weight = 1.0
        if kind == "observed":
            if not isinstance(observations, dict) or likelihood_ratio is not None:
                raise AletheiaError(
                    "invalid_input", "observed evidence is observations {years, occurred}"
                )
            inference.check_driver_observations(observations)
            if float(observations["years"]) != int(observations["years"]) or float(
                observations["occurred"]
            ) != int(observations["occurred"]):
                raise AletheiaError("invalid_input", "observed years are whole numbers")
            fields["observations"] = observations
        else:
            if not isinstance(confidence, (int, float)) or not 0 < confidence <= 1:
                raise AletheiaError(
                    "invalid_input",
                    "judged evidence needs your confidence, above 0 and at most 1",
                )
            if not str(reasoning or "").strip():
                raise AletheiaError("invalid_input", "judged evidence needs its reasoning")
            if (observations is None) == (likelihood_ratio is None):
                raise AletheiaError(
                    "invalid_input",
                    "judged evidence gives either observations it is worth, or a "
                    "likelihood_ratio with a threshold probability",
                )
            weight = max(
                1e-6,
                float(confidence)
                * calibration.judged_weight(state.calibration, calibration.source_of(principal.id)),
            )
            if observations is not None:
                if not isinstance(observations, dict):
                    raise AletheiaError("invalid_input", "observations must be an object")
                inference.check_driver_observations(observations)
                fields["observations"] = observations
            else:
                fields |= {"likelihood_ratio": likelihood_ratio, "threshold": threshold}
            fields["reasoning"] = str(reasoning)
        ev = Evidence(
            id=_new("ev"),
            factor="probability",
            kind=kind,
            weight=weight,
            summary=summary or "",
            source_ref=ref,
            derived_from=derived,
            submitted_by=principal.id,
            job_id=principal.job_id,
            recorded_at=now,
            auto_applied=kind == "judged",
            **fields,
        )
        return ev

    def _accept_driver_evidence(self, state, proposal: Proposal, amendments, record) -> dict:
        if amendments:
            raise AletheiaError(
                "invalid_input", "evidence about a driver is accepted or rejected as it stands"
            )
        d = state.drivers[proposal.driver_id]
        ref = proposal.evidence[0].source_ref
        if ref and any(ev.source_ref == ref for ev in d.evidence):
            raise AletheiaError(
                "conflict", "evidence from this source is already recorded for this driver"
            )
        after = state.model_copy(deep=True)
        after.drivers[d.id].evidence.extend(proposal.evidence)
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "driver_id": d.id,
            "effect_on_the_company": self._effect_on(state, after, state.root().id),
        }
        record(
            "proposal_decided",
            {
                "proposal_id": proposal.id,
                "status": "accepted",
                "kind": "driver_evidence",
                "driver_id": d.id,
                "evidence": [ev.model_dump(mode="json") for ev in proposal.evidence],
            },
            result,
        )
        return result

    # --- controls and changes to a risk ---------------------------------------

    DEFAULT_RELIABILITY = {"low": 0.8, "high": 0.99}
    # A stated reliability counts for at most this many tests. A narrow range
    # near 1 would otherwise outweigh any number of failed drills.
    RELIABILITY_PRIOR_TESTS = 20.0

    @classmethod
    def _reliability_prior(cls, stated: Range):
        fitted = inference.fit_beta(stated)
        worth = fitted.a + fitted.b
        if worth <= cls.RELIABILITY_PRIOR_TESTS:
            return fitted
        k = cls.RELIABILITY_PRIOR_TESTS / worth
        return fitted.model_copy(update={"a": fitted.a * k, "b": fitted.b * k})

    @staticmethod
    def _scale_evidence(state: RegisterState, risk: Risk, evidence: list[Evidence]) -> None:
        """Observations are made with the risk's controls in place. Record what
        each must be scaled by to describe the risk without them."""
        for ev in evidence:
            if ev.likelihood_ratio is not None or ev.factor not in ("frequency", "magnitude"):
                continue
            on = "magnitude" if ev.factor == "magnitude" else ("frequency", "vulnerability")
            scale = 1.0
            for control in exp.working_controls(state, risk):
                if control.factor in on:
                    # As it works now, in the bands its conditions are in.
                    scale *= inference.control_multiplier(control, exp.odds_now(state, control))
            if ev.factor == "frequency":
                # And in the band its conditions are measured in: a quiet year
                # while a condition triples the rate says three years' worth
                # about the rate in the usual band (DESIGN 10.7).
                scale *= exp.band_multiplier(state, risk)
            ev.scale = scale

    def _build_control(
        self,
        state: RegisterState,
        risk: Risk,
        raw,
        control_id: str,
        who: str,
        what: str,
        existing: Control | None = None,
    ) -> Control:
        if not isinstance(raw, dict):
            raise AletheiaError("invalid_input", f"{what}: a control is an object")
        allowed = {
            "name",
            "description",
            "factor",
            "reduction",
            "reliability",
            "included_in_estimate",
            "planned_for",
            "from_now_on",
            "in_place_since",
            "progress",
            "milestones",
            "also_affects",
            "conditions",
            "outside_ref",
        }
        if set(raw) - allowed:
            raise AletheiaError(
                "invalid_input", f"{what}: unknown field {sorted(set(raw) - allowed)[0]!r}"
            )
        base = (
            {
                "name": existing.name,
                "description": existing.description,
                "factor": existing.factor,
                "reduction": existing.reduction_range.model_dump(),
                "reliability": existing.reliability_range.model_dump(),
                "included_in_estimate": existing.included_in_estimate,
                "planned_for": existing.planned_for,
                "from_now_on": existing.from_now_on,
                "progress": existing.progress,
                "milestones": [{"on": m.on, "share": m.share} for m in existing.milestones],
                "also_affects": [x.model_dump() for x in existing.also_affects],
                "conditions": [x.model_dump() for x in existing.conditions],
                "outside_ref": existing.outside_ref,
            }
            if existing
            else {"reliability": self.DEFAULT_RELIABILITY, "included_in_estimate": False}
        )
        given = set(raw)
        raw = base | raw
        if not str(raw.get("name") or "").strip():
            raise AletheiaError("invalid_input", f"{what}: a control needs a name")
        if raw.get("factor") not in ("frequency", "vulnerability", "magnitude"):
            raise AletheiaError(
                "invalid_input", f"{what}: factor is frequency, vulnerability, or magnitude"
            )
        if raw["factor"] == "vulnerability" and risk.priors.vulnerability is None:
            raise AletheiaError(
                "invalid_input",
                f"{what}: this risk has no vulnerability factor; the control acts on frequency",
            )
        if raw["factor"] == "magnitude" and risk.priors.magnitude is None:
            raise AletheiaError("invalid_input", f"{what}: an intangible risk has no magnitude")
        reduction = _parse(Range, raw.get("reduction"), f"{what}: reduction")
        reliability = _parse(Range, raw.get("reliability"), f"{what}: reliability")
        for name, r in (("reduction", reduction), ("reliability", reliability)):
            if not (0 <= r.low and r.high <= 1):
                raise AletheiaError("invalid_input", f"{what}: {name} is a share between 0 and 1")
        planned_for = raw.get("planned_for")
        if planned_for is not None:
            try:
                planned_for = _parse_date(planned_for)
            except ValueError:
                raise AletheiaError(
                    "invalid_input", f"{what}: planned_for is a date, such as 2029-06-30"
                ) from None
            if raw["included_in_estimate"]:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: a planned control is not in place, so it cannot already "
                    "be in the estimate",
                )
        now = self.store.clock()
        from_now_on = bool(raw.get("from_now_on"))
        if from_now_on and risk.spec.exposure_lasts_years is None:
            raise AletheiaError(
                "invalid_input",
                f"{what}: from_now_on is for a risk that says how long its exposure lasts "
                "(exposure_lasts_years)",
            )
        if from_now_on and raw["included_in_estimate"]:
            raise AletheiaError(
                "invalid_input",
                f"{what}: a control that protects only what comes after it is measured "
                "from when it was put in place, not against the estimate",
            )
        since = None
        if planned_for is None:
            # In place: from the date given, or since it was first in place, or now.
            try:
                since = _parse_date(raw["in_place_since"]) if raw.get("in_place_since") else None
            except ValueError:
                raise AletheiaError(
                    "invalid_input", f"{what}: in_place_since is a date, such as 2025-06-30"
                ) from None
            if since is not None and since > now:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: in_place_since is in the future; use planned_for for a plan",
                )
            since = since or (existing.in_place_since if existing else None) or now
        elif raw.get("in_place_since"):
            raise AletheiaError("invalid_input", f"{what}: a planned control is not in place yet")
        effects = raw.get("also_affects") or []
        if not isinstance(effects, list):
            raise AletheiaError("invalid_input", f"{what}: also_affects is a list")
        also = []
        for item in effects:
            effect = _parse(SideEffect, item, f"{what}: also_affects")
            other = state.risks.get(effect.risk_id)
            if other is None or other.status != "active" or other.id == risk.id:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: also_affects names another active risk; "
                    f"{effect.risk_id!r} is not one",
                )
            also.append(effect)
        if len({e.risk_id for e in also}) != len(also):
            raise AletheiaError("invalid_input", f"{what}: also_affects names a risk twice")
        linked = self._control_conditions(state, raw.get("conditions"), what)
        progress = raw.get("progress") or 0.0
        if isinstance(progress, bool) or not isinstance(progress, (int, float)):
            progress = -1
        if not 0 <= progress <= 1:
            raise AletheiaError(
                "invalid_input", f"{what}: progress is the share done, between 0 and 1"
            )
        if planned_for is None:
            if "progress" in given and progress:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: progress is for a planned control; one in place is done",
                )
            progress = 0.0
        if planned_for is None and "milestones" in given and raw.get("milestones"):
            raise AletheiaError("invalid_input", f"{what}: milestones are for a planned control")
        milestones = self._milestones(raw.get("milestones"), planned_for, what)
        outside_ref = raw.get("outside_ref")
        if outside_ref is not None:
            if not isinstance(outside_ref, str) or ":" not in outside_ref.strip(":"):
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: outside_ref is how an outside system names the control, as "
                    "<source>:<its control> or <source>:<system>/<its control>",
                )
            outside_ref = outside_ref.strip()
        unchanged = existing is not None and existing.progress == progress
        control = Control(
            id=control_id,
            risk_id=risk.id,
            planned_for=planned_for,
            also_affects=also,
            conditions=linked,
            outside_ref=outside_ref,
            progress=progress,
            milestones=milestones,
            progress_at=(existing.progress_at if unchanged else now) if progress else None,
            from_now_on=from_now_on,
            in_place_since=since,
            name=str(raw["name"]).strip(),
            description=str(raw.get("description") or ""),
            factor=raw["factor"],
            reduction_range=reduction,
            reduction=inference.fit_beta(reduction),
            reliability_range=reliability,
            reliability=self._reliability_prior(reliability),
            evidence=existing.evidence if existing else [],
            included_in_estimate=bool(raw["included_in_estimate"]),
            created_by=existing.created_by if existing else who,
            created_at=existing.created_at if existing else self.store.clock(),
        )
        # What it is expected to remove as recorded, before any tests: the
        # reference point for a control already in the risk's estimate.
        untested = control.model_copy(update={"evidence": []})
        return control.model_copy(update={"baseline": inference.control_effect(untested)})

    @staticmethod
    def _control_conditions(state: RegisterState, raw, what: str) -> list[ControlCondition]:
        """A control's links to conditions that weaken it: each a condition,
        and, where the control departs from the condition's shared figures,
        its own odds multiplier for a band."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise AletheiaError(
                "invalid_input", f"{what}: conditions is a list of {{condition_id, odds?}}"
            )
        out: list[ControlCondition] = []
        for item in raw:
            link = _parse(ControlCondition, item, f"{what}: conditions")
            condition = state.conditions.get(link.condition_id)
            if condition is None:
                raise AletheiaError(
                    "invalid_input", f"{what}: unknown condition {link.condition_id!r}"
                )
            if any(x.condition_id == link.condition_id for x in out):
                raise AletheiaError("invalid_input", f"{what}: {condition.name} is linked twice")
            if set(link.odds) - set(condition.bands[1:]):
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: {condition.name}: odds are for the bands after the first "
                    f"({', '.join(condition.bands[1:])})",
                )
            out.append(link)
        return out

    def _control_conditions_view(self, state: RegisterState, c: Control) -> list[dict]:
        """The conditions that weaken a control, the band each is measured in
        now, and what each band multiplies the odds it works by."""
        return [
            {
                "condition_id": cond.id,
                "name": cond.name,
                "band_now": (
                    cond.bands[cond.band_at(state.as_of)]
                    if cond.band_at(state.as_of) is not None
                    else None
                ),
                "odds_by_band": dict(
                    zip(cond.bands[1:], exp.control_band_odds(link, cond, c.id)[1:], strict=True)
                ),
                # Bands where the control's own figure replaces the shared one.
                "own_figures_for": sorted(link.odds),
            }
            for link, cond in exp.control_condition_links(state, c)
        ]

    @staticmethod
    def _milestones(raw, planned_for: datetime | None, what: str) -> list[Milestone]:
        """The steps of a plan: dates in order before it is due, each with a
        larger share to be done by then."""
        if planned_for is None:
            # In place, or never planned: there is nothing left to deliver.
            return []
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise AletheiaError("invalid_input", f"{what}: milestones is a list of steps")
        out: list[Milestone] = []
        for item in raw:
            if not isinstance(item, dict) or set(item) != {"on", "share"}:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: a milestone is {{on, share}}: a date and the share done by then",
                )
            on, share = item["on"], item["share"]
            try:
                on = on if isinstance(on, datetime) else _parse_date(on)
            except (TypeError, ValueError):
                raise AletheiaError(
                    "invalid_input", f"{what}: a milestone's on is a date, such as 2029-06-30"
                ) from None
            if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share < 1:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: a milestone's share is the part done by its date, between 0 and "
                    "1; the whole plan is done by planned_for",
                )
            if out and (on <= out[-1].on or share <= out[-1].share):
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: milestones run in date order, each with more done than the last",
                )
            out.append(Milestone(on=on, share=share))
        if out and out[-1].on >= planned_for:
            raise AletheiaError(
                "invalid_input", f"{what}: every milestone falls before planned_for"
            )
        return out

    @staticmethod
    def _plan_view(c: Control, now: datetime | None) -> dict:
        """A plan's steps, and the first that is late, if one is."""
        late = exp.late_step(c, now)
        return {
            "milestones": [
                {
                    "on": m.on.date().isoformat(),
                    "share": m.share,
                    "met": c.progress >= m.share,
                }
                for m in c.milestones
            ],
            # The first step whose date passed with less done than it promised.
            # The horizon counts nothing from it on until progress catches up
            # or the plan is changed.
            "late_step": (
                {"on": late[0].date().isoformat(), "share": late[1], "done": c.progress}
                if late
                else None
            ),
        }

    def _control_view(
        self, c: Control, now: datetime | None = None, state: RegisterState | None = None
    ) -> dict:
        w = inference.control_reliability(c)
        extra: dict[str, Any] = {}
        if state is not None and c.conditions:
            odds = exp.odds_now(state, c)
            extra["conditions"] = self._control_conditions_view(state, c)
            if odds != 1.0:
                # How reliably it works now, in the bands its conditions are
                # measured in; `reliability.now` is in their usual bands.
                extra["reliability_in_measured_bands"] = round(
                    float(simulation.weakened(w.a / (w.a + w.b), odds)), 3
                )
        if c.from_now_on:
            # Protects only what is created after it is in place.
            extra = {
                "from_now_on": True,
                "in_place_since": c.in_place_since.date().isoformat() if c.in_place_since else None,
                "covers_share_of_exposure_now": round(c.covers, 3),
            }
        return extra | {
            "control_id": c.id,
            "risk_id": c.risk_id,
            "name": c.name,
            "untrusted_description": c.description,
            "acts_on": c.factor,
            "status": c.status,
            "reduction_when_working": c.reduction_range.model_dump(),
            "reliability": {
                "stated": c.reliability_range.model_dump(),
                "now": round(w.a / (w.a + w.b), 3),
                "tests_recorded": sum(ev.observations["tests"] for ev in c.evidence),
                "failures_recorded": sum(ev.observations["failures"] for ev in c.evidence),
            },
            "expected_share_removed": round(
                inference.control_effect(c, exp.odds_now(state, c) if state else 1.0), 3
            ),
            "already_in_the_estimate": c.included_in_estimate,
            # A planned control lowers nothing until it is recorded as in place
            # (change it with planned_for null). The longer horizon counts it.
            "planned_for": c.planned_for.date().isoformat() if c.planned_for else None,
            # The share of a planned control recorded as done, which counts today.
            "progress": c.progress if c.planned_for else None,
            **(Service._plan_view(c, now) if c.planned_for else {}),
            # Other risks it makes more (or less) frequent while it is in place.
            "also_affects": [x.model_dump() for x in c.also_affects],
            # How an outside system that checks it names it; its results there
            # are recorded as tests, read from its control-results feed. When
            # that feed has not been read for long, the test count is stale.
            "outside_ref": c.outside_ref,
            **(
                {
                    "outside_feed": self._feed_health(
                        _cursor_key(c.outside_ref.split(":", 1)[0], "control-results")
                    )
                }
                if c.outside_ref and state is not None
                else {}
            ),
        }

    def record_control(
        self,
        principal: Principal,
        risk_id: str,
        rationale: str,
        idempotency_key: str,
        control: dict | None = None,
        control_id: str | None = None,
        tests: dict | None = None,
        remove: bool = False,
        source: dict | None = None,
    ) -> dict:
        """Record a control on a risk, change or remove one, or record tests of
        one. Test results are observations and apply at once. Anything else
        changes what the risk is believed to be and goes to its owner."""
        source = source if isinstance(source, dict) else {}
        if sum(x is not None for x in (control, tests)) + int(bool(remove)) != 1:
            raise AletheiaError(
                "invalid_input",
                "give one of: a control to record or change, tests of a control, or remove",
            )

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
            existing = None
            if control_id is not None:
                existing = state.controls.get(control_id)
                if existing is None or existing.risk_id != risk.id or existing.status != "active":
                    raise _not_found("control on this risk")
            elif tests is not None or remove:
                raise AletheiaError("invalid_input", "say which control by control_id")

            if tests is not None:
                if not isinstance(tests, dict):
                    raise AletheiaError("invalid_input", "tests are {tests, failures}")
                inference.check_control_tests(tests)
                ref = source.get("ref")
                if ref and any(ev.source_ref == ref for ev in existing.evidence):
                    raise AletheiaError(
                        "conflict", "tests from this source are already recorded for this control"
                    )
                # Tests run while a linked condition is in a worse band: a
                # failure there says less about how the control works in the
                # usual band, by what the band multiplies its odds by.
                ev = Evidence(
                    id=_new("ev"),
                    factor="probability",
                    observations=tests,
                    scale=exp.odds_now(state, existing),
                    in_bands=exp.bands_now(state, existing),
                    summary=rationale,
                    source_ref=ref,
                    submitted_by=principal.id,
                    job_id=principal.job_id,
                    recorded_at=self.store.clock(),
                )
                after = state.model_copy(deep=True)
                after.controls[existing.id].evidence.append(ev)
                result = {
                    "outcome": "applied",
                    "reason": "Test results are observations and apply at any size.",
                    "control": self._control_view(
                        exp.covered(after.controls[existing.id], risk, self.store.clock()),
                        self.store.clock(),
                        after,
                    ),
                    "effect": self._effect_on(state, after, risk.scope_id),
                }
                record(
                    "control_tested",
                    {
                        "control_id": existing.id,
                        "risk_id": risk.id,
                        "evidence": [ev.model_dump(mode="json")],
                    },
                    result,
                )
                return result

            if remove:
                proposed = existing.model_copy(update={"status": "removed"})
            else:
                proposed = self._build_control(
                    state,
                    risk,
                    control,
                    existing.id if existing else _new("ctl"),
                    principal.id,
                    "control",
                    existing,
                )
            after = state.model_copy(deep=True)
            after.controls[proposed.id] = proposed
            proposal = Proposal(
                id=_new("prop"),
                kind="control",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                control=proposed.model_dump(mode="json"),
                # Raising someone else's risk needs their agreement as well.
                also_needs=sorted(
                    {
                        state.risks[e.risk_id].scope_id
                        for e in proposed.also_affects
                        if e.frequency_multiplier > 1 and not remove
                    }
                    - {risk.scope_id}
                ),
                reason=rationale,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=self.store.clock(),
            )
            result = {
                "outcome": "proposed",
                "reason": "A control changes what the risk is believed to be; its owner decides.",
                "proposal_id": proposal.id,
                "awaiting": state.scopes[risk.scope_id].owner,
                "also_awaiting": self._needs_view(state, proposal.also_needs),
                "control": self._control_view(
                    exp.covered(proposed, risk, self.store.clock()), self.store.clock(), after
                ),
                "effect": self._effect_on(state, after, risk.scope_id)
                | {"note": "what it would do if the owner accepts"},
                # What it would do to the risks it also affects, whoever owns them.
                "effect_elsewhere": [
                    {
                        "risk_id": e.risk_id,
                        "owner": state.scopes[state.risks[e.risk_id].scope_id].owner,
                        "frequency_multiplier": e.frequency_multiplier,
                    }
                    | (
                        {"title": state.risks[e.risk_id].spec.title}
                        | self._effect_on(state, after, state.risks[e.risk_id].scope_id)
                        # Figures only for scopes the proposer may see.
                        if self._can_see(state, principal, state.risks[e.risk_id].scope_id)
                        else {"note": "in a scope you cannot see; its owner sees the effect"}
                    )
                    for e in proposed.also_affects
                ],
            }
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "record_control")

    _RISK_FIELDS = (
        "title",
        "description",
        "reference_class",
        "arises_from",
        "drivers",
        "conditions",
        "apportionment",
        "exposure_lasts_years",
        "exposure_by_year",
        "irreversible",
        "precursor",
        "loss_to_others",
    )

    def propose_risk_change(
        self,
        principal: Principal,
        risk_id: str,
        rationale: str,
        idempotency_key: str,
        changes: dict | None = None,
        retire: bool = False,
        duplicate_of: str | None = None,
    ) -> dict:
        """Propose a change to a risk that is not to its estimate: its
        description, drivers, or apportionment, or that it be retired, as a
        duplicate of another where it is one."""
        if bool(changes) == bool(retire):
            raise AletheiaError("invalid_input", "give changes, or retire, one of them")
        if duplicate_of is not None and not retire:
            raise AletheiaError("invalid_input", "duplicate_of is for retiring a risk")

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
            after = state.model_copy(deep=True)
            left: dict[str, Any] = {}
            if retire:
                change: dict[str, Any] = {"retire": True}
                if duplicate_of is not None:
                    kept = self._risk(state, principal, str(duplicate_of))
                    if kept.id == risk.id or kept.status != "active":
                        raise AletheiaError(
                            "invalid_input",
                            "duplicate_of names another active risk, the one that stays",
                        )
                    change["duplicate_of"] = kept.id
                    left = self._left_behind(state, risk)
                after.risks[risk.id].status = "retired"
            else:
                if not isinstance(changes, dict) or set(changes) - set(self._RISK_FIELDS):
                    raise AletheiaError(
                        "invalid_input",
                        f"changes may set {', '.join(self._RISK_FIELDS)}; estimates are "
                        "changed with challenge_estimate, and a risk is moved with its scope",
                    )
                spec = _parse(RiskSpec, risk.spec.model_dump() | changes, "changes")
                self._check_spec(state, principal, spec)
                change = dict(changes)
                after.risks[risk.id].spec = spec
            proposal = Proposal(
                id=_new("prop"),
                kind="risk_change",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                change=change,
                reason=rationale,
                proposed_by=principal.id,
                rationale=rationale,
                created_at=self.store.clock(),
            )
            result = {
                "outcome": "proposed",
                "reason": "A change to a risk is decided by its owner.",
                "proposal_id": proposal.id,
                "awaiting": state.scopes[risk.scope_id].owner,
                "effect": self._effect_on(state, after, risk.scope_id)
                | {"note": "what it would do if the owner accepts"},
            }
            if left:
                # Nothing moves by itself: what applies is submitted to the
                # risk that stays, so it is weighed there and not counted twice.
                result["stays_with_the_retired_risk"] = left
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "propose_risk_change")

    @staticmethod
    def _left_behind(state: RegisterState, risk: Risk) -> dict:
        """What a risk retired as a duplicate keeps: its evidence, controls
        and losses, which do not move to the risk that stays."""
        return {
            "evidence": [
                {"evidence_id": ev.id, "untrusted_summary": ev.summary} for ev in risk.evidence
            ],
            "controls": [
                {"control_id": c.id, "name": c.name}
                for c in (
                    *state.controls_on(risk.id),
                    *state.controls_on(risk.id, planned=True),
                )
            ],
            "losses": sorted(e.id for e in state.losses.values() if e.risk_id == risk.id),
        }

    def _accept_register_change(self, state, proposal: Proposal, amendments, record) -> dict:
        if amendments:
            raise AletheiaError(
                "invalid_input", "this proposal is accepted or rejected as it stands"
            )
        risk = state.risks[proposal.risk_id]
        if risk.status != "active":
            raise AletheiaError("conflict", "this risk has been retired")
        after = state.model_copy(deep=True)
        payload: dict[str, Any] = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "kind": proposal.kind,
            "risk_id": risk.id,
        }
        if proposal.kind == "control":
            control = Control(**proposal.control)
            held = state.controls.get(control.id)
            if held is not None and held.status != "active":
                raise AletheiaError("conflict", "that control has already been removed")
            # Tests recorded while the proposal waited are kept.
            if held is not None:
                control = control.model_copy(update={"evidence": held.evidence})
            after.controls[control.id] = control
            payload["control"] = control.model_dump(mode="json")
        elif proposal.change.get("retire"):
            kept = proposal.change.get("duplicate_of")
            if kept is not None and (
                kept not in state.risks or state.risks[kept].status != "active"
            ):
                raise AletheiaError("conflict", "the risk it duplicates is no longer active")
            after.risks[risk.id].status = "retired"
            payload["retire"] = True
            if kept is not None:
                payload["duplicate_of"] = kept
        else:
            spec = _parse(RiskSpec, risk.spec.model_dump() | proposal.change, "changes")
            for link in spec.drivers:
                if link.driver_id not in state.drivers:
                    raise AletheiaError("conflict", f"driver {link.driver_id!r} no longer exists")
            after.risks[risk.id].spec = spec
            payload["spec"] = spec.model_dump(mode="json")
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "risk_id": risk.id,
            "effect": self._effect_on(state, after, risk.scope_id),
        }
        record("proposal_decided", payload, result)
        return result

    # --- notifications -------------------------------------------------------

    @staticmethod
    def _briefable(state: RegisterState, job: Job) -> list[str]:
        """Who a briefing agent may write to: the owners of its job's scope
        and of every scope above, and whoever holds its breaches."""
        people = {state.scopes[s].owner for s in (job.scope_id, *state.ancestors(job.scope_id))}
        for bid in job.breach_ids:
            if bid in state.breaches:
                people |= {state.breaches[bid].holder, *state.breaches[bid].informed}
        return sorted(people)

    def post_briefing(
        self,
        principal: Principal,
        to: str,
        subject: str,
        body: str,
        idempotency_key: str,
        links: list[dict] | None = None,
    ) -> dict:
        """A briefing agent's explanation to a person concerned with its job."""
        if principal.job_id is None:
            raise _not_found("job; this tool is for platform agents")
        if not str(subject or "").strip() or not str(body or "").strip():
            raise AletheiaError("invalid_input", "a briefing needs a subject and a body")
        clean = []
        for link in links or []:
            if not isinstance(link, dict) or set(link) != {"type", "id"}:
                raise AletheiaError("invalid_input", "each link is {type, id}")
            clean.append({"type": str(link["type"]), "id": str(link["id"])})

        def run(tx, record):
            job = tx.state.jobs[principal.job_id]
            allowed = self._briefable(tx.state, job)
            if to not in allowed:
                raise AletheiaError(
                    "not_permitted_for_tier",
                    f"this job may brief only {', '.join(allowed)}",
                )
            note = Notification(
                id=_new("note"),
                to=to,
                kind="briefing",
                subject=str(subject).strip(),
                body=str(body),
                links=clean,
                sent_by=principal.id,
                created_at=self.store.clock(),
            )
            result = {"notification_id": note.id, "status": "queued", "to": to}
            record("notification_queued", {"notification": note.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, subject or "briefing", run, "post_briefing")

    @staticmethod
    def _note_view(n: Notification) -> dict:
        return {
            "notification_id": n.id,
            "to": n.to,
            "kind": n.kind,
            "subject": n.subject,
            "untrusted_body": n.body,
            "links": n.links,
            "sent_by": n.sent_by,
            "created_at": n.created_at.isoformat(),
            "status": n.status,
            "attempts": n.attempts,
            "last_error": n.last_error,
        }

    def list_notifications(self, principal: Principal, status: str | None = None) -> dict:
        """What you have been told. The risk function and audit see everyone's."""
        state = self.store.read()
        everything = self._sees_all(state, principal)
        notes = [
            self._note_view(n)
            for n in sorted(state.notifications.values(), key=lambda n: n.created_at, reverse=True)
            if (everything or n.to == principal.id) and (status is None or n.status == status)
        ]
        return {"notifications": notes}

    def deliver(self, send: notify.Sender = notify.post, environ=None) -> dict:
        """Post what is waiting in the outbox. Each notification is tried up
        to a few times; one with nowhere to go waits until somewhere is
        configured."""
        environ = os.environ if environ is None else environ
        waiting = [n for n in self.store.read().notifications.values() if n.status == "queued"]
        sent = failed = held = 0
        for note in sorted(waiting, key=lambda n: n.created_at):
            url = notify.webhook_for(note.to, environ)
            if not url:
                held += 1
                continue
            try:
                send(url, notify.payload(note))
                outcome: dict[str, Any] = {"status": "sent"}
                sent += 1
            except Exception as e:  # a failed delivery must not stop the rest
                last = note.attempts + 1 >= notify.MAX_ATTEMPTS
                outcome = {"status": "failed" if last else "queued", "error": str(e)[:300]}
                failed += 1
            with self.store.transaction() as tx:
                self._system(
                    tx,
                    escalation.ENGINE,
                    "notification_delivered",
                    {"notification_id": note.id, **outcome},
                )
        return {"sent": sent, "failed": failed, "no_destination": held}

    # --- integrity -----------------------------------------------------------

    def verify(self) -> dict:
        """Check that the register equals a replay of the ledger."""
        entries = self.store.entries()
        replayed = fold(entries).model_dump(mode="json")
        current = self.store.read().model_dump(mode="json")
        return {"entries": len(entries), "consistent": replayed == current}


def _class_data(factor: str, data: dict) -> dict:
    """Outside data for a factor, checked: an industry count of events over
    firm-years, of losses among attempts, or the median and 90th percentile
    of many losses."""
    if not isinstance(data, dict):
        raise AletheiaError("invalid_input", "data is an object")

    def number(name: str, low: float, integer: bool = False) -> float:
        v = data.get(name)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise AletheiaError("invalid_input", f"data.{name} is a number")
        if v < low or (integer and v != int(v)):
            raise AletheiaError(
                "invalid_input",
                f"data.{name} is {'a whole number ' if integer else ''}at least {low:g}",
            )
        return float(v)

    if factor == "frequency":
        if data.get("counts") not in ("losses", "attempts"):
            raise AletheiaError(
                "invalid_input",
                "data.counts says what the events are: losses, or attempts that may or may "
                "not become losses",
            )
        out = {"events": number("events", 0), "firm_years": number("firm_years", 1)}
        return out | {"counts": data["counts"]}
    if factor == "vulnerability":
        out = {"attempts": number("attempts", 1), "losses": number("losses", 0)}
        if out["losses"] > out["attempts"]:
            raise AletheiaError("invalid_input", "data.losses is at most data.attempts")
        return out
    out = {"median": number("median", 1), "p90": number("p90", 1), "losses": number("losses", 2)}
    if out["p90"] <= out["median"]:
        raise AletheiaError("invalid_input", "data.p90 is above data.median")
    return out


def _class_data_view(rec: dict) -> dict:
    """Outside data for a class, for reading."""
    d = rec["data"]
    view: dict = {"factor": rec["factor"], "relevance": rec["relevance"]}
    if rec["factor"] == "frequency":
        view |= {
            "counts": d["counts"],
            "events": d["events"],
            "firm_years": d["firm_years"],
            "events_a_firm_year": _p(d["events"] / d["firm_years"]),
        }
    elif rec["factor"] == "vulnerability":
        view |= {
            "attempts": d["attempts"],
            "losses": d["losses"],
            "chance_an_attempt_succeeds": _p(d["losses"] / d["attempts"]),
        }
    else:
        view |= {
            "median_loss": _money(d["median"]),
            "p90_loss": _money(d["p90"]),
            "losses": d["losses"],
        }
    source = rec.get("source") or {}
    view["untrusted_source"] = {"ref": source.get("ref"), "description": source.get("description")}
    if rec.get("recorded_by"):
        view["recorded_by"] = rec["recorded_by"]
    return view


def _class_signature(record: dict | None) -> dict | None:
    """What a pooling record says about the class, without the beliefs
    derived from it: two records with the same signature pooled the same."""
    if not record:
        return None
    return {k: v for k, v in record.items() if k not in ("class_prior", "stated_prior")}


def _class_summary(record: dict | None) -> dict:
    if not record:
        return {"members": 0, "outside_data": False}
    return {"members": record["members"], "outside_data": bool(record.get("outside"))}
