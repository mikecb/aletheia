"""What every part of Service shares: its constants and helpers, how it is made, who may do what, and how a change is written."""

from __future__ import annotations

import math
import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from . import (
    calibration,
    escalation,
    inference,
    notify,
    reorg,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Entry,
    Evidence,
    Notification,
    Principal,
    Risk,
    Scope,
)
from .state import RegisterState
from .store import DRY_RUN, Store, Transaction

ROLES = ("risk_function", "audit")

# What a platform agent may write, by role. Everything else is refused, and
# everything it does write goes through the same rules as anyone's.
AGENT_WRITES = {
    "discovery": {"propose_risk"},
    "update": {
        "submit_evidence",
        "submit_driver_evidence",
        "record_control",
        "propose_risk_change",
        "propose_repool",
        # What it reads may show that something happened. A person confirms
        # it before it counts.
        "report_loss_event",
    },
    "calibration": {"challenge_estimate", "report_loss_event"},
    "briefing": {"post_briefing"},
}
# How alike a draft risk and a reference class must be for the class to be
# suggested to it (a cosine of their words, 0 to 1). Listing on request shows
# classes half as alike.
SIMILAR_ENOUGH = 0.3
# How alike two risks' titles and descriptions must be for them to be offered
# as possibly the same risk, counted twice.
DUPLICATE_LIKELY = 0.45

CONNECTOR = "aletheia:connector"
SCHEDULER = "aletheia:scheduler"


def _cursor_key(source: str, feed: str | None) -> str:
    return source if feed is None else f"{source}/{feed}"


def _new(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _estimate_moves(before, after, factors) -> dict:
    """How far a risk's own estimate of each factor moves: its middle and 90%
    range before and after, and how many times its mean is multiplied."""
    b, a = inference.summarize(before), inference.summarize(after)
    out = {}
    for f in sorted(set(factors)):
        if f not in b or f not in a:
            continue

        def view(x):
            return {k: round(x[k], 4) for k in ("mean", "p5", "p50", "p95")}

        out[f] = {
            "unit": a[f]["unit"],
            "from": view(b[f]),
            "to": view(a[f]),
            "mean_times": round(a[f]["mean"] / b[f]["mean"], 2) if b[f]["mean"] else None,
        }
    return out


def _positive_amount(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _money(x: float) -> str:
    return str(int(round(x)))


def _p(x: float) -> float:
    return round(float(x), 6)


def _parse_date(value) -> datetime:
    """A date or a moment, as a moment in UTC."""
    if isinstance(value, datetime):
        when = value
    else:
        when = datetime.fromisoformat(str(value))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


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


def _public_url() -> str:
    return os.environ.get("ALETHEIA_PUBLIC_URL", "http://localhost:8080").rstrip("/")


class _ReadThrough:
    """Reads cached trial vectors but never stores hypothetical ones."""

    def __init__(self, store: Store):
        self._store = store

    def get_trials(self, key):
        return self._store.get_trials(key)

    def put_trials(self, key, trials):
        return None


def _class_data(factor: str, data: dict) -> dict:
    """Outside data for a factor, checked: an industry count of events over
    firm-years, of losses among attempts, or the median and 90th percentile
    of many losses."""
    if not isinstance(data, dict):
        raise AletheiaError("invalid_input", "data is an object")

    def number(name: str, low: float, integer: bool = False) -> float:
        v = data.get(name)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise AletheiaError("invalid_input", f"data.{name} is a number")
        if v < low or (integer and v != int(v)):
            raise AletheiaError(
                "invalid_input",
                f"data.{name} is {'a whole number ' if integer else ''}at least {low:g}",
            )
        return float(v)

    if factor == "frequency":
        if data.get("counts") not in ("losses", "attempts"):
            raise AletheiaError(
                "invalid_input",
                "data.counts says what the events are: losses, or attempts that may or may "
                "not become losses",
            )
        out = {"events": number("events", 0), "firm_years": number("firm_years", 1)}
        return out | {"counts": data["counts"]}
    if factor == "vulnerability":
        out = {"attempts": number("attempts", 1), "losses": number("losses", 0)}
        if out["losses"] > out["attempts"]:
            raise AletheiaError("invalid_input", "data.losses is at most data.attempts")
        return out
    out = {"median": number("median", 1), "p90": number("p90", 1), "losses": number("losses", 2)}
    if out["p90"] <= out["median"]:
        raise AletheiaError("invalid_input", "data.p90 is above data.median")
    return out


def _class_data_view(rec: dict) -> dict:
    """Outside data for a class, for reading."""
    d = rec["data"]
    view: dict = {"factor": rec["factor"], "relevance": rec["relevance"]}
    if rec["factor"] == "frequency":
        view |= {
            "counts": d["counts"],
            "events": d["events"],
            "firm_years": d["firm_years"],
            "events_a_firm_year": _p(d["events"] / d["firm_years"]),
        }
    elif rec["factor"] == "vulnerability":
        view |= {
            "attempts": d["attempts"],
            "losses": d["losses"],
            "chance_an_attempt_succeeds": _p(d["losses"] / d["attempts"]),
        }
    else:
        view |= {
            "median_loss": _money(d["median"]),
            "p90_loss": _money(d["p90"]),
            "losses": d["losses"],
        }
    source = rec.get("source") or {}
    view["untrusted_source"] = {"ref": source.get("ref"), "description": source.get("description")}
    if rec.get("recorded_by"):
        view["recorded_by"] = rec["recorded_by"]
    return view


def _class_signature(record: dict | None) -> dict | None:
    """What a pooling record says about the class, without the beliefs
    derived from it: two records with the same signature pooled the same."""
    if not record:
        return None
    return {k: v for k, v in record.items() if k not in ("class_prior", "stated_prior")}


def _class_summary(record: dict | None) -> dict:
    if not record:
        return {"members": 0, "outside_data": False}
    return {"members": record["members"], "outside_data": bool(record.get("outside"))}


class ServiceBase:
    # A feed not read in full for longer than this is stale (issue 76). The
    # worker reads most every 15 minutes and some daily; ALETHEIA_FEED_STALE_HOURS
    # changes it.
    FEED_STALE_AFTER = timedelta(hours=26)

    def __init__(self, store: Store):
        self.store = store
        hours = os.environ.get("ALETHEIA_FEED_STALE_HOURS", "").strip()
        if hours:
            try:
                self.FEED_STALE_AFTER = timedelta(hours=float(hours))
            except ValueError:
                raise AletheiaError(
                    "invalid_input", "ALETHEIA_FEED_STALE_HOURS is a number of hours"
                ) from None

    def _mark_read(self, key: str) -> None:
        """Note that a feed was read in full just now. Kept beside the ledger:
        reading is not a fact about risk."""
        if not DRY_RUN.get():
            self.store.mark_feed_read(key, self.store.clock())

    @staticmethod
    def _check_systems(state, names, before, what: str) -> list[str]:
        """The Nomos systems a risk or control names (DESIGN 10.8): each one
        Nomos's catalog has, named once. A retired system may stay named
        where it already was, so that a change to anything else still goes
        through, but is never newly named."""
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise AletheiaError("invalid_input", f"{what}: systems is a list of Nomos system ids")
        names = [n.strip() for n in names]
        if len(set(names)) != len(names):
            raise AletheiaError("invalid_input", f"{what}: systems names a system twice")
        for name in names:
            system = state.systems.get(name)
            if system is None:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: {name!r} is not a system in Nomos's catalog"
                    + ("" if state.systems else "; no catalog has been read yet"),
                )
            if system.status == "retired" and name not in (before or []):
                raise AletheiaError(
                    "invalid_input", f"{what}: {name} ({system.name}) is retired in Nomos"
                )
        return names

    @staticmethod
    def _check_meets(state, raw, before, what: str) -> list[dict]:
        """The obligations a control says it meets (DESIGN 10.8): each one
        Pallas expects, as {system, sub_control}, named once. One Pallas no
        longer expects may stay where it already was, but is never newly
        named."""
        if not isinstance(raw, list) or not all(
            isinstance(m, dict)
            and set(m) == {"system", "sub_control"}
            and all(isinstance(v, str) and v.strip() for v in m.values())
            for m in raw
        ):
            raise AletheiaError(
                "invalid_input", f"{what}: meets is a list of {{system, sub_control}}"
            )
        out = [
            {"system": m["system"].strip(), "sub_control": m["sub_control"].strip()} for m in raw
        ]
        keys = [f"{m['system']}/{m['sub_control']}" for m in out]
        if len(set(keys)) != len(keys):
            raise AletheiaError("invalid_input", f"{what}: meets names an obligation twice")
        had = {f"{m.system}/{m.sub_control}" for m in before or []}
        for k in keys:
            ob = state.obligations.get(k)
            if ob is None:
                raise AletheiaError(
                    "invalid_input",
                    f"{what}: {k} is not an obligation Pallas expects"
                    + ("" if state.obligations else "; no expected controls have been read yet"),
                )
            if ob.status == "retired" and k not in had:
                raise AletheiaError("invalid_input", f"{what}: Pallas no longer expects {k}")
        return out

    def _meets_view(self, state, meets) -> list[dict]:
        """The obligations a control meets, as Pallas and its publishers say."""
        from . import obligations

        out = []
        for m in meets:
            ob = state.obligations.get(f"{m.system}/{m.sub_control}") if state else None
            result = obligations.current_result(state, m.system, m.sub_control) if state else None
            out.append(
                {
                    "system": m.system,
                    "sub_control": m.sub_control,
                    "untrusted_statement": ob.statement if ob else None,
                    "frameworks": ob.frameworks if ob else [],
                    "excepted": bool(ob and ob.exception),
                    "result": result[0] if result else None,
                    "retired": bool(ob and ob.status == "retired"),
                }
            )
        return out

    @staticmethod
    def _check_third_parties(state, names, before) -> list[str]:
        """The third parties a risk names (DESIGN 10.11): each one in
        Pallas's register, named once. One whose relationship has ended may
        stay named where it already was, and is never newly named."""
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise AletheiaError(
                "invalid_input", "third_parties is a list of ids from Pallas's register"
            )
        names = [n.strip() for n in names]
        if len(set(names)) != len(names):
            raise AletheiaError("invalid_input", "third_parties names a third party twice")
        for name in names:
            party = state.third_parties.get(name)
            if party is None:
                raise AletheiaError(
                    "invalid_input",
                    f"third_parties: {name!r} is not in Pallas's register: see "
                    "list_third_parties"
                    + ("" if state.third_parties else "; no register has been read yet"),
                )
            if party.ended and name not in (before or []):
                raise AletheiaError(
                    "invalid_input",
                    f"third_parties: the relationship with {name} ({party.name}) has ended",
                )
        return names

    def _third_parties_view(self, state, names: list[str]) -> list[dict]:
        """The third parties a risk names, as Pallas's register last said."""
        out = []
        for name in names:
            party = state.third_parties.get(name) if state is not None else None
            out.append(
                {
                    "third_party": name,
                    "name": party.name if party else None,
                    "ended": bool(party and party.ended),
                }
            )
        return out

    def _systems_view(self, state, names: list[str]) -> list[dict]:
        """The systems a risk or control names, as Nomos's catalog last said."""
        out = []
        for name in names:
            system = state.systems.get(name) if state is not None else None
            out.append(
                {
                    "system_id": name,
                    "name": system.name if system else None,
                    "tier": system.tier if system else None,
                    "owner": (system.owner or {}).get("person") if system else None,
                    "retired": bool(system and system.status == "retired"),
                }
            )
        return out

    @staticmethod
    def _measured_until(indicator, state_at: datetime, reads: dict) -> datetime:
        """Until when a condition's reading is known to hold. Publishers write
        a reading's line only when its value changes, so a reading from a feed
        holds until that feed was last read in full (DESIGN 10.9); one from a
        file or an export holds from its own time."""
        read_at = reads.get(indicator.last_feed) if indicator.last_feed else None
        return max(state_at, read_at) if read_at else state_at

    def _feed_health(self, key: str | None, reads: dict | None = None) -> dict | None:
        if key is None:
            return None
        reads = self.store.feed_reads() if reads is None else reads
        at = reads.get(key)
        return {
            "feed": key,
            "read_at": at.isoformat() if at else None,
            "stale": at is None or self.store.clock() - at > self.FEED_STALE_AFTER,
        }

    def list_feeds(self, principal: Principal) -> dict:
        """Each publisher's feed this register reads, when it was last read in
        full, and whether that is so long ago that what came from it is stale:
        the publisher down, a grant removed, or the identity provider not
        reached. It names publishers and feeds only, so anyone may look."""
        state = self.store.read()
        reads = self.store.feed_reads()
        keys = sorted(set(reads) | set(state.feed_cursors))
        return {
            "stale_after_hours": self.FEED_STALE_AFTER.total_seconds() / 3600,
            "feeds": [self._feed_health(k, reads) for k in keys],
        }

    # --- authority -----------------------------------------------------------

    @staticmethod
    def _roles(state: RegisterState, principal: Principal) -> list[str]:
        return state.roles.get(principal.id, [])

    def _sees_all(self, state: RegisterState, principal: Principal) -> bool:
        return principal.job_id is None and bool(self._roles(state, principal))

    @staticmethod
    def _job_guard(state: RegisterState, principal: Principal, action: str) -> None:
        if principal.job_id is None:
            return
        job = state.jobs.get(principal.job_id)
        if job is None or job.status != "running":
            raise AletheiaError("not_permitted_for_tier", "this job is not running")
        if action not in AGENT_WRITES.get(job.role, set()) | {"complete_job"}:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"a {job.role} agent cannot do this; it is for the scope's owner or a person",
            )

    def _can_see(self, state: RegisterState, principal: Principal, scope_id: str) -> bool:
        if scope_id not in state.scopes:
            return False
        if principal.job_id is not None:
            # A platform agent sees its job's scope and what lies beneath it.
            job = state.jobs.get(principal.job_id)
            return job is not None and scope_id in state.subtree(job.scope_id)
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

    def _speaks_for(self, state: RegisterState, principal: Principal, proposal) -> set[str]:
        """The scopes a proposal needs an answer from that this person can
        answer for: those they own, or all of them if they own the lowest
        scope above them all, which is where a disagreement between owners
        is settled. Empty for a proposal that needs only its own scope."""
        if not proposal.also_needs:
            return set()
        needed = [proposal.scope_id, *proposal.also_needs]
        needed = [x for x in needed if x in state.scopes]
        above = needed[0]
        for scope_id in needed[1:]:
            above = reorg.common_ancestor(state, above, scope_id)
        if state.scopes[above].owner == principal.id:
            return set(needed)
        return {x for x in needed if state.scopes[x].owner == principal.id}

    @staticmethod
    def _needs_view(state: RegisterState, scope_ids) -> list[dict]:
        return [
            {"scope": state.scopes[x].name, "owner": state.scopes[x].owner}
            for x in sorted(scope_ids, key=lambda x: state.scopes[x].name)
        ]

    def _require_owner(self, scope: Scope, principal: Principal, action: str) -> None:
        if scope.owner != principal.id:
            raise AletheiaError(
                "not_permitted_for_tier",
                f"only the owner of {scope.name} ({scope.owner}) can {action}",
            )

    # --- writing -------------------------------------------------------------

    def _system(self, tx: Transaction, principal: str, type_: str, payload: dict) -> Entry:
        """Write an entry made by the system itself, not by a person or agent."""
        return tx.append(
            Entry(
                id=_new("led"),
                type=type_,  # type: ignore[arg-type]
                payload=payload,
                principal=principal,
                recorded_at=self.store.clock(),
            )
        )

    def _write(
        self,
        principal: Principal,
        key: str | None,
        rationale: str | None,
        fn: Callable[[Transaction, Callable[..., Entry]], dict],
        action: str = "other",
    ) -> dict:
        if not key or not isinstance(key, str):
            raise AletheiaError("invalid_input", "idempotency_key is required")
        if not rationale or not rationale.strip():
            raise AletheiaError("invalid_input", "rationale is required")
        with self.store.transaction() as tx:
            earlier = tx.state.results.get(f"{principal.id}\x1f{key}")
            if earlier is not None:
                return earlier
            self._job_guard(tx.state, principal, action)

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
                        job_id=principal.job_id,
                        agent=principal.agent,
                        recorded_at=self.store.clock(),
                    )
                )

            result = fn(tx, record)
            self._evaluate(tx)
            self._queue_notifications(tx)
            return result

    def _queue_notifications(self, tx: Transaction) -> None:
        """Record who should be told about what this transaction did."""
        for entry in list(tx.appended):
            if entry.type.startswith("notification_"):
                continue
            for note in notify.for_entry(tx.state, entry):
                self._queue(tx, escalation.ENGINE, **note)

    def _queue(self, tx: Transaction, sent_by: str, **fields) -> Notification:
        note = Notification(
            id=_new("note"), sent_by=sent_by, created_at=self.store.clock(), **fields
        )
        self._system(
            tx, sent_by, "notification_queued", {"notification": note.model_dump(mode="json")}
        )
        return note

    def _evaluate(self, tx: Transaction) -> int:
        """Bring breaches up to date with the register and the clock."""
        now = self.store.clock()
        for risk in tx.state.active_risks():
            if not risk.live and risk.spec.starts_on <= now:
                tx.append(
                    Entry(
                        id=_new("led"),
                        type="risk_started",
                        payload={"risk_id": risk.id, "scope_id": risk.scope_id},
                        principal=escalation.ENGINE,
                        recorded_at=now,
                    )
                )
        reads = self.store.feed_reads()
        for condition in sorted(tx.state.conditions.values(), key=lambda c: c.id):
            indicator = tx.state.indicators.get(condition.state_from or "")
            if condition.state is None or indicator is None or condition.state_at is None:
                continue
            held = self._measured_until(indicator, condition.state_at, reads)
            if now - held > timedelta(days=2 * indicator.cadence_days):
                # No reading for twice the indicator's cadence: no longer measured.
                tx.append(
                    Entry(
                        id=_new("led"),
                        type="condition_lapsed",
                        payload={
                            "condition_id": condition.id,
                            "indicator_id": indicator.id,
                            "measured_until": held.isoformat(),
                        },
                        principal=escalation.ENGINE,
                        recorded_at=now,
                    )
                )
        changes = escalation.evaluate(tx.state, exp.Trials(tx.state, self.store), now)
        for type_, payload in changes:
            tx.append(
                Entry(
                    id=_new("led"),
                    type=type_,  # type: ignore[arg-type]
                    payload=payload,
                    principal=escalation.ENGINE,
                    recorded_at=now,
                )
            )
        # A breach is also a prompt for a fuller explanation than a notification.
        for type_, payload in changes:
            if type_ == "breach_opened":
                breach = payload["breach"]
                self._create_job(
                    tx,
                    role="briefing",
                    scope_id=breach["scope_id"],
                    breach_ids=[breach["id"]],
                    reason="a breach opened",
                    question="Explain this breach to the scope's owner: what moved, why, "
                    "and what their options are.",
                )
        return len(changes)

    def tick(self) -> dict:
        """Apply the passage of time: confirm breaches, escalate missed
        deadlines, expire acceptances. Run on a timer."""
        with self.store.transaction() as tx:
            quiet = self._accrue(tx)
            changes = self._evaluate(tx)
            self._queue_notifications(tx)
            return {"changes": changes, "quiet_periods": quiet}

    def _accrue(self, tx: Transaction) -> int:
        """Count time without a recorded loss as evidence (DESIGN 5.2). Each
        risk's frequency is updated with zero events over the period since it
        was last counted. Losses are added separately when confirmed, so the
        two together are the full record."""
        now = self.store.clock()
        step = timedelta(days=tx.state.settings.quiet_period_days)
        count = 0
        for risk in tx.state.live_risks():
            # A risk that needs a driver is quiet whenever the driver is absent,
            # which says nothing about its rate when the driver is present.
            if any(link.requires for link in risk.spec.drivers):
                continue
            # That something irreversible has not happened yet is not evidence
            # about how likely it is: had it happened, nobody would be counting.
            if risk.spec.irreversible:
                continue
            since = risk.clock_at or risk.created_at
            if now - since < step:
                continue
            years = (now - since).total_seconds() / calibration.YEAR
            evidence = Evidence(
                id=_new("ev"),
                factor="frequency",
                observations={"events": 0, "years": years},
                summary="No loss recorded in this period.",
                source_ref=f"clock:{now.date().isoformat()}",
                submitted_by=escalation.ENGINE,
                recorded_at=now,
            )
            self._scale_evidence(tx.state, risk, [evidence])
            self._system(
                tx,
                escalation.ENGINE,
                "quiet_period_applied",
                {
                    "risk_id": risk.id,
                    "until": now.isoformat(),
                    "evidence": evidence.model_dump(mode="json"),
                },
            )
            count += 1
        return count
