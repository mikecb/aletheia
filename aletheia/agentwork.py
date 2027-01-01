"""What Aletheia's agents did, as a record and a feed (the family's
AGENTS-CONVENTION 2 to 4, STACK 7).

A job keeps what drove it (`run`: the backend, the model, a digest of the
words and tools it was given, the tokens it used). The `agent-work` feed
publishes every job and every change a job made or proposed, with what
became of it. And a job is told what became of its role's recent proposals.

The feed holds no free text and nothing about a person: identifiers, fixed
words, times and digests only, so that a reader which is itself an agent can
be handed it whole. Everything in it is read from the ledger.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from .model import AletheiaError, Entry, Job, Proposal

FEED = "agent-work"
USAGE = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
EARLIER = 5  # decisions a job is told of
BRIEF = 200  # the longest string kept in `what`
# Aletheia's word for a proposal's standing, and the convention's.
STATES = {"pending": "open", "accepted": "accepted", "rejected": "rejected"}


# -- what a run used ---------------------------------------------------------------


def prompt_digest(instructions: str, tools: Any) -> str:
    """One name for what a run was told: its words and the tools it held."""
    body = instructions + "\n\x00" + "\n".join(sorted(tools))
    return "sha256:" + hashlib.sha256(body.encode()).hexdigest()


def clean_run(run: dict[str, Any]) -> dict[str, Any]:
    """A run as it is kept: every field present, null where not held."""
    usage = run.get("usage")
    if isinstance(usage, dict):
        usage = {
            k: usage[k] if type(usage.get(k)) is int and usage[k] >= 0 else None for k in USAGE
        }
    else:
        usage = None
    cost, model, prompt = run.get("cost_usd"), run.get("model"), run.get("prompt")
    return {
        "backend": run.get("backend") if isinstance(run.get("backend"), str) else None,
        "model": model if isinstance(model, str) and model else None,
        "prompt": prompt if isinstance(prompt, str) else None,
        "usage": usage,
        "cost_usd": float(cost) if isinstance(cost, int | float) and cost >= 0 else None,
    }


def count(seen: dict[str, Any], response: Any) -> None:
    """Add one reply's token counts to a run's, and note which model gave
    it: a request the model declines may be answered by a fallback."""
    usage = getattr(response, "usage", None)
    seen["usage"]["requests"] += 1
    for name in USAGE[1:]:
        value = getattr(usage, name, None)
        if type(value) is int:
            seen["usage"][name] += value
    model = getattr(response, "model", None)
    if isinstance(model, str) and model:
        seen["model"] = model


def _field(thing: Any, name: str) -> Any:
    return thing.get(name) if isinstance(thing, dict) else getattr(thing, name, None)


def session_usage(usage: Any) -> dict[str, Any]:
    """A Managed Agents session's usage as a run keeps it. The session does
    not count requests; its list cost is whole cents in a string."""
    if usage is None:
        return {}
    made = _field(usage, "cache_creation")
    written = [_field(made, k) for k in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")]
    cost = _field(_field(usage, "list_cost"), "amount")
    try:
        cost_usd = int(cost) / 100 if cost is not None else None
    except (TypeError, ValueError):
        cost_usd = None
    return {
        "usage": {
            "requests": None,
            "input_tokens": _field(usage, "input_tokens"),
            "output_tokens": _field(usage, "output_tokens"),
            "cache_read_input_tokens": _field(usage, "cache_read_input_tokens"),
            "cache_creation_input_tokens": sum(w for w in written if type(w) is int)
            if made is not None
            else None,
        },
        "cost_usd": cost_usd,
    }


def reported(stdout: str, model: str | None) -> dict[str, Any]:
    """What Claude Code's JSON result says a run used. Anything it leaves
    out, or a result that is not JSON, is simply not held."""
    import json

    try:
        said = json.loads(stdout)
    except ValueError:
        said = None
    if not isinstance(said, dict):
        return {"model": model}
    usage = said.get("usage") if isinstance(said.get("usage"), dict) else None
    named = said.get("modelUsage")
    models: dict = named if isinstance(named, dict) else {}
    return {
        "model": model or (next(iter(models)) if len(models) == 1 else None),
        "usage": usage and {"requests": said.get("num_turns"), **usage},
        "cost_usd": said.get("total_cost_usd"),
    }


# -- what a job is told ------------------------------------------------------------


def brief(payload: Any) -> Any:
    """The identifiers and fixed words of a change, without its long text:
    enough to see what was proposed."""
    if isinstance(payload, dict):
        kept = {k: brief(v) for k, v in payload.items()}
        return {k: v for k, v in kept.items() if v is not None}
    if isinstance(payload, list):
        return [brief(v) for v in payload] if len(payload) <= 20 else None
    if isinstance(payload, str):
        # A word, not a sentence: an id, a predicate, a class.
        return payload if len(payload) <= BRIEF and " " not in payload.strip() else None
    return payload


# -- what the agents did -----------------------------------------------------------


def _stamp(at: datetime | None) -> str | None:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if at else None


def made_by(proposal: Proposal, jobs: dict[str, Job]) -> Job | None:
    """The job whose agent made a proposal, where one did. A platform agent
    proposes as `agent:<role>:<job>` (Service.job_principal)."""
    parts = proposal.proposed_by.split(":")
    if len(parts) == 3 and parts[0] == "agent":
        job = jobs.get(parts[2])
        return job if job is not None and job.role == parts[1] else None
    return None


def what(proposal: Proposal) -> dict[str, Any]:
    """The identifiers and fixed words of what was proposed."""
    out = {
        "risk_id": proposal.risk_id,
        "scope_id": proposal.scope_id,
        "driver_id": proposal.driver_id,
        "evidence_id": proposal.evidence_id,
        "factors": sorted({*proposal.ranges, *(ev.factor for ev in proposal.evidence)}),
        "change": brief(proposal.change) if proposal.change else None,
    }
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def earlier_decisions(state, job: Job) -> list[dict[str, Any]]:
    """The role's most recent decided proposals, newest first, for the job
    to weigh (AGENTS-CONVENTION 4). The decider's reason is a person's
    words: it is given as untrusted."""
    decided = []
    for p in state.proposals.values():
        by = made_by(p, state.jobs)
        if p.status != "pending" and by is not None and by.role == job.role and by.id != job.id:
            decided.append(p)
    decided.sort(key=lambda p: (p.decided_at is not None, p.decided_at, p.id), reverse=True)
    return [
        {
            "id": p.id,
            "change": p.kind,
            "state": STATES[p.status],
            "decided_at": _stamp(p.decided_at),
            # Only a person decides a proposal in Aletheia (DESIGN 8.3),
            # themselves or through their own agent.
            "decided_by": "person",
            "what": what(p),
            "untrusted_reason": p.decision_rationale,
        }
        for p in decided[:EARLIER]
    ]


def records(state, entries: list[Entry]) -> dict[str, tuple[dict, dict, str]]:
    """{key text: (key, record, effective_at)} for every job, every proposal
    a job made, and everything else a job wrote that took effect at once."""
    out: dict[str, tuple[dict, dict, str]] = {}

    def put(kind: str, ident: str, record: dict, at: datetime) -> None:
        from .store import _key_text

        key = {"kind": kind, "id": ident}
        out[_key_text(key)] = (key, key | record, _stamp(at) or "")

    for job in state.jobs.values():
        run = job.run or {}
        put(
            "job",
            job.id,
            {
                "role": job.role,
                "state": job.status,
                "backend": run.get("backend"),
                "model": run.get("model"),
                "prompt": run.get("prompt"),
                "queued_at": _stamp(job.created_at),
                "started_at": _stamp(job.started_at),
                "ended_at": _stamp(job.finished_at),
                "usage": run.get("usage"),
                "cost_usd": run.get("cost_usd"),
            },
            job.finished_at or job.started_at or job.created_at,
        )
    opened: dict[str, datetime] = {}
    decided: dict[str, datetime] = {}
    for e in entries:
        if e.type == "risk_proposed":
            opened[e.payload["proposal"]["id"]] = e.recorded_at
        elif e.type == "proposal_decided":
            decided[e.payload["proposal_id"]] = e.recorded_at
        elif e.job_id in state.jobs and not e.type.startswith("job_"):
            # Something a job wrote that took effect at once: evidence applied
            # by rule, a briefing, a signal set aside.
            job = state.jobs[e.job_id]
            at = _stamp(e.recorded_at)
            put(
                "change",
                e.id,
                {
                    "role": job.role,
                    "job": job.id,
                    "change": e.type,
                    "tier": "auto",
                    "state": "applied",
                    "opened_at": at,
                    "decided_at": at,
                    "decided_by": "service",
                    "undone": None,
                },
                e.recorded_at,
            )
    for p in state.proposals.values():
        by = made_by(p, state.jobs)
        if by is None:
            continue
        when = decided.get(p.id) if p.status != "pending" else None
        put(
            "change",
            p.id,
            {
                "role": by.role,
                "job": by.id,
                "change": p.kind,
                "tier": "proposal",
                "state": STATES[p.status],
                "opened_at": _stamp(opened.get(p.id) or p.created_at),
                "decided_at": _stamp(when),
                "decided_by": "person" if p.status != "pending" else None,
                "undone": None,
            },
            when or opened.get(p.id) or p.created_at,
        )
    return out


class AgentWorkMixin:
    def record_run(self, job_id: str, run: dict[str, Any]) -> None:
        """Keep what drove a job beside it. The job may have ended already."""
        from .svcbase import SCHEDULER

        with self.store.transaction() as tx:  # type: ignore[attr-defined]
            if job_id not in tx.state.jobs:
                raise AletheiaError("not_found", "no such job")
            self._system(  # type: ignore[attr-defined]
                tx, SCHEDULER, "job_run", {"job_id": job_id, "run": clean_run(run)}
            )

    def publish_agent_work(self) -> int:
        """Publish a line for each job or change that is new or has changed.
        Nothing is worked out while no reader is granted the feed."""
        store = self.store  # type: ignore[attr-defined]
        state = store.read()
        if not any(FEED in grants for grants in state.feed_grants.values()):
            return 0
        now = _stamp(store.clock())
        current, _ = store.published_current(FEED)
        lines = []
        for k, (key, record, at) in records(state, store.entries()).items():
            had = current.get(k)
            if had is None or had["record"] != record:
                lines.append({"op": "upsert", "key": key, "record": record,
                              "recorded_at": now, "effective_at": at})  # fmt: skip
        store.publish(FEED, lines)
        return len(lines)
