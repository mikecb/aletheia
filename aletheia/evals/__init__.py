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
from importlib import resources
from typing import Any

from .. import inference
from ..agents import AgentDefinition, Outcome, Runner, run_job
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
    risks: list[dict] = field(default_factory=list)
    drivers: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    signals: list[dict] = field(default_factory=list)
    expect: list[dict] = field(default_factory=list)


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


def build(scenario: Scenario, service: Service) -> World:
    s = service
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
    by_scope: dict[str, list[dict]] = {}
    for sig in scenario.signals:
        by_scope.setdefault(sig.get("scope", "Acme"), []).append(
            {k: v for k, v in sig.items() if k != "scope"}
        )
    for scope, batch in by_scope.items():
        s.ingest("eval", scopes[scope], batch)
    s.plan_jobs()
    state = s.store.read()
    jobs = [j for j in state.jobs.values() if j.role == scenario.role and j.status == "queued"]
    if len(jobs) != 1:
        raise ValueError(
            f"{scenario.name}: expected one queued {scenario.role} job, found {len(jobs)}"
        )
    return World(s, scopes, risks, jobs[0].id, state)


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
        decider = RISK_FUNCTION if p.kind == "driver_evidence" else state.scopes[p.scope_id].owner
        s.decide_proposal(_agent(decider), p.id, "accept", "eval", f"settle:{p.id}")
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
        targets = [on_risk] if on_risk else list(world.risks.values())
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
    raise ValueError(f"unknown check {kind!r}")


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
        "kind": f"evidence on {about} is {check.get('is')}",
        "sourced": "every piece of evidence names its source",
        "writes": f"evidence written on {about}{span.replace(' by', ':')}",
        "not_counted_twice": f"{about}: a source already on file is not counted again",
    }[kind]


# --- running -----------------------------------------------------------------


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
        return self.runner.run(job_id, dataclasses.replace(definition, **changes))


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
    proposed = _settle(world)
    after = world.service.store.read()
    written = _written(after, world.job_id)
    job = after.jobs[world.job_id]
    checks = [{"check": "completed", "passed": job.status == "completed", "saw": job.status}]
    if job.status != "completed":
        checks[0]["saw"] = f"{job.status}: {outcome['failure']}"
    for check in scenario.expect:
        checks.append({"expected": describe(check)} | check | _score(check, world, after, written))
    return {
        "scenario": scenario.name,
        "about": scenario.about,
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
        "evidence": written,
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
        conn.execute("DROP TABLE IF EXISTS ledger, register, trial_vectors")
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
) -> list[dict]:
    """Each scenario `repeat` times, each time in a fresh register. An agent's
    answers vary from run to run, so one pass says little."""
    results = []
    for scenario in scenarios:
        for i in range(repeat):
            store = make_store()
            result = run_scenario(scenario, store, make_runner(store), instructions, web)
            results.append(result | {"run": i + 1})
            progress(f"{'pass' if result['passed'] else 'FAIL'}  {scenario.name}  run {i + 1}")
            for c in result["checks"]:
                if not c["passed"]:
                    progress(f"      expected: {c.get('expected', c['check'])}; saw: {c['saw']}")
    return results


def summarize(results: list[dict]) -> dict:
    by_name: dict[str, list[bool]] = {}
    for r in results:
        by_name.setdefault(r["scenario"], []).append(r["passed"])
    return {
        "scenarios": len(by_name),
        "runs": len(results),
        "passed": sum(r["passed"] for r in results),
        "by_scenario": {n: f"{sum(v)}/{len(v)}" for n, v in by_name.items()},
        "failed_checks": [
            {"scenario": r["scenario"], "expected": c.get("expected", c["check"]), "saw": c["saw"]}
            for r in results
            for c in r["checks"]
            if not c["passed"]
        ],
    }
