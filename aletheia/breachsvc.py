"""Breaches, attribution of change, and what-if. Part of Service (service.py)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, time, timedelta

from . import (
    calibration,
    escalation,
    inference,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Condition,
    ConditionSetting,
    Evidence,
    Principal,
    Risk,
    RiskSpec,
)
from .state import RegisterState, apply, fold
from .svcbase import (
    _estimate_moves,
    _money,
    _not_found,
    _p,
    _parse,
    _parse_date,
    _ReadThrough,
)


class BreachMixin:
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

        def depending(did: str) -> int:
            return sum(
                1
                for r in state.active_risks()
                if any(link.driver_id == did for link in r.spec.drivers)
            )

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
                    "risks_depending_on_it": depending(did),
                }
            )
        for did in dict.fromkeys(c["driver_id"] for c in changes if c.get("type") == "set_driver"):
            drivers.append(
                {
                    "driver_id": did,
                    "name": after.drivers[did].name,
                    "present_in_a_year": {
                        "before": _p(float(t0.driver(did).mean())),
                        "after": _p(float(t1.driver(did).mean())),
                    },
                    "risks_depending_on_it": depending(did),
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
        elif kind == "set_driver":
            d = (
                after.drivers.get(change["driver_id"])
                if isinstance(change["driver_id"], str)
                else None
            )
            if d is None:
                raise _not_found("driver")
            p = change["probability"]
            if isinstance(p, bool) or not isinstance(p, int | float) or not 0 <= p <= 1:
                raise AletheiaError(
                    "invalid_input",
                    f"change {i}: probability is the chance {d.name} is present in a year, "
                    "from 0 (never) to 1 (every year)",
                )
            # Held at that chance whatever is believed of it, whatever
            # influences it and whatever year it is.
            after.drivers[d.id] = d.model_copy(
                update={
                    "probability": float(p),
                    "range": None,
                    "prior": None,
                    "evidence": [],
                    "influenced_by": [],
                    "later": [],
                }
            )
        elif kind in ("set_link", "remove_link"):
            risk = self._risk(after, principal, change["risk_id"])
            did = change["driver_id"]
            if not isinstance(did, str) or did not in after.drivers:
                raise _not_found("driver")
            kept = [link for link in risk.spec.drivers if link.driver_id != did]
            if kind == "remove_link":
                if len(kept) == len(risk.spec.drivers):
                    raise AletheiaError(
                        "invalid_input",
                        f"change {i}: {risk.spec.title} is not linked to {after.drivers[did].name}",
                    )
                links = [link.model_dump() for link in kept]
            else:
                link = change["link"]
                if not isinstance(link, dict):
                    raise AletheiaError(
                        "invalid_input", f"change {i}: link is the link as propose_risk takes it"
                    )
                links = [
                    link | {"driver_id": did} if x.driver_id == did else x.model_dump()
                    for x in risk.spec.drivers
                ]
                if len(kept) == len(risk.spec.drivers):
                    links.append(link | {"driver_id": did})
            spec = _parse(RiskSpec, risk.spec.model_dump() | {"drivers": links}, f"change {i}")
            self._check_spec(after, principal, spec)
            risk.spec = spec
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
