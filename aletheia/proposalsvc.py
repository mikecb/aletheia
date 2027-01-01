"""Proposals and evidence. Part of Service (service.py)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

from . import (
    calibration,
    inference,
    pooling,
    svcbase,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Beliefs,
    Evidence,
    Principal,
    Proposal,
    Risk,
    RiskSpec,
)
from .state import RegisterState
from .svcbase import (
    _class_data_view,
    _estimate_moves,
    _money,
    _not_found,
    _p,
    _parse,
    _ReadThrough,
)


class ProposalMixin:
    # --- proposals -----------------------------------------------------------

    def _check_spec(
        self,
        state: RegisterState,
        principal: Principal,
        spec: RiskSpec,
        before: RiskSpec | None = None,
        risk_id: str | None = None,
    ) -> None:
        self._scope(state, principal, spec.scope_id)
        self._check_raises(state, spec, risk_id)
        spec.systems = self._check_systems(
            state, spec.systems, before.systems if before else None, "systems"
        )
        spec.third_parties = self._check_third_parties(
            state, spec.third_parties, before.third_parties if before else None
        )
        for link in spec.drivers:
            if link.driver_id not in state.drivers:
                raise AletheiaError("invalid_input", f"unknown driver {link.driver_id!r}")
            if link.strikes is not None and state.drivers[link.driver_id].persistent:
                raise AletheiaError(
                    "invalid_input",
                    f"{state.drivers[link.driver_id].name} stays once present, so it is "
                    "not an incident: strikes is for a driver that happens in a year",
                )
            if link.cost_per_hour is not None and state.drivers[link.driver_id].lasts_hours is None:
                raise AletheiaError(
                    "invalid_input",
                    f"{state.drivers[link.driver_id].name} has no length (lasts_hours), so "
                    "there are no hours to price: the risk function gives a driver one",
                )
        if spec.harm_class is not None and (before is None or before.harm_class != spec.harm_class):
            self._check_harm_class(state, spec.harm_class)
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
    def _check_raises(state: RegisterState, spec: RiskSpec, risk_id: str | None) -> None:
        """The risks a risk says it raises are other active risks, and none
        would, through the others, raise itself."""
        for link in spec.raises:
            other = state.risks.get(link.risk_id)
            if other is None or other.status != "active" or other.id == risk_id:
                raise AletheiaError(
                    "invalid_input",
                    f"raises names another active risk; {link.risk_id!r} is not one",
                )
        if risk_id is not None and spec.raises:
            trial = state.model_copy(
                update={
                    "risks": state.risks
                    | {risk_id: state.risks[risk_id].model_copy(update={"spec": spec})}
                }
            )
            found = exp.raise_circle(trial)
            if found:
                raise AletheiaError("invalid_input", f"raises runs in a circle: {found}")

    @staticmethod
    def _raised_scopes(state: RegisterState, spec: RiskSpec, before: RiskSpec | None) -> list[str]:
        """The other scopes whose owners must agree to what a risk raises:
        those of each risk it would make likelier than it does now."""
        was = {x.risk_id: x for x in (before.raises if before else [])}
        out = set()
        for link in spec.raises:
            old = was.get(link.risk_id)
            more = old is None or (
                link.frequency_multiplier > old.frequency_multiplier or link.years > old.years
            )
            if link.frequency_multiplier > 1 and more and link.risk_id in state.risks:
                out.add(state.risks[link.risk_id].scope_id)
        return sorted(out - {spec.scope_id})

    @staticmethod
    def _check_harm_class(state: RegisterState, harm_class: str) -> None:
        defined = state.harm_classes.get(harm_class)
        if defined is None or defined.status != "active":
            raise AletheiaError(
                "invalid_input",
                f"unknown harm class {harm_class!r}; the risk function defines them: "
                + ", ".join(c.id for c in state.harm_classes_in_order() if c.status == "active"),
            )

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
            if spec.harm_class is not None and "irreversible" not in risk:
                # A class whose harm usually cannot be undone says so for its risks.
                spec.irreversible = tx.state.harm_classes[spec.harm_class].irreversible
            # Fitting now surfaces a range the model cannot represent.
            inference.priors_from_spec(spec, tx.state.settings)
            proposal = Proposal(
                id=svcbase._new("prop"),
                kind="new_risk",
                scope_id=spec.scope_id,
                spec=spec,
                # Raising someone else's risk needs their agreement as well.
                also_needs=self._raised_scopes(tx.state, spec, None),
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
            if proposal.also_needs:
                result["also_awaiting"] = self._needs_view(tx.state, proposal.also_needs)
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
                before = spec
                spec = _parse(RiskSpec, spec.model_dump() | amendments, "amendments")
                self._check_spec(state, principal, spec, before)
            # Ranges from a source that has been overconfident are widened.
            estimator = principal.id if amendments else proposal.proposed_by
            factor = calibration.range_factor(state.calibration, calibration.source_of(estimator))
            priors, pooled = self._starting_priors(state, spec, factor)
            risk_id = svcbase._new("risk")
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
                    id=svcbase._new("ev"),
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
                id=svcbase._new("prop"),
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
