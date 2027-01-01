"""Controls and changes to a risk. Part of Service (service.py)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import exposure as exp
from . import (
    inference,
    simulation,
    svcbase,
)
from .model import (
    AletheiaError,
    Control,
    ControlCondition,
    DriverEffect,
    Evidence,
    Milestone,
    Principal,
    Proposal,
    Range,
    Risk,
    RiskSpec,
    SideEffect,
)
from .state import RegisterState
from .svcbase import (
    _cursor_key,
    _not_found,
    _parse,
    _parse_date,
    _ReadThrough,
)


class ControlMixin:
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
            "moves_drivers",
            "conditions",
            "outside_ref",
            "systems",
            "meets",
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
                "moves_drivers": [x.model_dump() for x in existing.moves_drivers],
                "conditions": [x.model_dump() for x in existing.conditions],
                "outside_ref": existing.outside_ref,
                "systems": list(existing.systems),
                "meets": [m.model_dump() for m in existing.meets],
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
        moved = raw.get("moves_drivers") or []
        if not isinstance(moved, list):
            raise AletheiaError(
                "invalid_input",
                f"{what}: moves_drivers is a list of {{driver_id, odds_multiplier}}, or of "
                "{driver_id, chance_with, chance_without}",
            )
        moves = []
        for item in moved:
            effect = _parse(DriverEffect, item, f"{what}: moves_drivers")
            if effect.driver_id not in state.drivers:
                raise AletheiaError(
                    "invalid_input", f"{what}: moves_drivers: unknown driver {effect.driver_id!r}"
                )
            moves.append(effect)
        if len({e.driver_id for e in moves}) != len(moves):
            raise AletheiaError("invalid_input", f"{what}: moves_drivers names a driver twice")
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
        systems = self._check_systems(
            state, raw.get("systems") or [], existing.systems if existing else None, what
        )
        meets = self._check_meets(
            state, raw.get("meets") or [], existing.meets if existing else None, what
        )
        unchanged = existing is not None and existing.progress == progress
        control = Control(
            systems=systems,
            meets=meets,
            id=control_id,
            risk_id=risk.id,
            planned_for=planned_for,
            also_affects=also,
            moves_drivers=moves,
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
        control = control.model_copy(update={"baseline": inference.control_effect(untested)})
        if control.moves_drivers:
            found = exp.circle(
                state.model_copy(update={"controls": state.controls | {control.id: control}})
            )
            if found:
                raise AletheiaError("invalid_input", f"{what}: {found}")
        return control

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
            **(self._plan_view(c, now) if c.planned_for else {}),
            # Other risks it makes more (or less) frequent while it is in place.
            "also_affects": [x.model_dump() for x in c.also_affects],
            # Shared drivers it moves in the years it works, and so every
            # risk that depends on one.
            "moves_drivers": [
                x.model_dump(exclude_none=True)
                | (
                    {"name": state.drivers[x.driver_id].name}
                    if state is not None and x.driver_id in state.drivers
                    else {}
                )
                for x in c.moves_drivers
            ],
            # How an outside system that checks it names it; its results there
            # are recorded as tests, read from its control-results feed. When
            # that feed has not been read for long, the test count is stale.
            "outside_ref": c.outside_ref,
            # The Nomos systems it protects (DESIGN 10.8).
            "systems": self._systems_view(state, c.systems),
            # The obligations it meets: Pallas's expected controls, whose
            # results are recorded as its tests.
            "meets": self._meets_view(state, c.meets),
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
                    id=svcbase._new("ev"),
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
                    existing.id if existing else svcbase._new("ctl"),
                    principal.id,
                    "control",
                    existing,
                )
            after = state.model_copy(deep=True)
            after.controls[proposed.id] = proposed
            proposal = Proposal(
                id=svcbase._new("prop"),
                kind="control",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                control=proposed.model_dump(mode="json"),
                # Raising someone else's risk needs their agreement as well.
                also_needs=sorted(
                    (
                        {
                            state.risks[e.risk_id].scope_id
                            for e in proposed.also_affects
                            if e.frequency_multiplier > 1 and not remove
                        }
                        # Raising a driver raises what others' risks depend on.
                        | {
                            r.scope_id
                            for e in proposed.moves_drivers
                            if e.odds_multiplier > 1 and not remove
                            for r in exp.reached_by_driver(state, e.driver_id)
                        }
                    )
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
            if proposed.moves_drivers or (existing and existing.moves_drivers):
                # What it would do to each driver it moves, and so to every
                # risk that depends on one, whoever owns it.
                result["effect_on_drivers"] = self._moved_view(
                    state, after, principal, [] if remove else proposed.moves_drivers, existing
                )
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "record_control")

    def _moved_view(self, state, after, principal, effects, existing) -> list[dict]:
        """For each driver a control moves, or moved: how likely it is in a
        year before and after, and the risks that depend on it, with what
        the change does to each one's scope where the caller may see it."""
        ids = sorted(
            {e.driver_id for e in effects}
            | {e.driver_id for e in (existing.moves_drivers if existing else [])}
        )
        was, now = exp.Trials(state, self.store), exp.Trials(after, _ReadThrough(self.store))
        by_driver = {e.driver_id: e for e in effects}
        out = []
        for driver_id in ids:
            if driver_id not in state.drivers:
                continue
            reached = exp.reached_by_driver(state, driver_id)
            scopes = sorted({r.scope_id for r in reached})
            out.append(
                {
                    "driver_id": driver_id,
                    "name": state.drivers[driver_id].name,
                    "odds_multiplier": (
                        by_driver[driver_id].odds_multiplier if driver_id in by_driver else None
                    ),
                    **(by_driver[driver_id].as_said() if driver_id in by_driver else {}),
                    "probability_in_a_year": {
                        "before": round(float(was.driver(driver_id).mean()), 4),
                        "after": round(float(now.driver(driver_id).mean()), 4),
                    },
                    "risks": [
                        {
                            "risk_id": r.id,
                            "owner": state.scopes[r.scope_id].owner,
                        }
                        | (
                            {"title": r.spec.title}
                            if self._can_see(state, principal, r.scope_id)
                            else {}
                        )
                        for r in reached
                    ],
                    "scopes": [
                        self._effect_on(state, after, scope_id)
                        if self._can_see(state, principal, scope_id)
                        else {
                            "scope_id": scope_id,
                            "note": "a scope you cannot see; its owner sees the effect",
                        }
                        for scope_id in scopes
                    ],
                }
            )
        return out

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
        "systems",
        "third_parties",
        # For an intangible risk: the harm class it is in, to another defined one.
        "harm_class",
        # Other risks it makes more likely when it happens.
        "raises",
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
        description, drivers, or apportionment, the harm class of an
        intangible one, or that it be retired, as a duplicate of another where
        it is one."""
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
            also: list[str] = []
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
                self._check_spec(state, principal, spec, risk.spec, risk.id)
                change = dict(changes)
                also = self._raised_scopes(state, spec, risk.spec)
                after.risks[risk.id].spec = spec
            proposal = Proposal(
                id=svcbase._new("prop"),
                kind="risk_change",
                scope_id=risk.scope_id,
                risk_id=risk.id,
                change=change,
                # Raising someone else's risk needs their agreement as well.
                also_needs=also,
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
            if also:
                result["also_awaiting"] = self._needs_view(state, also)
                # What it would do to the scopes whose risks it raises.
                result["effect_elsewhere"] = [
                    self._effect_on(state, after, scope_id)
                    if self._can_see(state, principal, scope_id)
                    else {
                        "scope_id": scope_id,
                        "note": "a scope you cannot see; its owner sees the effect",
                    }
                    for scope_id in also
                ]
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
            found = exp.circle(after) if control.moves_drivers else None
            if found:
                raise AletheiaError(
                    "conflict", f"the register has changed since this was proposed: {found}"
                )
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
            found = exp.raise_circle(after) if spec.raises else None
            if found:
                raise AletheiaError(
                    "conflict",
                    f"the register has changed since this was proposed: raises runs in a "
                    f"circle: {found}",
                )
            payload["spec"] = spec.model_dump(mode="json")
        result = {
            "proposal_id": proposal.id,
            "status": "accepted",
            "risk_id": risk.id,
            "effect": self._effect_on(state, after, risk.scope_id),
        }
        record("proposal_decided", payload, result)
        return result
