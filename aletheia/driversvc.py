"""The driver network: evidence about drivers (DESIGN 10.6). Part of Service (service.py)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from . import (
    calibration,
    inference,
    svcbase,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Evidence,
    Principal,
    Proposal,
)
from .state import RegisterState
from .svcbase import (
    _not_found,
    _ReadThrough,
)


class DriverMixin:
    # --- the driver network: evidence about drivers -----------------------------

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
        year: int | None = None,
    ) -> dict:
        """Evidence about how likely a driver is. Observed: in how many of some
        number of years the condition was present. Judged: what a piece of
        information says about its probability. An observation of one year
        may say which (`year`): those years are the record that what was
        stated about the driver's links and its staying is scored against."""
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
            if year is not None:
                ev.year = self._observed_year(d, kind, observations, year)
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
                id=svcbase._new("prop"),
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

    def _observed_year(self, d, kind: str, observations, year) -> int:
        """The calendar year an observation of a driver is of, checked."""
        now = self.store.clock()
        if kind != "observed" or observations.get("years") != 1:
            raise AletheiaError(
                "invalid_input",
                "year is for an observation of one year: kind observed, observations "
                "{years: 1, occurred: 0 or 1}",
            )
        if isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= now.year:
            raise AletheiaError("invalid_input", f"year is a calendar year up to {now.year}")
        if year == now.year and not observations["occurred"]:
            raise AletheiaError(
                "invalid_input",
                f"{year} is not over: {d.name} can be recorded as absent once it is",
            )
        if any(ev.year == year for ev in d.evidence):
            raise AletheiaError(
                "conflict", f"{d.name} is already on record for {year}: a year is recorded once"
            )
        return year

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
            id=svcbase._new("ev"),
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
