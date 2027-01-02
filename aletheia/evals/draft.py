"""Drafting a case from a proposal a person rejected (the family's
AGENTS-CONVENTION 8, rule 5). The drafting itself is the family's kit,
`casedraft.py`, copied whole from Pallas; this is what Aletheia knows that
the kit does not: where its decisions are, what a job looked like, and where
cases are kept.

A draft is a file under `ALETHEIA_EVAL_DRAFTS`. A confirmed one is a file
under `ALETHEIA_EVAL_CASES`, which `load_scenarios` reads beside the cases
that come with Aletheia. Both are a deployment's own: a case drawn from a
real decision is about that company's risks, and is not sent anywhere.

A person starts each draft. Nothing in Aletheia queues or schedules one.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import fields
from importlib import resources
from pathlib import Path
from typing import Any

from .. import agentwork
from ..service import Service
from . import casedraft

DRAFTS = "ALETHEIA_EVAL_DRAFTS"
CASES = "ALETHEIA_EVAL_CASES"


def folder(variable: str) -> Path | None:
    value = os.environ.get(variable)
    return Path(value) if value else None


def kept(variable: str, role: str | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """The cases or drafts a deployment keeps, as files that parse."""
    root = folder(variable)
    if root is None or not root.is_dir():
        return []
    out = []
    for f in sorted(root.glob(f"{role or '*'}/*.toml")):
        try:
            out.append((f, tomllib.loads(f.read_text())))
        except tomllib.TOMLDecodeError:
            continue
    return out


def decisions(service: Service) -> list[dict[str, Any]]:
    """Every proposal of a job that a person rejected. Aletheia has no
    amending: a person accepts a proposal or rejects it."""
    state = service.store.read()
    out = []
    for p in sorted(state.proposals.values(), key=lambda p: p.id):
        by = agentwork.made_by(p, state.jobs)
        if by is not None and p.status == "rejected":
            out.append({"id": p.id, "role": by.role, "change": p.kind, "state": "rejected"})
    return out


def waiting(service: Service) -> list[dict[str, Any]]:
    """Rejected proposals with no case or draft drawn from them yet."""
    have = [c for _, c in kept(CASES) + kept(DRAFTS)]
    return casedraft.undrawn(decisions(service), have)


def bundle(service: Service, proposal_id: str) -> tuple[str, dict[str, Any], Any]:
    """The role, the decision and the job the role was given."""
    state = service.store.read()
    p = state.proposals.get(proposal_id)
    by = agentwork.made_by(p, state.jobs) if p is not None else None
    if p is None or by is None:
        raise casedraft.DraftFailed(f"no proposal of a job called {proposal_id}")
    if p.status != "rejected":
        raise casedraft.DraftFailed(f"{proposal_id} is {p.status}, not rejected")
    decision = {
        "id": p.id,
        "state": "rejected",
        "what": p.model_dump(
            mode="json",
            exclude_none=True,
            exclude={"id", "status", "decided_by", "decided_at", "decision_rationale"},
        ),
        "untrusted_reason": p.decision_rationale,
    }
    # The job's view as the register stands now; a finished job's view is
    # not kept, so it may have moved on since.
    view = service.get_job(service.job_principal(by))
    view.pop("earlier_decisions", None)
    return by.role, decision, view


def examples(role: str) -> list[str]:
    found = resources.files(__package__).joinpath("scenarios", role)
    return [
        f.read_text()
        for f in sorted(found.iterdir(), key=lambda f: f.name)
        if f.name.endswith(".toml")
    ]


def fits(text: str) -> list[str]:
    """Aletheia's own reading of a draft: it is a scenario, and says what
    it expects."""
    from . import Scenario

    case = tomllib.loads(text)
    known = {f.name for f in fields(Scenario)}
    problems = [f"{key} is not part of a scenario" for key in sorted(set(case) - known)]
    if not case.get("expect"):
        problems.append("the case does not say what it expects")
    if not case.get("about"):
        problems.append("the case does not say what it is about")
    if problems:
        return problems
    # It has to set up a company and leave the role a job, like any case.
    from ..store import MemoryStore
    from . import build

    data = {k: v for k, v in case.items() if k != "role"}
    try:
        build(Scenario(name="draft", role=case["role"], **data), Service(MemoryStore()))
    except Exception as e:  # noqa: BLE001 - whatever stops it building is the answer
        problems.append(f"the case does not build: {e}")
    return problems


def draft(service: Service, proposal_id: str, ask) -> Path:
    """Draft one case and keep it as a file for a person to read."""
    root = folder(DRAFTS)
    if root is None:
        raise casedraft.DraftFailed(f"set {DRAFTS} to the folder drafts are kept in")
    role, decision, job = bundle(service, proposal_id)
    text = casedraft.draft(ask, role, decision, job, examples(role), fits)
    out = root / role / f"{proposal_id}.toml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    return out


def confirm(path: Path, held_out: bool = False) -> Path:
    """A person has read a draft: it becomes one of the deployment's cases."""
    root = folder(CASES)
    if root is None:
        raise casedraft.DraftFailed(f"set {CASES} to the folder confirmed cases are kept in")
    text = casedraft.confirm(path.read_text(), held_out)
    out = root / tomllib.loads(text)["role"] / path.name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    path.unlink()
    return out
