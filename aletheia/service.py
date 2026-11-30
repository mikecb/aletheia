"""Every operation Aletheia offers. The tool interface and the command line are
thin wrappers over this module; all authority checks and all business rules
live here, and every change goes through the ledger."""

from __future__ import annotations

import copy
import math
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from . import exposure as exp
from . import inference
from .model import (
    HARM_CLASSES,
    AletheiaError,
    Budget,
    Draft,
    Driver,
    Entry,
    Evidence,
    Limits,
    Principal,
    Proposal,
    Risk,
    RiskSpec,
    Scope,
    Settings,
)
from .state import RegisterState, fold
from .store import Store, Transaction

ROLES = ("risk_function", "audit")


def _new(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _money(x: float) -> str:
    return str(int(round(x)))


def _p(x: float) -> float:
    return round(float(x), 6)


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


class _ReadThrough:
    """Reads cached trial vectors but never stores hypothetical ones."""

    def __init__(self, store: Store):
        self._store = store

    def get_trials(self, key):
        return self._store.get_trials(key)

    def put_trials(self, key, trials):
        return None


class Service:
    def __init__(self, store: Store):
        self.store = store

    # --- authority -----------------------------------------------------------

    @staticmethod
    def _roles(state: RegisterState, principal: Principal) -> list[str]:
        return state.roles.get(principal.id, [])

    def _sees_all(self, state: RegisterState, principal: Principal) -> bool:
        return bool(self._roles(state, principal))

    def _can_see(self, state: RegisterState, principal: Principal, scope_id: str) -> bool:
        if scope_id not in state.scopes:
            return False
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
    ) -> dict:
        if not key or not isinstance(key, str):
            raise AletheiaError("invalid_input", "idempotency_key is required")
        if not rationale or not rationale.strip():
            raise AletheiaError("invalid_input", "rationale is required")
        with self.store.transaction() as tx:
            earlier = tx.state.results.get(f"{principal.id}\x1f{key}")
            if earlier is not None:
                return earlier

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
                        recorded_at=self.store.clock(),
                    )
                )

            return fn(tx, record)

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

    def grant_role(self, principal: Principal, to: str, role: str) -> dict:
        self._require_human(principal, "grant roles")
        if role not in ROLES:
            raise AletheiaError("invalid_input", f"role must be one of {', '.join(ROLES)}")

        def run(tx, record):
            root = tx.state.root()
            if root is None or root.owner != principal.id:
                raise AletheiaError(
                    "not_permitted_for_tier", "only the company owner can grant roles"
                )
            result = {"principal": to, "role": role}
            record("role_granted", {"principal": to, "role": role}, result)
            return result

        return self._write(principal, f"grant:{to}:{role}", f"Grant {role} to {to}.", run)

    def set_driver(self, principal: Principal, driver: dict, rationale: str, key: str) -> dict:
        """Create or revise a shared driver. The driver catalogue belongs to
        the risk function."""
        self._require_human(principal, "change drivers")
        d = _parse(Driver, driver, "driver")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can change drivers"
                )
            result = {"driver_id": d.id}
            record("driver_set", {"driver": d.model_dump()}, result)
            return result

        return self._write(principal, key, rationale, run)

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

    def list_my_actions(self, principal: Principal) -> dict:
        state = self.store.read()
        mine = {s.id for s in self._owned(state, principal)}
        items: list[dict] = []
        for prop in state.proposals.values():
            if prop.status == "pending" and prop.scope_id in mine:
                items.append(
                    {
                        "type": "decide_proposal",
                        "proposal_id": prop.id,
                        "scope_id": prop.scope_id,
                        "title": prop.spec.title,
                        "proposed_by": prop.proposed_by,
                        "untrusted_rationale": prop.rationale,
                        "since": prop.created_at.isoformat(),
                    }
                )
        for draft in state.drafts.values():
            if draft.status == "waiting" and draft.approver == principal.id:
                items.append(
                    {
                        "type": "commit_draft",
                        "draft_id": draft.id,
                        "kind": draft.kind,
                        "drafted_by": draft.drafted_by,
                        "how": "A person must commit this on the approval surface.",
                        "since": draft.created_at.isoformat(),
                    }
                )
        items.sort(key=lambda i: i["since"])
        return {"actions": items}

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
            **self._status_view(exp.budget_status(state, e)),
        }

    @staticmethod
    def _status_view(status: dict) -> dict:
        limits = {}
        for name, lim in status["limits"].items():
            money = not name.startswith("intangible")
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
                "eal": _money(c[0]),
                "tail_contribution": _money(c[1]),
                "tail_share": round(c[1] / e.tail, 4) if e.tail > 0 else 0.0,
            }
            for rid, c in top
        ]
        over_single = []
        if budget and budget.single_risk_limit is not None:
            for risk in state.active_risks():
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
            "children": [
                {"scope_id": c.id, "name": c.name, "owner": c.owner}
                | self._scope_view(state, trials, c.id)
                for c in state.children(scope.id)
            ],
            "top_contributors": contributors,
            "intangible_risks": intangible,
            "over_single_risk_limit": over_single,
        }

    def _risk_summary(self, risk: Risk) -> dict:
        return {
            "risk_id": risk.id,
            "title": risk.spec.title,
            "scope_id": risk.scope_id,
            "origin": risk.spec.origin,
            "harm_class": risk.spec.harm_class,
            "status": risk.status,
            "evidence_count": len(risk.evidence),
        }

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
            "owner": state.scopes[risk.scope_id].owner,
            "apportionment": risk.apportionment,
            "drivers": [link.model_dump() for link in risk.spec.drivers],
            "estimate": inference.summarize(beliefs),
            "events_per_year": _p(own.events.mean()),
            "probability_of_any_event": _p((own.events > 0).mean()),
            "as_of": when.isoformat() if when else None,
            "created_at": risk.created_at.isoformat(),
        }
        if own.loss is not None:
            from . import simulation

            out |= {
                "eal": _money(own.loss.mean()),
                "tail": _money(simulation.tail_loss(own.loss, state.settings)),
            }
        return out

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
                "belief": getattr(beliefs, factor).model_dump(),
                "summary": inference.summarize(beliefs)[factor],
            }
        ]
        for ev in risk.evidence:
            beliefs = inference.update(beliefs, ev.factor, ev.observations)
            if ev.factor != factor:
                continue
            chain.append(
                {
                    "step": "evidence",
                    "evidence_id": ev.id,
                    "kind": "observed",
                    "observations": ev.observations,
                    "untrusted_summary": ev.summary,
                    "source_ref": ev.source_ref,
                    "derived_from": ev.derived_from,
                    "submitted_by": ev.submitted_by,
                    "recorded_at": ev.recorded_at.isoformat(),
                    "belief": getattr(beliefs, factor).model_dump(),
                    "summary": inference.summarize(beliefs)[factor],
                }
            )
        return {"risk_id": risk.id, "factor": factor, "chain": chain}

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

    def list_drivers(self, principal: Principal) -> dict:
        state = self.store.read()
        out = []
        for d in sorted(state.drivers.values(), key=lambda d: d.name):
            linked = [
                {
                    "risk_id": r.id,
                    "title": r.spec.title,
                    "frequency_multiplier": link.frequency_multiplier,
                }
                for r in state.active_risks()
                for link in r.spec.drivers
                if link.driver_id == d.id and self._can_see(state, principal, r.scope_id)
            ]
            out.append(
                {
                    "driver_id": d.id,
                    "name": d.name,
                    "description": d.description,
                    "probability_in_a_year": d.probability,
                    "risks": linked,
                }
            )
        return {"drivers": out}

    # --- proposals -----------------------------------------------------------

    def _check_spec(self, state: RegisterState, principal: Principal, spec: RiskSpec) -> None:
        self._scope(state, principal, spec.scope_id)
        for link in spec.drivers:
            if link.driver_id not in state.drivers:
                raise AletheiaError("invalid_input", f"unknown driver {link.driver_id!r}")
        for target in spec.apportionment or {}:
            if target not in state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {target!r} in apportionment")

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
            record("risk_proposed", {"proposal": proposal.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, rationale, run)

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
            if proposal is None or not self._can_see(state, principal, proposal.scope_id):
                raise _not_found("proposal")
            self._require_owner(state.scopes[proposal.scope_id], principal, "decide this proposal")
            if proposal.status != "pending":
                raise AletheiaError("conflict", f"this proposal was already {proposal.status}")
            if decision == "reject":
                result = {"proposal_id": proposal.id, "status": "rejected"}
                record(
                    "proposal_decided", {"proposal_id": proposal.id, "status": "rejected"}, result
                )
                return result
            spec = proposal.spec
            if amendments:
                if "scope_id" in amendments and amendments["scope_id"] != spec.scope_id:
                    raise AletheiaError(
                        "invalid_input", "an amendment cannot move the risk to another scope"
                    )
                spec = _parse(RiskSpec, spec.model_dump() | amendments, "amendments")
                self._check_spec(state, principal, spec)
            priors = inference.priors_from_spec(spec, state.settings)
            risk_id = _new("risk")
            result = {
                "proposal_id": proposal.id,
                "status": "accepted",
                "risk_id": risk_id,
                "amended": bool(amendments),
            }
            record(
                "proposal_decided",
                {
                    "proposal_id": proposal.id,
                    "status": "accepted",
                    "risk_id": risk_id,
                    "spec": spec.model_dump(),
                    "priors": priors.model_dump(),
                },
                result,
            )
            return result

        return self._write(principal, idempotency_key, rationale, run)

    # --- evidence ------------------------------------------------------------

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
    ) -> dict:
        if kind == "judged":
            raise AletheiaError(
                "invalid_input",
                "judged evidence is not available yet; submit observed evidence "
                "(counts, test results, costs)",
            )
        if kind != "observed":
            raise AletheiaError("invalid_input", "kind is observed or judged")
        if not effects or not isinstance(effects, list):
            raise AletheiaError("invalid_input", "effects must list at least one factor")
        source = source or {}
        ref, derived = source.get("ref"), source.get("derived_from")

        def run(tx, record):
            state = tx.state
            risk = self._risk(state, principal, risk_id)
            if risk.status != "active":
                raise AletheiaError("conflict", "this risk has been retired")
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
            before = self._measures(state, risk.scope_id)
            beliefs = inference.current_beliefs(risk)
            now = self.store.clock()
            recorded = []
            for effect in effects:
                if not isinstance(effect, dict) or "factor" not in effect:
                    raise AletheiaError("invalid_input", "each effect needs a factor")
                obs = effect.get("observations")
                if not isinstance(obs, dict):
                    raise AletheiaError("invalid_input", "observed evidence needs observations")
                beliefs = inference.update(beliefs, effect["factor"], obs)
                recorded.append(
                    Evidence(
                        id=_new("ev"),
                        factor=effect["factor"],
                        observations=obs,
                        summary=summary or "",
                        source_ref=ref,
                        derived_from=derived,
                        submitted_by=principal.id,
                        recorded_at=now,
                    )
                )
            result: dict[str, Any] = {
                "outcome": "applied",
                "reason": "Observed evidence is applied at any size.",
                "risk_id": risk.id,
                "evidence_ids": [ev.id for ev in recorded],
            }
            updated = state.model_copy(deep=True)
            updated.risks[risk.id].evidence.extend(recorded)
            after = self._measures(updated, risk.scope_id)
            result["effect"] = {
                "scope_id": risk.scope_id,
                "eal": {"before": before["eal"], "after": after["eal"]},
                "tail": {"before": before["tail"], "after": after["tail"]},
                "budget_state": {"before": before["budget_state"], "after": after["budget_state"]},
            }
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
        problems = exp.check_allocations(trial, {b.scope_id for b in budgets})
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

    def _scope_effects(self, state: RegisterState, payload: dict) -> list[Scope]:
        action = payload.get("action")
        if action == "add":
            parent = state.scopes.get(payload.get("parent_id"))
            name, owner = payload.get("name"), payload.get("owner")
            if parent is None:
                raise AletheiaError("stale_draft", "the parent scope no longer exists")
            if not name or not owner:
                raise AletheiaError("invalid_input", "a new scope needs a name and an owner")
            if any(c.name.lower() == name.lower() for c in state.children(parent.id)):
                raise AletheiaError("conflict", f"{parent.name} already has a scope named {name}")
            return [Scope(id=payload["new_id"], name=name, parent_id=parent.id, owner=owner)]
        if action == "change_owner":
            scope = state.scopes.get(payload.get("scope_id"))
            if scope is None:
                raise AletheiaError("stale_draft", "the scope no longer exists")
            if not payload.get("owner"):
                raise AletheiaError("invalid_input", "a new owner is required")
            return [scope.model_copy(update={"owner": payload["owner"]})]
        raise AletheiaError(
            "invalid_input", "action is add or change_owner; moves and merges are not available yet"
        )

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
    ) -> dict:
        def run(tx, record):
            state = tx.state
            if action == "add":
                authority = self._scope(state, principal, parent_id)
                payload = {
                    "action": "add",
                    "parent_id": parent_id,
                    "name": name,
                    "owner": owner,
                    "new_id": _new("scope"),
                }
            else:
                target = self._scope(state, principal, scope_id)
                # An owner is appointed from above; the company owner appoints their successor.
                authority = state.scopes[target.parent_id] if target.parent_id else target
                payload = {"action": action, "scope_id": scope_id, "owner": owner}
            self._require_owner(authority, principal, "change the scopes beneath it")
            scopes = self._scope_effects(state, payload)
            return self._record_draft(
                tx,
                record,
                principal,
                "scope_change",
                payload,
                authority.owner,
                rationale,
                {"would_set": [s.model_dump() for s in scopes]},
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
            **preview,
        }
        record("draft_created", {"draft": draft.model_dump(mode="json")}, result)
        return result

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
            try:
                if draft.kind == "budget_allocation":
                    effects = {
                        "budgets": [
                            b.model_dump() for b in self._budget_effects(state, draft.payload)
                        ]
                    }
                else:
                    effects = {
                        "scopes": [
                            s.model_dump() for s in self._scope_effects(state, draft.payload)
                        ]
                    }
            except AletheiaError as e:
                raise AletheiaError(
                    "stale_draft",
                    f"the register has changed since this was drafted: {e.message}",
                ) from None
            result = {"draft_id": draft.id, "status": "committed", **effects}
            record("draft_committed", {"draft_id": draft.id, **effects}, result)
            return result

        return self._write(principal, f"{decision}:{draft_id}", f"{decision} {draft_id}", run)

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
        return {
            "hypothetical": True,
            "scopes": report,
            "largest_contribution_changes": [m[1] for m in moved[:10]],
        }

    def _apply_hypothetical(
        self, after: RegisterState, principal: Principal, change: dict, i: int
    ) -> None:
        kind = change.get("type") if isinstance(change, dict) else None
        s = after.settings
        if kind == "add_risk":
            spec = _parse(RiskSpec, change["risk"], f"change {i}")
            self._check_spec(after, principal, spec)
            rid = f"hypothetical_{i}"
            after.risks[rid] = Risk(
                id=rid,
                spec=spec,
                priors=inference.priors_from_spec(spec, s),
                created_at=self.store.clock(),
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
            fresh = inference.priors_from_spec(spec, s)
            risk.spec = spec
            # A restated factor starts over; evidence on other factors still counts.
            risk.priors = risk.priors.model_copy(update={f: getattr(fresh, f) for f in fields})
            risk.evidence = [ev for ev in risk.evidence if ev.factor not in fields]
        elif kind == "add_evidence":
            risk = self._risk(after, principal, change["risk_id"])
            inference.update(
                inference.current_beliefs(risk), change["factor"], change["observations"]
            )
            risk.evidence.append(
                Evidence(
                    id=f"hypothetical_{i}",
                    factor=change["factor"],
                    observations=change["observations"],
                    summary="hypothetical",
                    submitted_by=principal.id,
                    recorded_at=self.store.clock(),
                )
            )
        elif kind == "move_risk":
            risk = self._risk(after, principal, change["risk_id"])
            target = self._scope(after, principal, change["to"])
            if risk.spec.apportionment is not None:
                raise AletheiaError(
                    "invalid_input",
                    f"change {i}: an apportioned risk cannot be moved in a what-if yet",
                )
            risk.spec = risk.spec.model_copy(update={"scope_id": target.id})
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
            problems = exp.check_allocations(after, {src.id, dst.id})
            if problems:
                raise AletheiaError("invalid_input", f"change {i}: " + "; ".join(problems))
        else:
            raise AletheiaError(
                "invalid_input",
                f"change {i}: type is add_risk, retire_risk, change_estimate, "
                "add_evidence, move_risk, or move_budget",
            )

    # --- integrity -----------------------------------------------------------

    def verify(self) -> dict:
        """Check that the register equals a replay of the ledger."""
        entries = self.store.entries()
        replayed = fold(entries).model_dump(mode="json")
        current = self.store.read().model_dump(mode="json")
        return {"entries": len(entries), "consistent": replayed == current}
