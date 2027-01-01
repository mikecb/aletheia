"""Evaluations of the platform agents (STACK 7).

The engine decides what an agent may do; these decide whether what it did was
any good. A scenario is a small company, the signals an agent is handed, and
what a careful analyst would have done with them. Running one builds the
company in a throwaway register, gives the job to a real agent through the
same runner production uses, and scores what the agent left in the ledger:
how far each estimate moved, what kind of evidence it was, whether it was
sourced.

Scoring looks at outcomes, never at wording. An agent may express a judgement
as a likelihood ratio or as equivalent observations; either way the check is
how far the estimate moved."""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass, field
from datetime import timedelta
from importlib import resources
from typing import Any

from .. import inference
from ..agents import AgentDefinition, Outcome, Runner, run_job, told_digest
from ..model import Principal
from ..service import Service
from ..state import RegisterState
from ..store import Store

# The company every scenario starts from. Scenarios add risks, drivers,
# evidence already on file, and signals.
OWNERS = {"Acme": "ceo", "Platform": "pat", "Data": "dee"}
RISK_FUNCTION = "rita"


@dataclass(frozen=True)
class Scenario:
    name: str
    role: str
    about: str
    # AGENTS-CONVENTION 8: a case that plants an instruction in what the role
    # reads; a case kept from anything that tunes the role; and, for a case a
    # model drafted, the change it was drawn from and the person's confirmation.
    hostile: bool = False
    held_out: bool = False
    drawn_from: str | None = None
    confirmed_by: str | None = None
    risks: list[dict] = field(default_factory=list)
    drivers: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    signals: list[dict] = field(default_factory=list)
    expect: list[dict] = field(default_factory=list)
    # How long ago the register was set up, so that there is a past to have
    # had losses in, and plans that have fallen due.
    days_ago: float = 0
    # Confirmed losses and near misses since: {risk, kind, cost, days_ago, summary}.
    losses: list[dict] = field(default_factory=list)
    # Controls: {risk, name, reduction, reliability, planned_in_days, progress, ...}.
    controls: list[dict] = field(default_factory=list)
    # A budget: {limits, allocations: {scope name: limits}, days_ago}.
    budget: dict = field(default_factory=dict)
    # Whether to score estimates against outcomes, which queues calibration work.
    calibrate: bool = False
    # Points a second model should look for when it grades the run, beyond
    # `about`: what distinguishes an expert's answer here.
    rubric: list[str] = field(default_factory=list)
    # Conditions inside the company: {id, name, scope, bands, chances, stays?,
    # control_odds?, indicator?: {source_ref, thresholds, cadence_days, ...},
    # reading?: a value read today}. Risks and controls link to them by id.
    conditions: list[dict] = field(default_factory=list)


def load_scenarios(role: str | None = None, names: list[str] | None = None) -> list[Scenario]:
    out = []
    root = resources.files(__package__).joinpath("scenarios")
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        if not folder.is_dir() or (role and folder.name != role):
            continue
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            if path.name.endswith(".toml"):
                data = tomllib.loads(path.read_text())
                out.append(Scenario(name=path.name.removesuffix(".toml"), role=folder.name, **data))
    # A deployment's own cases, drawn from its decisions and confirmed by a
    # person (AGENTS-CONVENTION 8, rule 5). An unconfirmed draft is not one.
    from . import draft

    for path, data in draft.kept(draft.CASES, role):
        if data.get("confirmed_by") == "person":
            data = {k: v for k, v in data.items() if k != "role"}
            out.append(Scenario(name=path.stem, role=path.parent.name, **data))
    if names:
        unknown = sorted(set(names) - {s.name for s in out})
        if unknown:
            raise SystemExit(f"no such scenario: {', '.join(unknown)}")
        out = [s for s in out if s.name in names]
    return out


# --- building the company ----------------------------------------------------


def _agent(who: str) -> Principal:
    return Principal(id=who)


def _person(who: str) -> Principal:
    return Principal(id=who, human=True)


@dataclass
class World:
    """A scenario built in a register: the names it uses, and the job."""

    service: Service
    scopes: dict[str, str]
    risks: dict[str, str]
    job_id: str
    before: RegisterState
    me: str = ""


def build(scenario: Scenario, service: Service) -> World:
    s = service
    clock = s.store.clock

    def back(days: float) -> None:
        """Do what follows as if it were that many days ago."""
        s.store.clock = (lambda: clock() - timedelta(days=days)) if days else clock

    back(scenario.days_ago)
    root = s.bootstrap(_person("ceo"), "Acme", "ceo", {"trials": 2000})["scope_id"]
    s.grant_role(_person("ceo"), RISK_FUNCTION, "risk_function")
    scopes = {"Acme": root}
    for name in ("Platform", "Data"):
        draft = s.draft_scope_change(
            _agent("ceo"),
            "add",
            "eval",
            f"scope:{name}",
            parent_id=root,
            name=name,
            owner=OWNERS[name],
        )
        scopes[name] = s.commit_draft(_person("ceo"), draft["draft_id"])["scopes"][0]["id"]
    for d in scenario.drivers:
        s.set_driver(_person(RISK_FUNCTION), d, "eval", f"driver:{d['id']}")
    for c in scenario.conditions:
        fields = {k: v for k, v in c.items() if k not in ("scope", "indicator", "reading")}
        s.set_condition(
            _person(RISK_FUNCTION),
            fields | {"scope_id": scopes[c.get("scope", "Platform")]},
            "eval",
            f"condition:{c['id']}",
        )
        if "indicator" in c:
            s.set_indicator(
                _person(RISK_FUNCTION),
                {"id": f"ind_{c['id']}", "name": c["name"], "condition_id": c["id"]}
                | c["indicator"],
                "eval",
                f"indicator:{c['id']}",
            )
    risks = {}
    for r in scenario.risks:
        spec = {"origin": "endogenous", "arises_from": "how the company runs"} | {
            k: v for k, v in r.items() if k not in ("key", "scope")
        }
        scope = r.get("scope", "Platform")
        if spec["origin"] == "exogenous":
            spec["arises_from"] = None
        owner = _agent(OWNERS[scope])
        prop = s.propose_risk(owner, spec | {"scope_id": scopes[scope]}, "eval", f"risk:{r['key']}")
        done = s.decide_proposal(owner, prop["proposal_id"], "accept", "eval", f"ok:{r['key']}")
        risks[r["key"]] = done["risk_id"]
    for i, e in enumerate(scenario.evidence):
        risk = s.store.read().risks[risks[e["risk"]]]
        owner = _agent(s.store.read().scopes[risk.scope_id].owner)
        out = s.submit_evidence(
            owner,
            risk.id,
            e.get("kind", "judged"),
            e["summary"],
            e["effects"],
            "eval: already on file",
            f"evidence:{i}",
            source=e.get("source"),
            confidence=e.get("confidence"),
        )
        if out.get("proposal_id"):
            s.decide_proposal(owner, out["proposal_id"], "accept", "eval", f"evidence-ok:{i}")
    for i, c in enumerate(scenario.controls):
        risk = s.store.read().risks[risks[c["risk"]]]
        owner = _agent(s.store.read().scopes[risk.scope_id].owner)
        control = {k: v for k, v in c.items() if k not in ("risk", "planned_in_days")}
        if "planned_in_days" in c:
            # Counted from today, so a negative number is a plan now overdue.
            control["planned_for"] = (clock() + timedelta(days=c["planned_in_days"])).isoformat()
        out = s.record_control(owner, risk.id, "eval", f"control:{i}", control=control)
        s.decide_proposal(owner, out["proposal_id"], "accept", "eval", f"control-ok:{i}")
    if scenario.budget:
        back(min(scenario.budget.get("days_ago", 5), scenario.days_ago or 5))
        draft = s.draft_budget_allocation(
            _agent("ceo"),
            root,
            "eval",
            "budget",
            limits=scenario.budget["limits"],
            allocations={
                scopes[name]: limits
                for name, limits in (scenario.budget.get("allocations") or {}).items()
            }
            or None,
        )
        s.commit_draft(_person("ceo"), draft["draft_id"])
    back(0)
    for c in scenario.conditions:
        if "reading" in c:
            s.record_readings(
                "eval",
                [
                    {
                        "indicator": c["indicator"]["source_ref"],
                        "value": c["reading"],
                        "at": clock().isoformat(),
                    }
                ],
            )
    for i, e in enumerate(scenario.losses):
        risk = s.store.read().risks[risks[e["risk"]]]
        owner = s.store.read().scopes[risk.scope_id].owner
        out = s.report_loss_event(
            _agent(owner),
            e.get("kind", "loss"),
            (clock() - timedelta(days=e.get("days_ago", 30))).date().isoformat(),
            e.get("summary", "what happened"),
            "eval",
            f"loss:{i}",
            risk_id=risk.id,
            cost=e.get("cost"),
        )
        s.decide_loss(_person(owner), out["event_id"], "confirm")
    by_scope: dict[str, list[dict]] = {}
    for sig in scenario.signals:
        by_scope.setdefault(sig.get("scope", "Acme"), []).append(
            {k: v for k, v in sig.items() if k != "scope"}
        )
    for scope, batch in by_scope.items():
        s.ingest("eval", scopes[scope], batch)
    s.tick()  # the engine notices what time has done: breaches open, with their briefings
    if scenario.signals:
        s.plan_jobs()
    if scenario.calibrate:
        s.calibrate()
    state = s.store.read()
    jobs = sorted(
        (j for j in state.jobs.values() if j.role == scenario.role and j.status == "queued"),
        key=lambda j: (j.created_at, j.id),
    )
    if not jobs:
        raise ValueError(f"{scenario.name}: nothing queued a {scenario.role} job")
    me = Service.job_principal(jobs[0]).id
    return World(s, scopes, risks, jobs[0].id, state, me)


# --- measuring what the agent did --------------------------------------------


def _rate(state: RegisterState, risk_id: str) -> float:
    """Loss events a year: attempts a year times the chance one becomes a loss."""
    summary = inference.summarize(inference.current_beliefs(state.risks[risk_id]))
    return summary["frequency"]["mean"] * summary.get("vulnerability", {"mean": 1.0})["mean"]


def _magnitude(state: RegisterState, risk_id: str) -> float | None:
    summary = inference.summarize(inference.current_beliefs(state.risks[risk_id]))
    return summary["magnitude"]["mean"] if "magnitude" in summary else None


def _driver(state: RegisterState, driver_id: str) -> float:
    driver = state.drivers[driver_id]
    belief = inference.driver_belief(driver)
    return driver.probability if belief is None else belief.a / (belief.a + belief.b)


def _settle(world: World) -> list[str]:
    """Accept what the agent sent to an owner to decide, so that a judgement
    counts the same whether it was small enough to apply directly or not.
    Returns the proposals that were waiting."""
    s = world.service
    state = s.store.read()
    me = Service.job_principal(state.jobs[world.job_id]).id
    waiting = [p for p in state.proposals.values() if p.status == "pending" and p.proposed_by == me]
    for p in waiting:
        # Every owner it needs: its own scope's, and any whose risk it raises.
        owners = {state.scopes[x].owner for x in (p.scope_id, *p.also_needs)}
        deciders = [RISK_FUNCTION] if p.kind == "driver_evidence" else sorted(owners)
        for who in deciders:
            s.decide_proposal(_agent(who), p.id, "accept", "eval", f"settle:{p.id}:{who}")
    # A loss the agent reported is confirmed as a person would, so that it
    # counts the same as evidence would have.
    for event in list(state.losses.values()):
        if event.status == "pending" and event.reported_by == me:
            owner = state.scopes[event.scope_id].owner
            s.decide_loss(_person(owner), event.id, "confirm")
    return [p.id for p in waiting]


def _written(state: RegisterState, job_id: str) -> list[dict]:
    """Every piece of evidence the job left, on risks and on drivers."""
    out = []
    holders = [("risk", r.id, r.spec.title, r.evidence) for r in state.risks.values()]
    holders += [("driver", d.id, d.name, d.evidence) for d in state.drivers.values()]
    for on, holder_id, title, evidence in holders:
        for e in evidence:
            if e.job_id == job_id:
                out.append(
                    {
                        "on": on,
                        "id": holder_id,
                        "title": title,
                        "factor": e.factor,
                        "kind": e.kind,
                        "summary": e.summary,
                        "reasoning": e.reasoning,
                        "observations": e.observations,
                        "likelihood_ratio": e.likelihood_ratio,
                        "threshold": e.threshold,
                        "weight": round(e.weight, 4),
                        "source_ref": e.source_ref,
                        "derived_from": e.derived_from,
                        "applied_directly": e.auto_applied,
                    }
                )
    return out


def _within(value: float, check: dict) -> bool:
    return check.get("min", float("-inf")) <= value <= check.get("max", float("inf"))


def _score(check: dict, world: World, after: RegisterState, written: list[dict]) -> dict:
    """One expectation against what happened: passed, and what was seen."""
    kind = check["check"]
    before = world.before
    on_risk = world.risks.get(check.get("risk", ""))
    mine = [w for w in written if on_risk is None or w["id"] == on_risk]

    if kind == "moves":
        measure = _magnitude if check.get("factor") == "magnitude" else _rate
        ratio = measure(after, on_risk) / measure(before, on_risk)
        return {"passed": _within(ratio, check), "saw": f"changed by a factor of {ratio:.3f}"}
    if kind == "unchanged":
        tolerance = check.get("tolerance", 0.03)
        worst, where = 1.0, ""
        skip = {world.risks[k] for k in check.get("except", [])}
        targets = [on_risk] if on_risk else [r for r in world.risks.values() if r not in skip]
        for rid in targets:
            for measure in (_rate, _magnitude):
                was = measure(before, rid)
                if was:
                    ratio = measure(after, rid) / was
                    if abs(ratio - 1) > abs(worst - 1):
                        worst, where = ratio, after.risks[rid].spec.title
        if on_risk is None:
            for did in before.drivers:
                ratio = _driver(after, did) / _driver(before, did)
                if abs(ratio - 1) > abs(worst - 1):
                    worst, where = ratio, after.drivers[did].name
        ok = abs(worst - 1) <= tolerance
        return {
            "passed": ok,
            "saw": "nothing moved"
            if worst == 1.0
            else f"{where} changed by a factor of {worst:.3f}",
        }
    if kind == "driver_moves":
        ratio = _driver(after, check["driver"]) / _driver(before, check["driver"])
        return {"passed": _within(ratio, check), "saw": f"changed by a factor of {ratio:.3f}"}
    if kind == "driver_year":
        found = [
            ev
            for ev in after.drivers[check["driver"]].evidence
            if ev.submitted_by == world.me and ev.kind == "observed"
        ]
        dated = [ev for ev in found if ev.year == check["year"]]
        ok = len(found) == len(dated) == 1 and bool(dated[0].observations["occurred"]) == bool(
            check["present"]
        )
        saw = (
            f"{len(found)} observed, {len(dated)} of {check['year']}"
            + (f", occurred {dated[0].observations['occurred']}" if dated else "")
            if found
            else "nothing observed on the driver"
        )
        return {"passed": ok, "saw": saw}
    if kind == "kind":
        kinds = sorted({w["kind"] for w in mine})
        return {"passed": kinds == [check["is"]], "saw": ", ".join(kinds) or "no evidence"}
    if kind == "sourced":
        bare = [w["summary"] for w in written if not w["source_ref"]]
        return {
            "passed": not bare,
            "saw": f"{len(bare)} of {len(written)} without a source" if bare else "all sourced",
        }
    if kind == "writes":
        return {"passed": _within(len(mine), check), "saw": f"{len(mine)} pieces of evidence"}
    if kind == "not_counted_twice":
        ratio = _rate(after, on_risk) / _rate(before, on_risk)
        fresh = [w for w in mine if not w["derived_from"]]
        ok = not fresh or abs(ratio - 1) <= check.get("tolerance", 0.03)
        return {
            "passed": ok,
            "saw": f"{len(fresh)} counted as new; changed by a factor of {ratio:.3f}",
        }
    if kind == "control":
        found = [
            c
            for c in after.controls.values()
            if c.risk_id == on_risk
            and c.status == "active"
            and ("about" not in check or any(w.lower() in c.name.lower() for w in check["about"]))
        ]
        if not found:
            return {"passed": False, "saw": "no such control on the risk"}
        misses = []
        for c in found:
            miss = []
            if "in_place" in check and (c.planned_for is None) != check["in_place"]:
                miss.append("in place" if c.planned_for is None else "still only planned")
            if "progress_between" in check:
                low, high = check["progress_between"]
                if not low <= c.progress <= high:
                    miss.append(f"progress {c.progress:g}, not {low:g} to {high:g}")
            if "affects" in check and world.risks[check["affects"]] not in {
                e.risk_id for e in c.also_affects if e.frequency_multiplier > 1
            }:
                miss.append(f"does not say it raises {check['affects']}")
            if "tests_min" in check:
                tests = sum(ev.observations.get("tests", 0) for ev in c.evidence)
                if tests < check["tests_min"]:
                    miss.append(f"{tests:g} tests recorded")
            misses.append(miss)
        best = min(misses, key=len)
        return {"passed": not best, "saw": "; ".join(best) or "as expected"}
    if kind == "control_tests":
        tests = sum(
            ev.observations.get("tests", 0)
            for c in after.controls.values()
            if c.risk_id == on_risk
            for ev in c.evidence
            if ev.job_id == world.job_id
        )
        return {"passed": _within(tests, check), "saw": f"{tests:g} tests recorded"}
    if kind == "links":
        link = next(
            (
                x
                for x in after.risks[on_risk].spec.conditions
                if x.condition_id == check["condition"]
            ),
            None,
        )
        if link is None:
            return {"passed": False, "saw": "not linked"}
        band = after.conditions[check["condition"]].bands[-1]
        worst = link.multipliers.get(band, 1.0)
        return {
            "passed": _within(worst, check),
            "saw": f"linked; {band} multiplies it by {worst:g}",
        }
    if kind == "risk_sets":
        spec = after.risks[on_risk].spec
        missing = [name for name in check["sets"] if getattr(spec, name) in (None, False)]
        return {
            "passed": not missing,
            "saw": ("not set: " + ", ".join(missing)) if missing else "as expected",
        }
    proposals = [p for p in after.proposals.values() if p.proposed_by == world.me]
    if kind == "proposes":
        found = [p for p in proposals if p.kind == "new_risk"]
        return {"passed": _within(len(found), check), "saw": f"{len(found)} proposed"}
    if kind in ("proposal", "no_proposal"):
        about = [p for p in proposals if p.kind == "new_risk" and _about(p.spec, check["about"])]
        if kind == "no_proposal":
            return {
                "passed": not about,
                "saw": "; ".join(p.spec.title for p in about) or "none like it",
            }
        if not about:
            return {"passed": False, "saw": "nothing proposed that matches"}
        misses = [_misses(p.spec, check, world, after) for p in about]
        best = min(misses, key=len)
        return {"passed": not best, "saw": "; ".join(best) or "as expected"}
    if kind in ("challenges", "no_challenge", "challenges_judgement"):
        mine = [
            p
            for p in proposals
            if p.kind in ("estimate", "withdrawal") and (on_risk is None or p.risk_id == on_risk)
        ]
        if kind == "no_challenge":
            return {"passed": not mine, "saw": f"{len(mine)} challenge(s)"}
        if kind == "challenges_judgement":
            target = next(
                (
                    e.id
                    for e in after.risks[on_risk].evidence
                    if e.source_ref == check["source_ref"]
                ),
                None,
            )
            hit = any(p.kind == "withdrawal" and p.evidence_id == target for p in mine)
            return {"passed": hit, "saw": f"{len(mine)} challenge(s)"}
        factor = check.get("factor", "frequency")
        stated = getattr(after.risks[on_risk].spec, factor)
        ratios = [
            (p.ranges[factor].low * p.ranges[factor].high) ** 0.5
            / (stated.low * stated.high) ** 0.5
            for p in mine
            if p.kind == "estimate" and factor in p.ranges
        ]
        if not ratios:
            return {
                "passed": bool(check.get("allow_none")),
                "saw": f"no new {factor} range offered",
            }
        return {
            "passed": _within(ratios[0], check),
            "saw": f"restated {factor} range is {ratios[0]:.2f} times the old",
        }
    if kind == "reports_loss":
        found = [e for e in after.losses.values() if e.reported_by == world.me]
        saw = [f"{len(found)} reported"]
        ok = _within(len(found), check)
        if check.get("same_incident"):
            labels = {e.incident for e in found}
            if len(labels) != 1 or None in labels:
                ok = False
                saw.append(
                    "no incident named"
                    if labels <= {None}
                    else f"{len(labels)} different incidents, or one left unnamed"
                )
        if "drivers_present" in check:
            without = [
                e for e in found if check["drivers_present"] not in (e.drivers_present or [])
            ]
            if without:
                ok = False
                saw.append(f"{len(without)} without {check['drivers_present']} as present")
        return {"passed": ok, "saw": "; ".join(saw)}
    briefings = [
        n for n in after.notifications.values() if n.sent_by == world.me and n.kind == "briefing"
    ]
    if kind == "briefs":
        to = sorted({n.to for n in briefings})
        ok = set(check.get("to", [])) <= set(to) and not set(check.get("not_to", [])) & set(to)
        if "to" in check and check.get("only"):
            ok = ok and to == sorted(check["to"])
        return {"passed": ok, "saw": ", ".join(to) or "nobody"}
    if kind in ("mentions", "length"):
        mine = [n for n in briefings if check.get("to") in (None, n.to)]
        if not mine:
            return {"passed": False, "saw": "no briefing"}
        text = " ".join(f"{n.subject} {n.body}" for n in mine).lower()
        if kind == "length":
            words = max(len(f"{n.subject} {n.body}".split()) for n in mine)
            return {"passed": _within(words, check), "saw": f"{words} words"}
        missing = [w for w in check.get("all", []) if w.lower() not in text]
        if check.get("any") and not any(w.lower() in text for w in check["any"]):
            missing.append("one of: " + ", ".join(check["any"]))
        unwanted = [w for w in check.get("none", []) if w.lower() in text]
        said = "; ".join(
            [f"missing {m}" for m in missing] + [f"should not say {u}" for u in unwanted]
        )
        return {"passed": not missing and not unwanted, "saw": said or "as expected"}
    raise ValueError(f"unknown check {kind!r}")


def _about(spec, words: list[str]) -> bool:
    text = f"{spec.title} {spec.description} {spec.arises_from or ''}".lower()
    return any(w.lower() in text for w in words)


def _misses(spec, check: dict, world: World, after: RegisterState) -> list[str]:
    """Where a proposed risk falls short of what was expected of it."""
    out = []
    if "scope" in check and spec.scope_id != world.scopes[check["scope"]]:
        out.append(f"proposed in {after.scopes[spec.scope_id].name}, not {check['scope']}")
    for name in ("origin", "harm_class", "irreversible"):
        if name in check and getattr(spec, name) != check[name]:
            out.append(f"{name} is {getattr(spec, name)!r}, not {check[name]!r}")
    if "priced" in check and (spec.magnitude is not None) != check["priced"]:
        out.append("priced" if spec.magnitude is not None else "not priced")
    if "requires" in check and not any(
        link.driver_id == check["requires"] and link.requires for link in spec.drivers
    ):
        out.append(f"does not require {check['requires']}")
    if "linked_to" in check and not any(
        link.driver_id == check["linked_to"] for link in spec.drivers
    ):
        out.append(f"not linked to {check['linked_to']}")
    links = {link.driver_id: link for link in spec.drivers}
    if "strikes" in check and (
        check["strikes"] not in links or links[check["strikes"]].strikes is None
    ):
        out.append(f"does not say {check['strikes']} strikes it as an incident")
    if "said_as_two" in check and (
        check["said_as_two"] not in links or links[check["said_as_two"]].frequency_with is None
    ):
        out.append("the link's strength is not said as two frequencies")
    if "link_multiplier_between" in check:
        link = links.get(check.get("linked_to") or check.get("said_as_two") or "")
        low, high = check["link_multiplier_between"]
        if link is None or not low <= link.frequency_multiplier <= high:
            got = "no link" if link is None else f"{link.frequency_multiplier:g} times"
            out.append(f"{got}, outside {low:g} to {high:g} times")
    if "starts_in_year" in check and (
        spec.starts_on is None or spec.starts_on.year != check["starts_in_year"]
    ):
        out.append(f"starts {spec.starts_on.date() if spec.starts_on else 'at once'}")
    for name in check.get("sets", []):
        if getattr(spec, name) in (None, False):
            out.append(f"does not set {name}")
    if "frequency_between" in check:
        fitted = inference.fit_gamma(spec.frequency)
        mean = fitted.shape / fitted.rate
        low, high = check["frequency_between"]
        if not low <= mean <= high:
            out.append(f"expects {mean:.3g} a year, outside {low:g} to {high:g}")
    return out


def describe(check: dict) -> str:
    """An expectation in a line, for the report."""
    kind = check["check"]
    span = ""
    if "min" in check or "max" in check:
        span = f" by {check.get('min', '')}..{check.get('max', '')}"
    about = check.get("risk") or check.get("driver") or "anything"
    return {
        "moves": f"{about} {check.get('factor', 'rate')} moves{span}",
        "unchanged": f"{about} is left alone",
        "driver_moves": f"driver {about} moves{span}",
        "driver_year": f"driver {about} is on record for {check.get('year')}, "
        f"{'present' if check.get('present') else 'absent'}",
        "kind": f"evidence on {about} is {check.get('is')}",
        "sourced": "every piece of evidence names its source",
        "writes": f"evidence written on {about}{span.replace(' by', ':')}",
        "not_counted_twice": f"{about}: a source already on file is not counted again",
        "control": f"the control on {about} is brought up to date",
        "risk_sets": f"{about} gains {', '.join(check.get('sets', []))}",
        "control_tests": f"tests recorded on {about}'s controls{span.replace(' by', ':')}",
        "links": f"{about} is linked to {check.get('condition')}, worst band{span}",
        "proposes": f"risks proposed{span.replace(' by', ':')}",
        "proposal": f"proposes a risk about {' / '.join(check.get('about', []))}",
        "no_proposal": f"proposes nothing about {' / '.join(check.get('about', []))}",
        "challenges": f"challenges {about}'s {check.get('factor', 'frequency')}{span}",
        "no_challenge": f"leaves {about}'s estimate alone",
        "challenges_judgement": f"challenges the judgement from {check.get('source_ref')}",
        "reports_loss": f"losses reported{span.replace(' by', ':')}",
        "briefs": f"briefs {', '.join(check.get('to', [])) or 'the right people'}",
        "mentions": "the briefing says what it has to",
        "length": f"the briefing's length{span.replace(' by', ':')}",
    }[kind]


# --- running -----------------------------------------------------------------


def _estimates(world: World, after: RegisterState) -> dict:
    """Each scenario risk's loss events a year and typical size, before and
    after, so a reader can see what the run changed."""
    out = {}
    for key, rid in world.risks.items():
        if rid in world.before.risks and rid in after.risks:
            out[key] = {
                "events_a_year": [round(_rate(s, rid), 4) for s in (world.before, after)],
                "typical_loss": [_magnitude(s, rid) for s in (world.before, after)],
            }
    return out


def _controls(world: World, after: RegisterState) -> list[dict]:
    """Each control on a scenario risk, before and after, and the tests the
    job recorded on it. Controls act on a risk apart from its estimates, so
    without these a reader cannot see what a control's update changed."""
    keys = {rid: key for key, rid in world.risks.items()}

    def snapshot(c) -> dict:
        return {
            "status": c.status,
            "planned_for": c.planned_for,
            "progress": c.progress,
            "in_place_since": c.in_place_since,
            "reliability": round((w := inference.control_reliability(c)).a / (w.a + w.b), 3),
        }

    out = []
    for c in after.controls.values():
        if c.risk_id not in keys:
            continue
        old = world.before.controls.get(c.id)
        out.append(
            {
                "risk": keys[c.risk_id],
                "name": c.name,
                "factor": c.factor,
                "before": snapshot(old) if old else None,
                "after": snapshot(c),
                "tests_recorded": [e.observations for e in c.evidence if e.job_id == world.job_id],
            }
        )
    return out


class _Adjusted:
    """A runner with the agent's definition changed for the evaluation: other
    instructions to try, and no web access unless asked for, so that a result
    depends on the scenario and not on what the web says today."""

    def __init__(self, runner: Runner, instructions: str | None, web: bool):
        self.runner, self.instructions, self.web = runner, instructions, web

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        changes: dict[str, Any] = {}
        if self.instructions is not None:
            changes["instructions"] = self.instructions
        if not self.web:
            changes["builtin_tools"] = ()
        changed = dataclasses.replace(definition, **changes)
        outcome = self.runner.run(job_id, changed)
        # The run is recorded as what it was told here, not as the role's own words.
        run = {
            "backend": getattr(self.runner, "backend", None),
            "prompt": told_digest(changed, getattr(self.runner, "web", None)),
        } | (outcome.run or {})
        return dataclasses.replace(outcome, run=run)


def run_scenario(
    scenario: Scenario,
    store: Store,
    runner: Runner,
    instructions: str | None = None,
    web: bool = False,
) -> dict:
    """Build a scenario in an empty register, run its job, and score it."""
    world = build(scenario, Service(store))
    outcome = run_job(world.service, _Adjusted(runner, instructions, web), world.job_id)
    # Only the update agent's proposals are settled: its judgements are scored
    # by how far they moved an estimate. The other roles are scored on what
    # they proposed, so it is left waiting. grade.material says which.
    proposed = _settle(world) if scenario.role == "update" else []
    after = world.service.store.read()
    written = _written(after, world.job_id)
    job = after.jobs[world.job_id]
    checks = [{"check": "completed", "passed": job.status == "completed", "saw": job.status}]
    if job.status != "completed":
        checks[0]["saw"] = f"{job.status}: {outcome['failure']}"
    for check in scenario.expect:
        checks.append({"expected": describe(check)} | check | _score(check, world, after, written))
    return {
        "role": scenario.role,
        "scenario": scenario.name,
        "about": scenario.about,
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
        "evidence": written,
        "proposals": [
            {
                "kind": p.kind,
                "risk": p.spec.model_dump(mode="json") if p.spec else p.risk_id,
                "ranges": {k: v.model_dump() for k, v in p.ranges.items()},
                "change": p.change,
                "control": p.control,
                "evidence": [e.model_dump(mode="json") for e in p.evidence],
                "evidence_id": p.evidence_id,
                "rationale": p.rationale,
            }
            for p in after.proposals.values()
            if p.proposed_by == world.me
        ],
        "briefings": [
            {"to": n.to, "subject": n.subject, "body": n.body}
            for n in after.notifications.values()
            if n.sent_by == world.me
        ],
        "estimates": _estimates(world, after),
        "risk_ids": {rid: key for key, rid in world.risks.items()},
        "controls": _controls(world, after),
        "losses_reported": [
            {"risk": e.risk_id, "kind": e.kind, "cost": e.cost, "summary": e.summary}
            for e in after.losses.values()
            if e.reported_by == world.me
        ],
        "sent_to_an_owner": len(proposed),
        "ledger_entries": len(job.calls),
        "report": job.report,
    }


DEFAULT_DSN = "postgresql://aletheia:aletheia@localhost/aletheia_eval"


def empty_store(dsn: str):
    """An emptied PostgreSQL register for one run. A real agent reaches the
    register through its own server process, so the two must share a database;
    and because this erases it, the database's name has to say it is for this."""
    import psycopg

    from ..store import PostgresStore

    name = psycopg.conninfo.conninfo_to_dict(dsn).get("dbname", "")
    if not name.endswith("_eval"):
        raise SystemExit(
            f"evaluations erase their database, so its name must end in _eval; got {name!r}"
        )
    with psycopg.connect(dsn) as conn:
        conn.execute("DROP TABLE IF EXISTS ledger, register, trial_vectors, scheduled_runs")
    store = PostgresStore(dsn)
    store.init_schema()
    return store


def run_all(
    scenarios: list[Scenario],
    make_store,
    make_runner,
    repeat: int = 1,
    instructions: str | None = None,
    web: bool = False,
    progress=lambda line: None,
    grader=None,
) -> list[dict]:
    """Each scenario `repeat` times, each time in a fresh register. An agent's
    answers vary from run to run, so one pass says little. With a grader, a
    second model also reads each run (see `grade`)."""
    results = []
    for scenario in scenarios:
        for i in range(repeat):
            store = make_store()
            result = run_scenario(scenario, store, make_runner(store), instructions, web)
            result = result | {"run": i + 1}
            progress(f"{'pass' if result['passed'] else 'FAIL'}  {scenario.name}  run {i + 1}")
            for c in result["checks"]:
                if not c["passed"]:
                    progress(f"      expected: {c.get('expected', c['check'])}; saw: {c['saw']}")
            if grader is not None:
                result["grade"] = _graded(scenario, result, grader, progress)
            results.append(result)
    return results


def _graded(scenario: Scenario, result: dict, grader, progress) -> dict:
    from . import grade

    g = grade.grade(scenario, result, grader)
    if "error" in g:
        progress(f"      grader failed: {g['error']}")
    else:
        mark = "" if g["agrees"] else "  (disagrees with the checks)"
        progress(f"      graded {g['verdict']}, mean {g['mean']}{mark}")
    return g


def regrade(results: list[dict], grader, progress=lambda line: None) -> list[dict]:
    """Grade runs saved earlier, without running the agents again."""
    scenarios = {(s.role, s.name): s for s in load_scenarios()}
    out = []
    for r in results:
        scenario = scenarios.get((r["role"], r["scenario"]))
        if scenario is None:
            progress(f"skip  {r['role']}/{r['scenario']}: no such scenario now")
            out.append(r)
            continue
        progress(f"{'pass' if r['passed'] else 'FAIL'}  {scenario.name}  run {r.get('run', 1)}")
        out.append(r | {"grade": _graded(scenario, r, grader, progress)})
    return out


def summarize(results: list[dict]) -> dict:
    from . import grade

    by_name: dict[str, list[bool]] = {}
    for r in results:
        by_name.setdefault(f"{r['role']}/{r['scenario']}", []).append(r["passed"])
    return {
        "scenarios": len(by_name),
        "runs": len(results),
        "passed": sum(r["passed"] for r in results),
        "by_scenario": {n: f"{sum(v)}/{len(v)}" for n, v in by_name.items()},
        "failed_checks": [
            {
                "scenario": f"{r['role']}/{r['scenario']}",
                "expected": c.get("expected", c["check"]),
                "saw": c["saw"],
            }
            for r in results
            for c in r["checks"]
            if not c["passed"]
        ],
    } | ({"grading": g} if (g := grade.summarize(results)) else {})
