"""People-only administration, and what agents earn by evaluation. Part of Service (service.py)."""

from __future__ import annotations

import re

from . import (
    evalbar,
    inference,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Driver,
    HarmClassDef,
    Principal,
    Range,
    Scope,
    Settings,
)
from .state import RegisterState
from .svcbase import (
    ROLES,
    _money,
    _not_found,
    _p,
    _parse,
)


class AdminMixin:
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
        if d.influenced_by:
            # Nor through the controls that move drivers and the conditions
            # that weaken them.
            found = exp.circle(state.model_copy(update={"drivers": state.drivers | {d.id: d}}))
            if found:
                raise AletheiaError("invalid_input", found)
        existing = state.drivers.get(d.id)
        if d.third_party is not None:
            if d.third_party not in state.third_parties:
                raise AletheiaError(
                    "invalid_input",
                    f"unknown third party {d.third_party!r}: see list_third_parties",
                )
            twin = next(
                (
                    o
                    for o in state.drivers.values()
                    if o.id != d.id and (o.third_party, o.event) == (d.third_party, d.event)
                ),
                None,
            )
            if twin is not None:
                raise AletheiaError(
                    "conflict",
                    f"{twin.name} ({twin.id}) is already this third party's {d.event}: revise it",
                )
        if d.persistent:
            struck = [
                r.spec.title
                for r in state.active_risks()
                if any(x.driver_id == d.id and x.strikes is not None for x in r.spec.drivers)
            ]
            if struck:
                raise AletheiaError(
                    "conflict",
                    f"{struck[0]} is linked to it as an incident (strikes), which a driver "
                    "that stays once present cannot be: change that link first",
                )
        if d.lasts_hours is None:
            hourly = [
                r.spec.title
                for r in state.active_risks()
                if any(x.driver_id == d.id and x.cost_per_hour for x in r.spec.drivers)
            ]
            if hourly:
                raise AletheiaError(
                    "conflict",
                    f"{hourly[0]} says what an hour of it costs, which needs its length "
                    "(lasts_hours): change that link first",
                )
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

    def set_harm_class(
        self, principal: Principal, harm_class: dict, rationale: str, key: str
    ) -> dict:
        """Define, revise or retire a harm class: a kind of harm an intangible
        risk does and a scope's intangible limits are held for. The list
        belongs to the risk function. `irreversible` says whether harm of the
        kind usually cannot be undone, the default for a new risk in it. A
        class in use is retired only once its risks and limits have moved."""
        self._require_human(principal, "change harm classes")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can change harm classes"
                )
            payload, result = self._harm_class_change(tx.state, principal.id, harm_class)
            record("harm_class_set", payload, result)
            return result

        return self._write(principal, key, rationale, run, "set_harm_class")

    def _harm_class_change(
        self, state: RegisterState, by: str, harm_class: dict
    ) -> tuple[dict, dict]:
        """What setting a harm class records, checked against the register:
        the ledger payload and the answer."""
        if isinstance(harm_class, dict) and isinstance(harm_class.get("id"), str):
            # A revision changes what it gives and keeps the rest.
            existing = state.harm_classes.get(harm_class["id"])
            if existing is not None:
                harm_class = existing.model_dump() | harm_class
        c = _parse(HarmClassDef, harm_class, "harm_class")
        existing = state.harm_classes.get(c.id)
        if c.status == "retired":
            if existing is None:
                raise AletheiaError("invalid_input", f"there is no harm class {c.id!r} to retire")
            using = sorted(r.id for r in state.active_risks() if r.spec.harm_class == c.id)
            if using:
                raise AletheiaError(
                    "conflict",
                    f"{len(using)} active risk{'s are' if len(using) > 1 else ' is'} in "
                    f"{existing.name} ({', '.join(using[:5])}); move "
                    f"{'them' if len(using) > 1 else 'it'} to another class first",
                )
            holding = sorted(
                b.scope_id
                for b in state.budgets.values()
                for held in (b.limits, b.reserve)
                if c.id in held.intangible or c.id in held.irreversible
            )
            if holding:
                names = ", ".join(sorted({state.scopes[s].name for s in holding}))
                raise AletheiaError(
                    "conflict",
                    f"limits are held for {existing.name} by {names}; set them to another "
                    "class first",
                )
        names = {x.name.lower() for x in state.harm_classes.values() if x.id != c.id}
        if c.name.strip().lower() in names:
            raise AletheiaError("invalid_input", f"another harm class is named {c.name!r}")
        return {"harm_class": c.model_dump(mode="json")}, {
            "harm_class": c.id,
            "outcome": "retired"
            if c.status == "retired"
            else ("revised" if existing is not None else "defined"),
        }

    @staticmethod
    def _require_human(principal: Principal, action: str) -> None:
        if not principal.human:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"only a signed-in person can {action}; an agent may prepare it",
            )
