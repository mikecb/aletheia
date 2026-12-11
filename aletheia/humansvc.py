"""Actions only a person may take. Part of Service (service.py)."""

from __future__ import annotations

from typing import Any

from . import exposure as exp
from . import (
    reorg,
    svcbase,
)
from .model import (
    AletheiaError,
    Budget,
    Draft,
    Limits,
    Principal,
    Signal,
)
from .state import RegisterState
from .svcbase import (
    _money,
    _not_found,
    _parse,
    _public_url,
)


class HumanMixin:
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
        self._check_limit_classes(state, budgets)
        trial = state.model_copy(deep=True)
        for b in budgets:
            trial.budgets[b.scope_id] = b
        problems = exp.check_allocations(trial, {b.scope_id for b in budgets}, self.store)
        if problems:
            raise AletheiaError(
                "invalid_input", "allocation exceeds what is held. " + "; ".join(problems)
            )
        return budgets

    @staticmethod
    def _check_limit_classes(state: RegisterState, budgets: list[Budget]) -> None:
        """A limit is held only for a harm class the risk function has
        defined. One already held for a class since retired may stay as it is."""
        for b in budgets:
            current = state.budgets.get(b.scope_id)
            for name in ("limits", "reserve"):
                held, was = getattr(b, name), getattr(current, name) if current else None
                for kind in ("intangible", "irreversible"):
                    for c, value in getattr(held, kind).items():
                        defined = state.harm_classes.get(c)
                        if defined is not None and defined.status == "active":
                            continue
                        if was is not None and getattr(was, kind).get(c) == value:
                            continue
                        raise AletheiaError(
                            "invalid_input",
                            f"{kind} limits are by harm class, and {c!r} is not one",
                        )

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
                    "new_id": svcbase._new("scope"),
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
            id=svcbase._new("draft"),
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
        "harm_class": ("harm_class_set", "_harm_class_change"),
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
        a condition, an indicator that measures one, or a harm class, in the
        same shape as `set-driver`, `set-condition`, `set-indicator` and
        `set-harm-class` take. A member of
        the risk function commits it in person; it is checked now and again
        then. `approver` names which member; it defaults to the caller when
        they are one, or to the only one there is."""
        if what not in self._CATALOGUE:
            raise AletheiaError(
                "invalid_input", "what is driver, condition, indicator or harm_class"
            )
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
