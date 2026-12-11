"""Re-organising scopes: adding, re-owning, moving and merging them, and
moving a risk from one scope to another (DESIGN 6.4).

Budget follows the risks. Whatever moves takes its budget with it, and every
scope between the old place and the new one is adjusted by the same amount,
so the rule that children plus reserve never exceed the parent holds
throughout. Open breaches go with the scope they concern, and a new owner
must confirm the response.

`effects` is a pure function of the register: what a change would do."""

from __future__ import annotations

from datetime import datetime

from . import escalation
from . import exposure as exp
from .model import AletheiaError, Budget, Limits, Scope
from .state import RegisterState

ACTIONS = ("add", "change_owner", "move", "merge", "move_risk")


def _bad(message: str) -> AletheiaError:
    return AletheiaError("invalid_input", message)


def _amounts(limits: Limits) -> dict[str, float]:
    out = {"eal": limits.eal, "tail": limits.tail}
    for c in limits.intangible:
        out[c] = limits.intangible_limit(c)
    for c, held in limits.irreversible.items():
        out[f"irreversible:{c}"] = held
    return out


def _shifted(limits: Limits, amount: dict[str, float], sign: int) -> Limits:
    classes = set(limits.intangible) | {
        c for c in amount if c not in ("eal", "tail") and not c.startswith("irreversible:")
    }
    intangible = {
        c: max(0.0, limits.intangible_limit(c) + sign * amount.get(c, 0.0)) for c in classes
    }
    return Limits(
        eal=max(0.0, limits.eal + sign * amount["eal"]),
        tail=max(0.0, limits.tail + sign * amount["tail"]),
        intangible={c: v for c, v in intangible.items() if v > 0},
        # A ten-year limit moves only between scopes that hold one for that
        # harm class; a scope with none is given none.
        irreversible={
            c: min(1.0, max(0.0, held + sign * amount.get(f"irreversible:{c}", 0.0)))
            for c, held in limits.irreversible.items()
        },
    )


def _path_to(state: RegisterState, scope_id: str) -> list[str]:
    """The scope, its parent, ... up to the company."""
    return [scope_id, *state.ancestors(scope_id)]


def common_ancestor(state: RegisterState, a: str, b: str) -> str:
    """The lowest scope that contains both (possibly one of them)."""
    above_b = set(_path_to(state, b))
    return next(s for s in _path_to(state, a) if s in above_b)


class _Budgets:
    """Budget changes being assembled."""

    def __init__(self, state: RegisterState):
        self.held = dict(state.budgets)
        self.changed: set[str] = set()

    def shift(self, scope_id: str, amount: dict, sign: int, reserve: bool = False, limits=True):
        b = self.held.get(scope_id)
        if b is None:
            return
        self.held[scope_id] = b.model_copy(
            update={
                "limits": _shifted(b.limits, amount, sign) if limits else b.limits,
                "reserve": _shifted(b.reserve, amount, sign) if reserve else b.reserve,
            }
        )
        self.changed.add(scope_id)

    def move(self, state: RegisterState, src: str, dst: str, amount: dict) -> None:
        """Take `amount` out of every scope from `src` up to where the two
        meet, and put it into every scope from there down to `dst`."""
        top = common_ancestor(state, src, dst)
        for scope_id in _path_to(state, src):
            if scope_id == top:
                break
            self.shift(scope_id, amount, -1)
        for scope_id in _path_to(state, dst):
            if scope_id == top:
                break
            self.shift(scope_id, amount, +1)

    def result(self) -> list[Budget]:
        return [self.held[s] for s in sorted(self.changed) if s in self.held]


def _reconfirm(state: RegisterState, breach, owner: str, now: datetime, event: str) -> dict:
    """A breach passing to a new owner, who must confirm the response."""
    patch: dict = {"holder": owner, "level": 0, "request": None}
    if breach.status != "accepted":
        patch |= {
            "status": "open",
            "deadline": escalation.response_deadline(state, breach.limit, now).isoformat(),
        }
    return {
        "breach_id": breach.id,
        "patch": patch,
        "events": [{"event": event, "to": owner, "must": "confirm the response"}],
    }


def effects(state: RegisterState, trials: exp.Trials, payload: dict, now: datetime) -> dict:
    action = payload.get("action")
    if action not in ACTIONS:
        raise _bad(f"action is one of {', '.join(ACTIONS)}")
    out = getattr(_Effects(state, trials, payload, now), action)()
    after = state.model_copy(deep=True)
    for b in out.get("budgets", []):
        after.budgets[b.scope_id] = b
    for removed in out.get("scopes_removed", []):
        after.budgets.pop(removed, None)
        after.scopes.pop(removed, None)
    for scope in out.get("scopes", []):
        after.scopes[scope.id] = scope
    problems = exp.check_allocations(after, set(after.budgets), trials._cache)
    if problems:
        raise _bad("this would leave budgets over-allocated: " + "; ".join(problems))
    return {
        key: [x.model_dump() if hasattr(x, "model_dump") else x for x in value]
        for key, value in out.items()
    }


class _Effects:
    def __init__(self, state: RegisterState, trials: exp.Trials, payload: dict, now: datetime):
        self.state, self.trials, self.p, self.now = state, trials, payload, now

    def _scope(self, key: str) -> Scope:
        scope = self.state.scopes.get(self.p.get(key))
        if scope is None:
            raise AletheiaError("stale_draft", f"the scope given as {key} does not exist")
        return scope

    def _check_name(self, parent_id: str, name: str, moving: str | None = None) -> None:
        for sibling in self.state.children(parent_id):
            if sibling.id != moving and sibling.name.lower() == name.lower():
                parent = self.state.scopes[parent_id].name
                raise AletheiaError("conflict", f"{parent} already has a scope named {name}")

    def add(self) -> dict:
        parent = self._scope("parent_id")
        name, owner = self.p.get("name"), self.p.get("owner")
        if not name or not owner:
            raise _bad("a new scope needs a name and an owner")
        self._check_name(parent.id, name)
        return {"scopes": [Scope(id=self.p["new_id"], name=name, parent_id=parent.id, owner=owner)]}

    def change_owner(self) -> dict:
        scope = self._scope("scope_id")
        owner = self.p.get("owner")
        if not owner:
            raise _bad("a new owner is required")
        changes = [
            _reconfirm(self.state, b, owner, self.now, "owner_changed")
            for b in self.state.active_breaches()
            if b.scope_id == scope.id and b.holder == scope.owner
        ]
        return {
            "scopes": [scope.model_copy(update={"owner": owner})],
            "breach_changes": changes,
        }

    def move(self) -> dict:
        scope, parent = self._scope("scope_id"), self._scope("parent_id")
        if scope.parent_id is None:
            raise _bad("the company scope cannot be moved")
        if parent.id in self.state.subtree(scope.id):
            raise _bad(f"{scope.name} cannot be moved beneath itself")
        if parent.id == scope.parent_id:
            raise _bad(f"{scope.name} is already under {parent.name}")
        self._check_name(parent.id, scope.name, moving=scope.id)
        budgets = _Budgets(self.state)
        held = self.state.budgets.get(scope.id)
        if held is not None:
            if parent.id not in self.state.budgets:
                raise _bad(
                    f"{parent.name} has no budget for {scope.name}'s to be added to; "
                    "give it one first"
                )
            budgets.move(self.state, scope.parent_id, parent.id, _amounts(held.limits))
        return {
            "scopes": [scope.model_copy(update={"parent_id": parent.id})],
            "budgets": budgets.result(),
        }

    def _risk_budget(self, risk, home: Budget) -> dict[str, float]:
        """The budget a risk takes with it: its share of the scope's measures,
        applied to the scope's limits, and no more than the scope holds in
        reserve for the risks it owns directly."""
        e = exp.scope_exposure(self.state, self.trials, risk.scope_id)
        amount = dict.fromkeys(("eal", "tail", *self.state.harm_class_ids()), 0.0)
        if risk.spec.harm_class is not None:
            c = risk.spec.harm_class
            total = sum(e.intangible_risks[c].values())
            if total > 0:
                amount[c] = (
                    e.intangible_risks[c].get(risk.id, 0.0)
                    / total
                    * home.limits.intangible_limit(c)
                )
        else:
            eal, tail = e.contributions.get(risk.id, (0.0, 0.0))
            if e.eal > 0:
                amount["eal"] = eal / e.eal * home.limits.eal
            if e.tail > 0:
                amount["tail"] = max(0.0, tail) / e.tail * home.limits.tail
        reserve = _amounts(home.reserve)
        amount = {k: min(v, reserve.get(k, 0.0)) for k, v in amount.items()}
        # The ten-year limit on what cannot be undone is held scope by scope,
        # with no reserve to draw on: the risk takes its share of it.
        c = risk.spec.harm_class
        if risk.spec.irreversible and c in home.limits.irreversible:
            h = exp.scope_horizon(
                self.state,
                risk.scope_id,
                (exp.IRREVERSIBLE_YEARS,),
                now=self.state.as_of,
                money=False,
            )
            chances = {
                rid: by[exp.IRREVERSIBLE_YEARS]
                for rid, by in h.risks.items()
                if self.state.risks[rid].spec.irreversible
                and self.state.risks[rid].spec.harm_class == c
            }
            total = sum(chances.values())
            if total > 0:
                amount[f"irreversible:{c}"] = (
                    chances.get(risk.id, 0.0) / total * home.limits.irreversible[c]
                )
        return amount

    def move_risk(self) -> dict:
        risk = self.state.risks.get(self.p.get("risk_id"))
        if risk is None or risk.status != "active":
            raise AletheiaError("stale_draft", "the risk no longer exists")
        target = self._scope("target_id")
        if target.id == risk.scope_id:
            raise _bad(f"the risk already belongs to {target.name}")
        if risk.spec.harm_class is None and risk.spec.apportionment is not None:
            raise _bad("change the risk's apportionment instead; its loss is already shared out")
        budgets = _Budgets(self.state)
        home = self.state.budgets.get(risk.scope_id)
        if home is not None and target.id in self.state.budgets:
            amount = self._risk_budget(risk, home)
            # It leaves the old owner's reserve and joins the new owner's.
            budgets.shift(risk.scope_id, amount, -1, reserve=True, limits=False)
            budgets.shift(target.id, amount, +1, reserve=True, limits=False)
            budgets.move(self.state, risk.scope_id, target.id, amount)
        return {
            "risk_moves": [{"risk_id": risk.id, "to": target.id}],
            "budgets": budgets.result(),
        }

    def merge(self) -> dict:
        scope, target = self._scope("scope_id"), self._scope("target_id")
        if scope.parent_id is None:
            raise _bad("the company scope cannot be merged into another")
        if scope.id == target.id or target.id in self.state.subtree(scope.id):
            raise _bad(f"{scope.name} cannot be merged into itself or a scope beneath it")
        children = self.state.children(scope.id)
        for child in children:
            self._check_name(target.id, child.name)
        budgets = _Budgets(self.state)
        held = self.state.budgets.get(scope.id)
        if held is not None:
            if target.id not in self.state.budgets:
                raise _bad(
                    f"{target.name} has no budget for {scope.name}'s to be added to; "
                    "give it one first"
                )
            # Its budget travels to the target; its reserve becomes the target's.
            budgets.move(self.state, scope.id, target.id, _amounts(held.limits))
            budgets.shift(target.id, _amounts(held.reserve), +1, reserve=True, limits=False)
            budgets.changed.discard(scope.id)
        taken = {b.limit for b in self.state.active_breaches() if b.scope_id == target.id}
        breach_changes = []
        for b in self.state.active_breaches():
            if b.scope_id != scope.id:
                continue
            if b.limit in taken:
                breach_changes.append(
                    {
                        "breach_id": b.id,
                        "patch": {
                            "status": "closed",
                            "closed_at": self.now.isoformat(),
                            "deadline": None,
                        },
                        "events": [
                            {
                                "event": "closed",
                                "reason": f"merged into {target.name}, "
                                "which has its own breach of this limit",
                            }
                        ],
                    }
                )
            else:
                change = _reconfirm(self.state, b, target.owner, self.now, "transferred")
                change["patch"]["scope_id"] = target.id
                breach_changes.append(change)
        return {
            "scopes": [c.model_copy(update={"parent_id": target.id}) for c in children],
            "scopes_removed": [scope.id],
            "merged_into": [{"from": scope.id, "to": target.id}],
            "risk_moves": [
                {"risk_id": r.id, "to": target.id}
                for r in self.state.risks.values()
                if r.scope_id == scope.id
            ],
            "budgets": budgets.result(),
            "breach_changes": breach_changes,
        }
