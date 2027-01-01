"""Orientation and reading exposure. Part of Service (service.py)."""

from __future__ import annotations

import itertools
import math
import re
from datetime import datetime
from typing import Any

import numpy as np

from . import (
    calibration,
    dependence,
    driverrecord,
    inference,
    pooling,
    simulation,
    thirdparties,
    tiercheck,
)
from . import exposure as exp
from .model import (
    TIERS,
    AletheiaError,
    Control,
    Driver,
    Evidence,
    Limits,
    Principal,
    Proposal,
    Risk,
)
from .state import RegisterState
from .svcbase import (
    DUPLICATE_LIKELY,
    SIMILAR_ENOUGH,
    _class_data,
    _class_data_view,
    _money,
    _not_found,
    _p,
    _public_url,
    _ReadThrough,
)


def _class_name(state: RegisterState, harm_class: str) -> str:
    defined = state.harm_classes.get(harm_class)
    return defined.name if defined else harm_class.replace("_", " ").capitalize()


class ReadMixin:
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
        items += self._unmet_obligations(state, principal, mine)
        items += self._unnamed_critical_systems(state, principal)
        items += self._ended_third_parties(state, mine)
        items += self._third_party_gaps(state, principal)
        items += self._possible_links(state, principal)
        items += self._driver_records(state, principal)
        if "risk_function" in self._roles(state, principal):
            for tier, scored in sorted(
                ((state.calibration or {}).get("tier_prices") or {}).items()
            ):
                price = state.tier_prices.get(tier)
                # A price set since it was scored has not been scored yet.
                if (
                    not scored.get("flagged")
                    or price is None
                    or price.set_at.isoformat() != scored["price_set_at"]
                ):
                    continue
                items.append(
                    {
                        "type": "review_tier_price",
                        "tier": tier,
                        "title": tier.replace("_", " "),
                        "per_hour": self._price_view(price),
                        "record": scored,
                        "how": f"Of {scored['outages']} confirmed outages of its systems, "
                        f"{scored['inside']} cost an hour what the price says "
                        f"({scored['below']} less, {scored['above']} more), against a range "
                        f"held with {scored['claimed']:.0%} confidence. Revise it with "
                        "set-tier-price, or check whether the systems are in the right tier.",
                        "since": state.calibration["as_of"],
                    }
                )
            for system_id, found in tiercheck.all_evidence(state).items():
                items.append(
                    {
                        "type": "review_system_tier",
                        **self._systems_view(state, [system_id])[0],
                        "title": state.systems[system_id].name or system_id,
                        "owner_email": (state.systems[system_id].owner or {}).get("email"),
                        "tier_evidence": found,
                        "how": "Its confirmed outages cost what an hour down costs for the "
                        "suggested tier. Check the outages (losses) and the tiers' prices; "
                        "if the tier is wrong, its owner asserts another in Nomos, which "
                        "clears this. Aletheia changes no tier.",
                        "since": max(
                            state.losses[e].recorded_at for e in found["events"]
                        ).isoformat(),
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
                "harm_class_name": _class_name(state, c),
                "probability": _p(pr),
            }
            for c in e.intangible_risks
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

    def get_dependence(
        self,
        principal: Principal,
        scope_id: str | None = None,
        unnamed_probability: float | None = None,
        unnamed_multiplier: float | None = None,
    ) -> dict:
        """How much of a scope's tail rests on what the driver network says
        moves together (DESIGN 10.12): the tail with nothing shared, as
        specified, with a shared cause nobody named, and with every risk's
        worst years at once; and what each shared cause adds."""
        state = self.store.read()
        if scope_id is None:
            scope_id = self.get_scope(principal)["scope"]["id"]
        scope = self._scope(state, principal, scope_id)
        settings = state.settings
        p = (
            settings.unnamed_cause_probability
            if unnamed_probability is None
            else unnamed_probability
        )
        m = settings.unnamed_cause_multiplier if unnamed_multiplier is None else unnamed_multiplier
        if isinstance(p, bool) or isinstance(m, bool) or not (0 < p < 1) or not (1 <= m <= 100):
            raise AletheiaError(
                "invalid_input",
                "unnamed_probability is between 0 and 1, and unnamed_multiplier from 1 to 100",
            )
        b = dependence.bracket(state, scope.id, cache=self.store, unnamed=(float(p), float(m)))

        def view(v: dict) -> dict:
            return {k: _money(x) for k, x in v.items()}

        def title(rid: str) -> dict:
            return {"risk_id": rid, "title": state.risks[rid].spec.title}

        # What has been recorded of what moved together: a record to read,
        # never a test. Too few years will ever be on it to prove a link.
        held = {
            e.id: e
            for e in state.losses.values()
            if e.status == "confirmed" and e.risk_id in b["risks"]
        }
        incidents: dict[str, list] = {}
        for e in held.values():
            if e.incident:
                incidents.setdefault(e.incident, []).append(e)

        def recorded(cause: dict) -> dict | None:
            if cause["kind"] != "driver":
                return None
            said = [
                e
                for e in held.values()
                if e.risk_id in cause["risks"] and e.drivers_present is not None
            ]
            return {
                "events_saying": len(said),
                "present_in": sum(cause["id"] in (e.drivers_present or []) for e in said),
            }

        spec, apart = b["as_specified"], b["nothing_shared"]
        return {
            "scope": {"id": scope.id, "name": scope.name},
            "currency": settings.currency,
            "tail_level": settings.tail_level,
            "further_level": b["further_level"],
            # A further tail rests on few simulated years, and is noisier.
            "further_trials": b["further_trials"],
            "risks": len(b["risks"]),
            "views": {
                "nothing_shared": view(apart),
                "as_specified": view(spec),
                "with_unnamed_cause": view(b["with_unnamed_cause"]),
                "all_together": view(b["all_together"]),
            },
            # The share of the tail as specified that is there only because
            # risks share causes.
            "tail_from_sharing": _p(1 - apart["tail"] / spec["tail"]) if spec["tail"] > 0 else 0.0,
            "unnamed_cause": b["unnamed_cause"],
            "causes": [
                {
                    "kind": c["kind"],
                    "id": c["id"],
                    "name": (
                        state.drivers[c["id"]].name
                        if c["kind"] == "driver"
                        else state.conditions[c["id"]].name
                    ),
                    "risks": len(c["risks"]),
                    "tail_without": _money(c["tail_without"]),
                    "adds": _money(c["adds"]),
                    "adds_further": _money(c["adds_further"]),
                    # Of the confirmed events on its risks that say which
                    # drivers were present, how many say this one was.
                    "record": recorded(c),
                }
                for c in b["causes"]
            ],
            "causes_not_ranked": b["causes_not_ranked"],
            "pairs": [
                {
                    "risks": [title(r) for r in pair["risks"]],
                    "both_in_a_year": _p(pair["both"]),
                    "by_chance": _p(pair["by_chance"]),
                }
                for pair in b["pairs"]
            ],
            # Risks that share no cause with another here are simulated as
            # independent of everything: an assumption, not a measurement.
            "sharing_nothing": {
                "risks": [title(r) for r in b["sharing_nothing"]],
                "tail": _money(b["sharing_nothing_tail"]),
            },
            # Incidents on the record that caused events on more than one
            # risk here, to read beside what the simulation says moves together.
            "incidents": [
                {
                    "incident": label,
                    "events": sorted(e.id for e in events),
                    "risks": [title(r) for r in sorted({e.risk_id for e in events})],
                }
                for label, events in sorted(incidents.items())
                if len({e.risk_id for e in events}) > 1
            ],
            "note": (
                "What is modelled, without the allowance for what the register does not "
                "contain. No budget is held against any of these but as_specified."
            ),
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
        for harm_class in h.intangible:
            chance = h.intangible[harm_class]
            if not any(chance.values()):
                continue
            limit = budget.limits.intangible_limit(harm_class) if budget else None
            row: dict[str, Any] = {
                "harm_class": harm_class,
                "harm_class_name": _class_name(state, harm_class),
                "chance_within": by_year(chance),
            }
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
            # Risks here that another risk makes more likely when it happens:
            # their figures above include it, in the years it does.
            "consequences": [
                {
                    "risk_id": target_id,
                    "title": state.risks[target_id].spec.title,
                    "raised_by": [
                        {"risk_id": source.id, "owner": state.scopes[source.scope_id].owner}
                        | (
                            {"title": source.spec.title}
                            if self._can_see(state, principal, source.scope_id)
                            else {}
                        )
                        | {
                            "frequency_multiplier": link.frequency_multiplier,
                            "following_years": link.years,
                        }
                        for source, link in sources
                    ],
                }
                for target_id, sources in sorted(exp.raisers(state).items())
                if state.risks[target_id].scope_id in inside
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
                    "tends_to_stay": state.drivers[did].stays is not None
                    or state.drivers[did].stays_range is not None,
                    "chance_changes_by_year": bool(state.drivers[did].later),
                    "present_in_year": by_year(chance),
                }
                for did, chance in h.drivers.items()
            ],
        }

    def _raises_view(self, state: RegisterState, principal: Principal, risk: Risk, own) -> dict:
        """The risks this one makes more likely when it happens, and the
        risks that do that to it, with how much of its frequency comes from
        them. A risk in a scope the caller cannot see is named by its owner
        only."""

        def other(r: Risk) -> dict:
            out = {"risk_id": r.id, "owner": state.scopes[r.scope_id].owner}
            if self._can_see(state, principal, r.scope_id):
                out["title"] = r.spec.title
            return out

        raises = [
            other(state.risks[link.risk_id])
            | {"frequency_multiplier": link.frequency_multiplier, "following_years": link.years}
            for link in risk.spec.raises
            if link.risk_id in state.risks and state.risks[link.risk_id].status == "active"
        ]
        sources = exp.raisers(state).get(risk.id, [])
        out: dict[str, Any] = {"raises": raises, "raised_by": []}
        if not sources:
            return out
        trials = exp.Trials(state, self.store)
        out["raised_by"] = [
            other(source)
            | {
                "frequency_multiplier": link.frequency_multiplier,
                "following_years": link.years,
                # How often the cause itself happens in a year.
                "happens_in_a_year": _p(float((trials.risk(source.id).events > 0).mean()))
                if source.live
                else 0.0,
            }
            for source, link in sources
        ]
        # What it would be if none of them raised it: the rest is theirs.
        alone = state.model_copy(
            update={
                "risks": state.risks
                | {
                    source.id: source.model_copy(
                        update={
                            "spec": source.spec.model_copy(
                                update={
                                    "raises": [
                                        x for x in source.spec.raises if x.risk_id != risk.id
                                    ]
                                }
                            )
                        }
                    )
                    for source, _ in sources
                }
            }
        )
        without = exp.Trials(alone, _ReadThrough(self.store)).risk(risk.id)
        out["events_per_year_on_its_own"] = _p(without.events.mean())
        if own.loss is not None and without.loss is not None:
            out["eal_on_its_own"] = _money(without.loss.mean())
        return out

    @staticmethod
    def _movers_view(state: RegisterState, risk: Risk | None = None, driver=None) -> list[dict]:
        """The controls that move a driver: one driver's, or those of every
        driver a risk depends on."""
        out = []
        for c in sorted(state.controls.values(), key=lambda c: c.id):
            on = state.risks.get(c.risk_id)
            if c.status != "active" or on is None or on.status != "active":
                continue
            for e in c.moves_drivers:
                if e.driver_id not in state.drivers:
                    continue
                if driver is not None and e.driver_id != driver.id:
                    continue
                if risk is not None and all(
                    r.id != risk.id for r in exp.reached_by_driver(state, e.driver_id)
                ):
                    continue
                out.append(
                    {
                        "control": c.name,
                        "control_id": c.id,
                        "on_risk": on.spec.title,
                        "owner": state.scopes[on.scope_id].owner,
                        "driver_id": e.driver_id,
                        "driver": state.drivers[e.driver_id].name,
                        "odds_multiplier": e.odds_multiplier,
                        **e.as_said(),
                        "planned_for": c.planned_for.date().isoformat() if c.planned_for else None,
                    }
                )
        return out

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
            "systems": list(risk.spec.systems),
            "third_parties": list(risk.spec.third_parties),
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
        system_id: str | None = None,
        third_party: str | None = None,
    ) -> dict:
        state, _ = self._read(as_of)
        scope = self._scope(state, principal, scope_id)
        party = state.third_parties.get(third_party) if third_party else None
        if third_party and party is None:
            raise AletheiaError(
                "invalid_input", f"unknown third party {third_party!r}: see list_third_parties"
            )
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
            if system_id and system_id not in risk.spec.systems:
                continue
            reaches = thirdparties.how(state, party, risk) if party else None
            if party and not reaches:
                continue
            eal, tail = e.contributions.get(risk.id, (0.0, 0.0))
            row = self._risk_summary(risk)
            if party:
                # Whether it names the third party, a system that depends
                # on it, or reaches one of its subsidiaries (and which).
                row["reaches_third_party"] = reaches[0]
                if reaches[1]:
                    row["through_subsidiary"] = reaches[1]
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

    def list_third_parties(self, principal: Principal, include_ended: bool = False) -> dict:
        """Pallas's third parties, as its register last said (DESIGN 10.11),
        each with the systems that depend on it and the active risks that
        reach it among those the caller can see: by naming it (`named`), by
        naming a system that depends on it (`system`), or by reaching a
        third party that belongs to it (`subsidiary`). The register is
        the company's list of who it relies on, so anyone may read it; what
        is said about a third party's risks is not."""
        state = self.store.read()
        out = []
        # What publishers measure about a third party (Nomos's posture
        # readings, its FEEDS 6a): a reading whose `counts` names it. A
        # reading moves a risk only through a condition it is registered to.
        registered = {r: i.id for i in state.indicators.values() for r in i.refs()}
        readings: dict[str, list[dict]] = {}
        for ref, offer in sorted(self.store.offered().items()):
            about = (offer.get("counts") or {}).get("third_party")
            if isinstance(about, str):
                readings.setdefault(about, []).append(
                    {
                        "source_ref": ref,
                        "name": offer.get("name"),
                        "unit": offer.get("unit"),
                        "last_value": offer.get("last_value"),
                        "last_at": offer.get("last_at"),
                        "indicator_id": registered.get(ref),
                    }
                )
        for party in sorted(state.third_parties.values(), key=lambda p: (p.name, p.id)):
            if party.ended and not include_ended:
                continue
            links = {x["system_id"]: x.get("service") for x in party.systems}
            risks = [
                {"risk_id": r.id, "title": r.spec.title, "scope_id": r.scope_id, "reaches": way}
                | ({"through_subsidiary": below} if below else {})
                for r, way, below in thirdparties.reaching(state, party)
                if self._can_see(state, principal, r.scope_id)
            ]
            out.append(
                {
                    "third_party": party.id,
                    "name": party.name,
                    "parent": party.parent,
                    "subsidiaries": [x.id for x in thirdparties.subsidiaries(state, party)],
                    "jurisdictions": party.jurisdictions,
                    "data_kinds": party.data_kinds,
                    "services": party.services,
                    "contract": party.contract,
                    "ended": party.ended,
                    # None where none is recorded: unknown, never "no systems".
                    "systems": [
                        view | {"service": links[view["system_id"]]}
                        for view in self._systems_view(state, sorted(links))
                    ]
                    or None,
                    "risks": risks,
                    # Its failures held as drivers, so that one of them
                    # reaches every risk linked to it in the same year.
                    "drivers": [
                        {"driver_id": d.id, "name": d.name, "event": d.event}
                        for d in sorted(state.drivers.values(), key=lambda d: d.id)
                        if d.third_party == party.id
                    ],
                    # None where no publisher measures it: unknown, not sound.
                    "readings": readings.get(party.id) or None,
                    # What it has cost: confirmed events that name it or a
                    # third party belonging to it, among those you can see.
                    "record": self._cost_view(
                        thirdparties.cost(
                            state, party, lambda s: self._can_see(state, principal, s)
                        )
                    ),
                }
            )
        return {
            "third_parties": out,
            "register": self._feed_health(self._register_key(state)),
        }

    @staticmethod
    def _cost_view(found: dict) -> dict:
        return found | {
            "cost": _money(found["cost"]),
            "last": found["last"].date().isoformat() if found["last"] else None,
        }

    def list_systems(self, principal: Principal, include_retired: bool = False) -> dict:
        """Nomos's systems, as its catalog last said (DESIGN 10.8), each with
        the active risks and controls that name it among those the caller can
        see. The catalog itself is the company's list of what it runs, so
        anyone may read it; what is said about a system's risks is not."""
        state = self.store.read()
        out = []
        scored = (state.calibration or {}).get("tier_prices") or {}
        prices = {
            t: self._price_view(p)
            # How the price has held against outages, as last calibrated.
            | {"record": scored.get(t) if (scored.get(t) or {}).get("price_set_at")
               == p.set_at.isoformat() else None}
            for t, p in sorted(state.tier_prices.items())
        }  # fmt: skip
        for system in sorted(state.systems.values(), key=lambda x: (x.name, x.id)):
            if system.status == "retired" and not include_retired:
                continue
            risks = [
                r.id
                for r in state.active_risks()
                if system.id in r.spec.systems and self._can_see(state, principal, r.scope_id)
            ]
            controls = [
                c.id
                for c in state.controls.values()
                if c.status == "active"
                and system.id in c.systems
                and c.risk_id in state.risks
                and state.risks[c.risk_id].status == "active"
                and self._can_see(state, principal, state.risks[c.risk_id].scope_id)
            ]
            tier = state.tiers.get(system.tier) if system.tier else None
            parties = [
                {"third_party": p.id, "name": p.name,
                 "service": next(x.get("service") for x in p.systems
                                 if x["system_id"] == system.id)}
                for p in sorted(state.third_parties.values(), key=lambda p: p.name)
                if not p.ended and any(x["system_id"] == system.id for x in p.systems)
            ]  # fmt: skip
            out.append(
                self._systems_view(state, [system.id])[0]
                | {"owner_email": (system.owner or {}).get("email"), "risks": risks}
                | {"controls": controls}
                # What the tier means, as Pallas's governance function worded it.
                | {"tier_meaning": {"untrusted_definition": tier.definition,
                                    "version": tier.version} if tier else None}
                # What an hour of it being down costs, by the price the risk
                # function gave its tier (DESIGN 10.10). None: not priced.
                | {"hour_down_costs": prices.get(system.tier)}
                # What its confirmed outages say against its tier, if anything.
                | {"tier_evidence": tiercheck.published(tiercheck.evidence(state, system))}
                # The third parties it depends on, from Pallas's register. None
                # where none is recorded: unknown, never "no suppliers".
                | {"third_parties": parties or None}
            )  # fmt: skip
        return {
            "systems": out,
            "catalog": self._feed_health(self._catalog_key(state)),
            # The price of an hour down for each tier, and the tiers with none.
            "tier_prices": prices,
            "tiers_not_priced": [t for t in TIERS if t not in prices],
        }

    # How many of a system's unmet obligations an action names; the rest are
    # counted, and listed by list_obligations.
    UNMET_LISTED = 20

    def _unmet_obligations(self, state, principal: Principal, mine: set[str]) -> list[dict]:
        """One action per system with obligations no control in place meets
        (DESIGN 10.8): for the owners of the scopes whose risks name the
        system, or the risk function where no risk does."""
        from . import obligations

        risk_function = "risk_function" in self._roles(state, principal)
        unmet: dict[str, list] = {}
        for k in sorted(state.obligations):
            ob = state.obligations[k]
            if ob.status == "active" and not obligations.meeting(state, ob):
                unmet.setdefault(ob.system, []).append(ob)
        items = []

        def by_tier(system_id: str) -> tuple[int, str]:
            # The most critical first; a system with no tier last (DESIGN 10.10).
            tier = getattr(state.systems.get(system_id), "tier", None)
            return (TIERS.index(tier) if tier in TIERS else len(TIERS), system_id)

        for system_id in sorted(unmet, key=by_tier):
            obs = unmet[system_id]
            scopes = obligations.naming_scopes(state, system_id)
            if not (set(scopes) & mine if scopes else risk_function):
                continue
            system = state.systems.get(system_id)
            items.append(
                {
                    "type": "meet_obligations",
                    "system": system_id,
                    "system_name": system.name if system else None,
                    "tier": system.tier if system else None,
                    "count": len(obs),
                    "obligations": [
                        {
                            "sub_control": ob.sub_control,
                            "untrusted_statement": ob.statement,
                            "frameworks": ob.frameworks,
                        }
                        for ob in obs[: self.UNMET_LISTED]
                    ],  # fmt: skip
                    "how": "For each, name the control that meets it with record_control "
                    "(meets); where none on the register does, propose the one that would. "
                    + (
                        "No risk names this system yet: propose one, or name the system on "
                        "the risks it bears on."
                        if not scopes
                        else ""
                    ),
                    "since": max(ob.known_from for ob in obs).isoformat(),
                }
            )
        return items

    def _unnamed_critical_systems(self, state, principal: Principal) -> list[dict]:
        """One action for the risk function per system of the first tier
        that no active risk names (DESIGN 10.10): its failure would stop the
        company, by its owner's own word, and the register holds no exposure
        for it at all."""
        if "risk_function" not in self._roles(state, principal):
            return []
        named = {x for r in state.active_risks() for x in r.spec.systems}
        return [
            {
                "type": "name_risks_for_system",
                "title": system.name or system.id,
                **self._systems_view(state, [system.id])[0],
                "owner_email": (system.owner or {}).get("email"),
                "how": "Name the system on the risks it bears on (propose_risk_change, "
                "systems), or propose the risk that is missing. If it is not that "
                "critical, its owner asserts another tier in Nomos.",
                "since": system.updated_at.isoformat(),
            }
            for system in sorted(state.systems.values(), key=lambda x: (x.name, x.id))
            if system.status == "active" and system.tier == TIERS[0] and system.id not in named
        ]

    def list_obligations(
        self,
        principal: Principal,
        system_id: str | None = None,
        unmet_only: bool = False,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict:
        """Pallas's expected controls (DESIGN 10.8), each with its state:
        the publishers' current result, any exception, the gaps it is in,
        and the controls the caller can see that say they meet it. What is
        expected of a system is the company's policy, so anyone may read it;
        what the register says of its risks is not."""
        from . import obligations

        state = self.store.read()
        rows = []
        for k in sorted(state.obligations):
            ob = state.obligations[k]
            if ob.status != "active" or (system_id and ob.system != system_id):
                continue
            met = obligations.meeting(state, ob, planned=True)
            in_place = [c for c in met if c.planned_for is None]
            if unmet_only and in_place:
                continue
            result = obligations.current_result(state, ob.system, ob.sub_control)
            system = state.systems.get(ob.system)
            rows.append(
                {
                    "system": ob.system,
                    "system_name": system.name if system else None,
                    "sub_control": ob.sub_control,
                    "untrusted_statement": ob.statement,
                    "type": ob.type,
                    "common_control": ob.common_control,
                    "basis": ob.basis,
                    "frameworks": ob.frameworks,
                    "owner": (ob.owner or {}).get("email"),
                    "effective_from": ob.effective_from,
                    "provisional": ob.provisional,
                    "exception": ob.exception,
                    "result": result[0] if result else None,
                    "result_since": result[1].isoformat() if result else None,
                    "gaps": [g for g, _ in obligations.gaps(state, ob)],
                    "met_by": [
                        {
                            "control_id": c.id,
                            "risk_id": c.risk_id,
                            "planned": c.planned_for is not None,
                        }
                        for c in met
                        if self._can_see(state, principal, state.risks[c.risk_id].scope_id)
                    ],
                    "met": bool(in_place),
                }
            )
        try:
            start = int(cursor) if cursor else 0
            size = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            raise AletheiaError("invalid_input", "cursor or limit is not valid") from None
        return {
            "obligations": rows[start : start + size],
            "next_cursor": str(start + size) if start + size < len(rows) else None,
            "total": len(rows),
            "feed": self._feed_health(
                next(
                    (k for k in sorted(state.feed_cursors) if k.endswith("/expected-controls")),
                    None,
                )
            ),
        }

    @staticmethod
    def _register_key(state) -> str | None:
        """The feed the third-party register was read from, if it has been."""
        return next((k for k in sorted(state.feed_cursors) if k.endswith("/third-parties")), None)

    def _ended_third_parties(self, state, mine: set[str]) -> list[dict]:
        """An active risk that still names a third party the relationship
        with which has ended (DESIGN 10.11): for the risk's owner."""
        out = []
        for risk in sorted(state.active_risks(), key=lambda r: r.id):
            if risk.scope_id not in mine:
                continue
            for name in risk.spec.third_parties:
                party = state.third_parties.get(name)
                if party is None or not party.ended:
                    continue
                out.append(
                    {
                        "type": "review_ended_third_party",
                        "risk_id": risk.id,
                        "title": risk.spec.title,
                        "scope": self._scope_name(state, risk.scope_id),
                        "third_party": party.id,
                        "name": party.name,
                        "how": "Pallas's register says the relationship has ended. If the "
                        "risk is gone with it, retire the risk; if it is now about another "
                        "third party, name that one (propose_risk_change, third_parties).",
                        "since": party.updated_at.isoformat(),
                    }
                )
        return out

    def _link_record(self, state: RegisterState, risk, link) -> dict:
        """What the years on record say of a link's strength, where the
        driver has any while the risk was on the register."""
        found = driverrecord.link(state, risk, link, self.store.clock())
        return {"record": found} if found else {}

    def _driver_records(self, state: RegisterState, principal: Principal) -> list[dict]:
        """For the risk function: what was stated about a driver that the
        years on record are ten to one against (DESIGN 10.12)."""
        if "risk_function" not in self._roles(state, principal):
            return []
        items = []

        def since(d) -> str:
            # When its latest year went on the record.
            return max(ev.recorded_at for ev in d.evidence if ev.year is not None).isoformat()

        for d in sorted(state.drivers.values(), key=lambda d: d.id):
            found = driverrecord.stays(d)
            if found and found["flagged"]:
                items.append(
                    {
                        "type": "review_driver_stays",
                        "driver_id": d.id,
                        "name": d.name,
                        "record": found,
                        "how": "Look at get_driver's years_on_record. Set what the record "
                        "supports with set-driver (stays, or a range where unsure), or "
                        "leave it where the years are too few to trust.",
                        "since": since(d),
                    }
                )
        now = self.store.clock()
        for risk in sorted(state.active_risks(), key=lambda r: r.id):
            for link in risk.spec.drivers:
                found = driverrecord.link(state, risk, link, now)
                if found and found["flagged"] and link.driver_id in state.drivers:
                    items.append(
                        {
                            "type": "review_driver_link",
                            "risk_id": risk.id,
                            "title": risk.spec.title,
                            "scope": self._scope_name(state, risk.scope_id),
                            "owner": state.scopes[risk.scope_id].owner,
                            "driver_id": link.driver_id,
                            "driver": state.drivers[link.driver_id].name,
                            "frequency_multiplier": link.frequency_multiplier,
                            "requires": link.requires,
                            "record": found,
                            "how": "The risk's events have not fallen in the years the "
                            "link says. Its owner can propose the link the record "
                            "supports, with a range where unsure; a few years prove "
                            "little either way.",
                            "since": since(state.drivers[link.driver_id]),
                        }
                    )
        return items

    @staticmethod
    def _hourly_offer(state: RegisterState, risk, link) -> dict:
        """For a link that strikes, on a driver whose incident has a length,
        with no cost of an hour said: what the tiers of the systems the risk
        names would price an hour at (DESIGN 10.10). An offer to whoever
        owns the risk; the simulation uses the risk's magnitude until they
        put a cost on the link."""
        driver = state.drivers.get(link.driver_id)
        if link.strikes is None or link.cost_per_hour is not None or driver is None:
            return {}
        if driver.lasts_hours is None:
            return {}
        offers = []
        for sid in risk.spec.systems:
            system = state.systems.get(sid)
            price = state.tier_prices.get(system.tier) if system and system.tier else None
            if price is not None:
                offers.append(
                    {
                        "system": system.name,
                        "tier": system.tier,
                        "per_hour": price.per_hour.model_dump(exclude_none=True),
                    }
                )
        return {"cost_per_hour_by_tier": offers} if offers else {}

    _LINK_AS_SAID = ("frequency_with", "frequency_without", "multiplier_range", "cost_per_hour")

    @staticmethod
    def _every_influence(d: Driver) -> float | None:
        up = [i.odds_multiplier for i in d.influenced_by if i.odds_multiplier > 1]
        if not up:
            return None
        belief = inference.driver_belief(d)
        p = belief.a / (belief.a + belief.b) if belief else d.probability
        p = min(max(p, 1e-12), 1 - 1e-12)
        odds = p / (1 - p) * math.prod(up)
        return _p(odds / (1 + odds))

    @staticmethod
    def _every_driver_present(risk, beliefs) -> dict | None:
        """What a risk's links add up to when every driver that makes it
        likelier is present at once (DESIGN 10.12): multipliers stack, and
        the product is what nobody was asked about. None without links."""
        up = [x.frequency_multiplier for x in risk.spec.drivers if x.frequency_multiplier > 1]
        if not up:
            return None
        times = math.prod(up)
        rate = beliefs.frequency.shape / beliefs.frequency.rate
        if beliefs.vulnerability is not None:
            v = beliefs.vulnerability
            rate *= v.a / (v.a + v.b)
        return {
            "drivers": len(up),
            "times_as_frequent": round(times, 4),
            "events_per_year": round(rate * times, 4),
        }

    def _third_party_gaps(self, state, principal: Principal) -> list[dict]:
        """The risk function's actions on third parties (DESIGN 10.11): one
        in use that no active risk reaches, those serving the most critical
        systems first; and one reached by risks in several scopes where no
        driver is shared across two of those scopes, which is a shared
        condition nobody has modelled. Nothing is linked by itself."""
        if "risk_function" not in self._roles(state, principal):
            return []
        unreached, shared = [], []
        linking: list[dict] = []
        for party in sorted(state.third_parties.values(), key=lambda p: (p.name, p.id)):
            if party.ended:
                continue
            reaching = thirdparties.reaching(state, party)
            systems = self._systems_view(state, thirdparties.served(party))
            tiers = [TIERS.index(x["tier"]) for x in systems if x["tier"] in TIERS]
            base = {
                "third_party": party.id,
                "title": party.name,
                "systems": systems,
                "most_critical_tier": TIERS[min(tiers)] if tiers else None,
            }
            group = {x.id for x in thirdparties.subsidiaries(state, party)} | (
                {party.parent} if party.parent else set()
            )
            if not reaching:
                unreached.append(
                    (
                        min(tiers, default=len(TIERS)),
                        base
                        | {
                            "type": "name_risks_for_third_party",
                            "how": "No active risk names it, a system that depends on it, "
                            "or a third party belonging to it. Name it on the risks it is "
                            "behind (propose_risk_change, third_parties), or propose the "
                            "risk that is missing.",
                            "since": party.known_from.isoformat(),
                        },
                    )
                )
                continue
            # A failure of it already held as a driver: the risks that reach
            # it and are not linked, nor proposed to be, are the ones a
            # failure would reach and the model does not.
            for driver in sorted(state.drivers.values(), key=lambda d: d.id):
                if driver.third_party != party.id:
                    continue
                asked = {
                    p.risk_id
                    for p in state.proposals.values()
                    if p.status == "pending"
                    and p.kind == "risk_change"
                    and any(
                        isinstance(x, dict) and x.get("driver_id") == driver.id
                        for x in ((p.change or {}).get("drivers") or [])
                    )
                }
                unlinked = [
                    (r, way)
                    for r, way, _ in reaching
                    if r.id not in asked and all(x.driver_id != driver.id for x in r.spec.drivers)
                ]
                if unlinked:
                    linking.append(
                        base
                        | {
                            "type": "link_risks_to_third_party_driver",
                            "driver_id": driver.id,
                            "event": driver.event,
                            "tolerance": driver.tolerance,
                            "risks": [
                                {
                                    "risk_id": r.id,
                                    "title": r.spec.title,
                                    "scope": self._scope_name(state, r.scope_id),
                                    "reaches": way,
                                    # What to send as `drivers`, with this one added.
                                    "drivers_now": [x.model_dump() for x in r.spec.drivers],
                                }
                                for r, way in unlinked
                            ],
                            "how": "These risks reach the third party and are not linked to "
                            f"its {driver.event}. For each one it would make likelier, propose "
                            "the link (propose_risk_change, drivers: drivers_now plus this "
                            "driver with a frequency_multiplier, requires where the risk "
                            "cannot happen without it, or strikes where the failure itself "
                            "would cause it a loss); its owner decides. A linked risk's "
                            "own frequency then reads as its rate in a year without the "
                            "failure, so say so if it was estimated with such years in it.",
                            "since": max(r.created_at for r, _ in unlinked).isoformat(),
                        }
                    )
            scopes = sorted({r.scope_id for r, _, _ in reaching})
            by_driver: dict[str, set[str]] = {}
            for risk, _, _ in reaching:
                for link in risk.spec.drivers:
                    by_driver.setdefault(link.driver_id, set()).add(risk.scope_id)
            if len(scopes) > 1 and not any(len(s) > 1 for s in by_driver.values()):
                shared.append(
                    base
                    | {
                        "type": "model_third_party_as_driver",
                        "risks": [r.id for r, _, _ in reaching],
                        "scopes": scopes,
                        "how": "Risks in several scopes depend on it and share no driver, "
                        "so the model treats its failure in each as unrelated. If one "
                        "failure would reach them together, make that failure a driver "
                        "(draft_catalogue_change or set-driver, with third_party, event "
                        "and tolerance as in suggested_driver, and your range for how "
                        "likely it is in a year). You are then shown the risks to link.",
                        # One driver for each kind of failure that would reach
                        # them: outage, breach, insolvency. The tolerance is
                        # the company's own (an outage longer than it can
                        # bear), and the probability is the chance of that.
                        "suggested_driver": {
                            "third_party": party.id,
                            "event": "outage, breach or insolvency",
                            "tolerance": "what counts as the failure for the company",
                            "name": f"{party.name}: <event>",
                            # Failures elsewhere in its group that may bring
                            # this one on (influenced_by).
                            "drivers_in_its_group": [
                                {"driver_id": d.id, "name": d.name, "event": d.event}
                                for d in sorted(state.drivers.values(), key=lambda d: d.id)
                                if d.third_party is not None
                                and d.third_party != party.id
                                and d.third_party in group
                            ],
                        },
                        "since": max(r.created_at for r, _, _ in reaching).isoformat(),
                    }
                )
        return [item for _, item in sorted(unreached, key=lambda x: x[0])] + shared + linking

    @staticmethod
    def _catalog_key(state) -> str | None:
        """The feed the catalog was read from, if it has been."""
        return next((k for k in sorted(state.feed_cursors) if k.endswith("/catalog")), None)

    def get_risk(self, principal: Principal, risk_id: str, as_of: str | None = None) -> dict:
        state, when = self._read(as_of)
        risk = self._risk(state, principal, risk_id)
        beliefs = inference.current_beliefs(risk)
        trials = exp.Trials(state, self.store)
        own = trials.risk(risk.id)
        out = self._risk_summary(risk) | {
            "with_every_driver_present": self._every_driver_present(risk, beliefs),
            "untrusted_description": risk.spec.description,
            "arises_from": risk.spec.arises_from,
            "reference_class": risk.spec.reference_class,
            "pooled_with_class": self._pooled_view(risk.pooled),
            "class_has_moved": (
                (self._repool(state, risk)[2] or None) if risk.status == "active" else None
            ),
            "owner": state.scopes[risk.scope_id].owner,
            "apportionment": risk.apportionment,
            # How each link was said, where it was said as two frequencies or
            # with a range on its strength, is shown with it.
            "drivers": [
                {
                    k: v
                    for k, v in link.model_dump().items()
                    if v is not None or k not in self._LINK_AS_SAID
                }
                | self._hourly_offer(state, risk, link)
                | self._link_record(state, risk, link)
                for link in risk.spec.drivers
            ],
            # The Nomos systems it bears on, as Nomos's catalog last said.
            "systems": self._systems_view(state, risk.spec.systems),
            # The third parties it is about, as Pallas's register last said.
            "third_parties": self._third_parties_view(state, risk.spec.third_parties),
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
            **self._raises_view(state, principal, risk, own),
            # Controls, on any risk, that move a driver this one depends on.
            "drivers_moved_by_controls": self._movers_view(state, risk=risk),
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

    MAX_LINK_PAIRS = 10

    def _possible_links(self, state, principal: Principal) -> list[dict]:
        """Links that may be missing (DESIGN 10.12): for the risk function,
        one action per system that two or more active risks depend on, by
        naming it or through a working control that names it, where some
        pair of them shares no driver and no condition and neither raises
        the other. The model treats such a pair as having nothing to do with
        each other. Nothing is linked by itself: the risk function models
        the shared cause, or says there is none."""
        if "risk_function" not in self._roles(state, principal):
            return []
        on: dict[str, dict[str, str]] = {}
        for risk in state.active_risks():
            for system in risk.spec.systems:
                on.setdefault(system, {})[risk.id] = "system"
            for control in exp.working_controls(state, risk):
                for system in control.systems:
                    on.setdefault(system, {}).setdefault(risk.id, "control")
        settled = set(state.independent_risks)
        raises = {(r.id, x.risk_id) for r in state.active_risks() for x in r.spec.raises}
        causes: dict[str, set] = {}

        def of(rid: str) -> set:
            if rid not in causes:
                risk = state.risks[rid]
                found = {("driver", x.driver_id) for x in risk.spec.drivers}
                found |= {("condition", c.id) for _, c in exp.condition_links(state, risk)}
                for control in exp.working_controls(state, risk):
                    found |= {
                        ("condition", c.id) for _, c in exp.control_condition_links(state, control)
                    }
                causes[rid] = found
            return causes[rid]

        items, seen = [], set()
        for system in sorted(on):
            known = state.systems.get(system)
            if known is not None and known.status != "active":
                continue
            pairs = []
            for a, b in itertools.combinations(sorted(on[system]), 2):
                if (
                    f"{a}|{b}" in settled
                    or (a, b) in seen
                    or (a, b) in raises
                    or (b, a) in raises
                    or of(a) & of(b)
                ):
                    continue
                # A pair is offered once, under the first system it shares.
                seen.add((a, b))
                pairs.append((a, b))
            if not pairs:
                continue
            items.append(
                {
                    "type": "review_possible_link",
                    "title": (known.name if known else None) or system,
                    **self._systems_view(state, [system])[0],
                    "pairs": [
                        {
                            "risk_ids": [a, b],
                            "risks": [
                                {
                                    "risk_id": rid,
                                    "title": state.risks[rid].spec.title,
                                    "scope": self._scope_name(state, state.risks[rid].scope_id),
                                    # By naming the system, or through a control on it.
                                    "depends_through": on[system][rid],
                                }
                                for rid in (a, b)
                            ],
                        }
                        for a, b in pairs[: self.MAX_LINK_PAIRS]
                    ],
                    "pairs_not_shown": max(0, len(pairs) - self.MAX_LINK_PAIRS),
                    "how": "These risks depend on the same system and share no driver or "
                    "condition, so the model treats them as unrelated. Where one cause "
                    "would reach both (the system failing, the team behind it stretched), "
                    "make it a condition or a driver and propose the links "
                    "(draft_catalogue_change, propose_risk_change). Where there is none, "
                    "say so with mark_risks_independent and they are not offered again.",
                    "since": max(state.risks[r].created_at for p in pairs for r in p).isoformat(),
                }
            )
        return items

    def mark_risks_independent(
        self,
        principal: Principal,
        risk_ids: list[str],
        rationale: str,
        idempotency_key: str,
    ) -> dict:
        """Say that two risks offered for a possible link share no cause, so
        they are no longer offered. For the risk function, whose question it
        is what moves together."""
        if (
            not isinstance(risk_ids, list)
            or len(risk_ids) != 2
            or len(set(map(str, risk_ids))) != 2
        ):
            raise AletheiaError("invalid_input", "risk_ids names two different risks")
        if not str(rationale or "").strip():
            raise AletheiaError("invalid_input", "say why nothing would reach both")

        def run(tx, record):
            state = tx.state
            if "risk_function" not in self._roles(state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier",
                    "only the risk function can say two risks share no cause",
                )
            for rid in map(str, risk_ids):
                if rid not in state.risks:
                    raise _not_found("risk")
                if state.risks[rid].status != "active":
                    raise AletheiaError("conflict", f"{rid} has been retired")
            pair = sorted(map(str, risk_ids))
            result = {"risk_ids": pair, "marked_independent": True}
            if "|".join(pair) not in state.independent_risks:
                record("risks_marked_independent", {"risk_ids": pair}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run, "mark_risks_independent")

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
            # Where it tends to last without being permanent: the chance it
            # is held over from a year it was present in, or the range.
            "stays": d.stays_range.model_dump(exclude_none=True) if d.stays_range else d.stays,
            # Where its being present is one incident with a length, in hours.
            **(
                {"lasts_hours": d.lasts_hours.model_dump(exclude_none=True)}
                if d.lasts_hours
                else {}
            ),
            "later": [x.model_dump() for x in d.later],
            # Where it is a third party's failure: whose, which, and what
            # counts as one for the company (DESIGN 10.12).
            "third_party": (
                self._third_parties_view(state, [d.third_party])[0] | {"event": d.event}
                if d.third_party
                else None
            ),
            "tolerance": d.tolerance or None,
            "influenced_by": [
                {
                    "driver_id": i.driver_id,
                    "name": state.drivers[i.driver_id].name,
                    "odds_multiplier": i.odds_multiplier,
                }
                | i.as_said()
                for i in d.influenced_by
            ],
            # Its chance in a year when every driver that makes it likelier
            # is present at once: multipliers stack, and the product is what
            # nobody was asked about.
            "chance_with_every_influence": self._every_influence(d),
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
                    "severity_multiplier": link.severity_multiplier,
                    "strikes": link.strikes,
                }
                for r in state.active_risks()
                for link in r.spec.drivers
                if link.driver_id == d.id and self._can_see(state, principal, r.scope_id)
            ],
        }
        on_record = driverrecord.years(d)
        if on_record:
            # The calendar years it is on record for, and what they say of
            # whether it stays once present.
            out["years_on_record"] = {
                "present": sorted(y for y, x in on_record.items() if x),
                "absent": sorted(y for y, x in on_record.items() if not x),
            }
            found = driverrecord.stays(d)
            if found:
                out["stays_record"] = found
        moved_by = self._movers_view(state, driver=d)
        if moved_by:
            # Controls that act on the driver itself in the years they work.
            out["moved_by_controls"] = moved_by
            without = state.model_copy(
                update={
                    "controls": {
                        cid: c.model_copy(
                            update={
                                "moves_drivers": [e for e in c.moves_drivers if e.driver_id != d.id]
                            }
                        )
                        for cid, c in state.controls.items()
                    }
                }
            )
            out["probability_in_a_year_without_them"] = _p(exp.World(without).driver(d.id).mean())
        followed_by = [
            {"condition_id": c.id, "name": c.name, "odds_multiplier": f.odds_multiplier}
            | f.as_said()
            for c in sorted(state.conditions.values(), key=lambda c: c.name)
            for f in c.follows
            if f.driver_id == d.id and self._can_see(state, principal, c.scope_id)
        ]
        if followed_by:
            # Conditions inside the company that are likelier to be out of
            # their usual state in a year it is present.
            out["conditions_following_it"] = followed_by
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

    def list_harm_classes(self, principal: Principal) -> dict:
        """The harm classes an intangible risk may be in, and how many active
        risks each has."""
        state = self.store.read()
        used: dict[str, int] = {}
        for r in state.active_risks():
            if r.spec.harm_class:
                used[r.spec.harm_class] = used.get(r.spec.harm_class, 0) + 1
        return {
            "harm_classes": [
                c.model_dump() | {"active_risks": used.get(c.id, 0)}
                for c in state.harm_classes_in_order()
            ]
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
