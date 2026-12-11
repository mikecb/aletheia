"""Decisions. Part of Service (service.py)."""

from __future__ import annotations

import copy

import numpy as np

from . import (
    calibration,
    simulation,
    svcbase,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Decision,
    Principal,
    Range,
    Risk,
    RiskSpec,
    Scope,
)
from .state import RegisterState
from .svcbase import (
    _money,
    _not_found,
    _p,
    _parse,
    _ReadThrough,
)


class DecisionMixin:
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
                change = {**change, "risk": risk, "risk_id": svcbase._new("risk")}
            elif isinstance(change, dict) and change.get("type") == "add_control":
                change = {**change, "control_id": svcbase._new("ctl")}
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
            decision_id = svcbase._new("dec")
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
