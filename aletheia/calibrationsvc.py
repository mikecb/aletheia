"""Losses, calibration and re-pooling. Part of Service (service.py)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from . import (
    calibration,
    inference,
    links,
    pooling,
    svcbase,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Beliefs,
    Evidence,
    LossEvent,
    Principal,
    Proposal,
    Risk,
    RiskSpec,
)
from .state import RegisterState, fold
from .store import Transaction
from .svcbase import (
    SCHEDULER,
    _class_signature,
    _class_summary,
    _money,
    _not_found,
    _parse,
    _positive_amount,
)


class CalibrationMixin:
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
                id=svcbase._new("ev"),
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
                id=svcbase._new("loss"),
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
                id=svcbase._new("prop"),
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
                id=svcbase._new("prop"),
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
