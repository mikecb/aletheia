"""Signals, feeds and jobs. Part of Service (service.py)."""

from __future__ import annotations

from datetime import datetime, timedelta

from . import (
    agentwork,
    escalation,
    obligations,
    svcbase,
)
from . import exposure as exp
from .model import (
    AletheiaError,
    Control,
    Evidence,
    Job,
    Obligation,
    Principal,
    Signal,
    System,
    ThirdParty,
    Tier,
    obligation_key,
)
from .store import Transaction
from .svcbase import (
    AGENT_WRITES,
    CONNECTOR,
    SCHEDULER,
    _cursor_key,
    _not_found,
    _parse,
    _parse_date,
)

# The source of the signals raised for obligations' gaps.
OBLIGATION_SOURCE = "obligations"


class SignalMixin:
    # --- signals and jobs ----------------------------------------------------

    def ingest(
        self,
        source: str,
        scope_id: str,
        signals: list[dict],
        cursor: str | None = None,
        feed: str | None = None,
    ) -> dict:
        """Record what a connector saw. A signal already recorded is skipped.
        `cursor`, for signals from a publisher's `feed`, is the position they
        were read up to, recorded with them as for readings."""
        with self.store.transaction() as tx:
            if scope_id not in tx.state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {scope_id!r}")
            added = 0
            counting = [(i, c) for i in tx.state.indicators.values() for c in i.counting(source)]
            for raw in signals:
                raw = dict(raw)
                facts = raw.pop("facts", None)
                counted = self._counted_by(tx.state, counting, facts)
                named = isinstance(facts, dict) and tx.state.systems.get(facts.get("system") or "")
                if named and named.tier:
                    # How much the system matters, so an outage of it is
                    # reported with its system and hours (DESIGN 10.10).
                    price = tx.state.tier_prices.get(named.tier)
                    raw["body"] = (
                        (raw.get("body") or "")
                        + f"\nSystem {named.id} ({named.name or 'unnamed'}) is {named.tier}"
                        + (
                            "; a loss that names it and its hours down is offered a cost "
                            "from its tier's price."
                            if price
                            else "; its tier has no price."
                        )
                    )
                if counted:
                    raw["counted_by"] = [i.id for i in counted]
                    raw["body"] = (
                        (raw.get("body") or "")
                        + "\n\n"
                        + "\n".join(
                            f"Counted by indicator {i.id} ({i.name}), which measures condition "
                            f"{i.condition_id}: its band already carries this. Do not weigh it "
                            "again as evidence on a risk's rate."
                            for i in counted
                        )
                    )
                signal = _parse(
                    Signal,
                    {
                        **raw,
                        "id": f"{source}:{raw.get('id')}",
                        "source": source,
                        "scope_id": scope_id,
                        "recorded_at": self.store.clock(),
                    },
                    "signal",
                )
                if signal.id in tx.state.signals:
                    continue
                self._system(
                    tx,
                    f"{CONNECTOR}:{source}",
                    "signal_recorded",
                    {"signal": signal.model_dump(mode="json")},
                )
                added += 1
            out = {"source": source, "received": len(signals), "new": added}
            if feed is not None:
                self._feed_read(tx, source, feed, cursor)
                out["cursor"] = cursor
        if feed is not None:
            self._mark_read(_cursor_key(source, feed))
        return out

    @staticmethod
    def _counted_by(state, indicators: list, facts: dict | None) -> list:
        """The registered indicators whose readings count the record a signal
        is about (DESIGN 10.9). A reading says what it counts by the fields of
        the records' own feed; a record is matched on its feed, severity,
        system, its system's tier, and site, over its whole life, so the
        signals for its opening and its closing are both counted: the count
        went up with one and down with the other. Its state and age are not
        matched: a finding too new for a backlog count will be in it later."""
        if not isinstance(facts, dict) or not indicators:
            return []
        out = {}
        for ind, c in indicators:
            if c.get("feed") != facts.get("feed"):
                continue
            if c.get("severity") and facts.get("severity") not in c["severity"]:
                continue
            if c.get("system") and facts.get("system") != c["system"]:
                continue
            if c.get("third_party") and facts.get("third_party") != c["third_party"]:
                continue
            if c.get("site") and facts.get("site") != c["site"]:
                continue
            if c.get("tier"):
                system = state.systems.get(facts.get("system") or "")
                if system is None or system.tier != c["tier"]:
                    continue
            out[ind.id] = ind
        return [out[k] for k in sorted(out)]

    def _feed_read(self, tx: Transaction, source: str, feed: str, cursor: str | None) -> None:
        key = _cursor_key(source, feed)
        if cursor is not None and cursor != tx.state.feed_cursors.get(key):
            self._system(
                tx, f"{CONNECTOR}:{source}", "feed_read", {"source": key, "cursor": cursor}
            )

    def record_control_results(
        self, source: str, feed: str, results: list[dict], cursor: str | None = None
    ) -> dict:
        """Record a publisher's control results (connectors.nomos_control_results)
        and count every week that has ended as tests of the controls that name
        the publisher's control by `outside_ref` (control_results.py). Tests
        are observations and apply at once. A week is counted once for a
        publisher, and its tests are keyed by the week, so a rerun, or a
        result read again from a snapshot, counts nothing twice. A result that
        no active control names is counted in the answer and recorded as
        nothing."""
        from . import control_results as cr

        who = f"{CONNECTOR}:{source}"
        if not isinstance(results, list):
            raise AletheiaError("invalid_input", "results is a list")
        clean: list[dict] = []
        with self.store.transaction() as tx:
            for n, line in enumerate(results, 1):
                if not isinstance(line, dict) or not (
                    {"system", "control", "result", "since"} == set(line)
                    or {"system", "control", "retired_at"} == set(line)
                ):
                    raise AletheiaError(
                        "invalid_input",
                        f"result {n}: give system, control and result since, or retired_at",
                    )
                if "result" in line and line["result"] not in cr.RESULTS:
                    raise AletheiaError(
                        "invalid_input", f"result {n}: result is one of {', '.join(cr.RESULTS)}"
                    )
                field = "since" if "since" in line else "retired_at"
                try:
                    at = _parse_date(line[field]) if isinstance(line[field], str) else None
                except ValueError:
                    at = None
                if at is None or not all(
                    isinstance(line[k], str) and line[k] for k in ("system", "control")
                ):
                    raise AletheiaError(
                        "invalid_input", f"result {n}: system and control are names, {field} a time"
                    )
                clean.append(line | {field: at.isoformat()})
            results = clean
            if results:
                self._system(
                    tx,
                    who,
                    "control_results_read",
                    {"source": source, "feed": feed, "results": results},
                )
            self._feed_read(tx, source, feed, cursor)
            state = tx.state
            tracks = [t for t in state.outside_results.values() if t.source == source]
            named: dict[str, list[Control]] = {}
            for c in state.controls.values():
                risk = state.risks.get(c.risk_id)
                if (
                    c.outside_ref
                    and c.status == "active"
                    and c.planned_for is None
                    and risk is not None
                    and risk.status == "active"
                ):
                    named.setdefault(c.outside_ref, []).append(c)
                if (
                    c.meets
                    and c.status == "active"
                    and c.planned_for is None
                    and risk is not None
                    and risk.status == "active"
                ):
                    # An obligation it meets is the publisher's sub-control on
                    # that system (DESIGN 10.8).
                    for m in c.meets:
                        ref = f"{source}:{m.system}/{m.sub_control}"
                        if c not in named.get(ref, []):
                            named.setdefault(ref, []).append(c)

            def controls_for(system: str, control: str) -> list[Control]:
                out: list[Control] = []
                for ref in cr.refs(source, system, control):
                    out += [c for c in named.get(ref, []) if c not in out]
                return out

            unmatched = {
                (x["system"], x["control"])
                for x in results
                if not controls_for(x["system"], x["control"])
            }
            start = state.results_counted_to.get(source)
            through = cr.counted_through(self.store.clock())
            weeks, recorded = [], []
            while start is not None and start + cr.WEEK <= through:
                counts: dict[str, list[int]] = {}
                for track in tracks:
                    result = cr.outcome(track, start)
                    if result is None:
                        continue
                    matched = [
                        c
                        for c in controls_for(track.system, track.control)
                        # Not a test of a control that was not yet in place.
                        if c.in_place_since is None or c.in_place_since < start + cr.WEEK
                    ]
                    if not matched:
                        unmatched.add((track.system, track.control))
                    for c in matched:
                        tally = counts.setdefault(c.id, [0, 0])
                        tally[0] += 1
                        tally[1] += result == "failed"
                for control_id, (tests, failures) in sorted(counts.items()):
                    control = tx.state.controls[control_id]
                    ref = f"{source}:{feed}:{start.date().isoformat()}"
                    if any(ev.source_ref == ref for ev in control.evidence):
                        continue
                    ev = Evidence(
                        id=svcbase._new("ev"),
                        factor="probability",
                        observations={"tests": tests, "failures": failures},
                        scale=exp.odds_now(tx.state, control),
                        in_bands=exp.bands_now(tx.state, control),
                        summary=(
                            f"{source} {feed}, week of {start.date().isoformat()}: "
                            f"{tests} checked as "
                            f"{control.outside_ref or 'the obligations it meets'}, "
                            f"{failures} deviating"
                        ),
                        source_ref=ref,
                        submitted_by=who,
                        recorded_at=self.store.clock(),
                    )
                    self._system(
                        tx,
                        who,
                        "control_tested",
                        {
                            "control_id": control.id,
                            "risk_id": control.risk_id,
                            "evidence": [ev.model_dump(mode="json")],
                        },
                    )
                    recorded.append(
                        {
                            "control_id": control.id,
                            "week": start.date().isoformat(),
                            "tests": tests,
                            "failures": failures,
                        }
                    )
                weeks.append(start.date().isoformat())
                start += cr.WEEK
            if weeks:
                self._system(
                    tx,
                    who,
                    "control_results_counted",
                    {"source": source, "through": start.isoformat(), "weeks": weeks},
                )
            out = {
                "source": source,
                "received": len(results),
                "cursor": cursor,
                "weeks_counted": weeks,
                "tests_recorded": recorded,
                # Results that name no active control in place: read, and
                # recorded as nothing.
                "unmatched": len(unmatched),
            }
            # A result that leaves an obligation deviating or missing is a signal.
            raised = self._obligation_signals(tx, who)
            if raised:
                out["signals"] = raised
        self._mark_read(_cursor_key(source, feed))
        return out

    def _changed_records(
        self, known: dict, rows: list[dict], model, fields: tuple[str, ...], key, what: str
    ) -> dict[str, dict]:
        """The rows read from a publisher that are new or differ from what is
        held, by key, each checked against the model it is kept as. A row
        read again unchanged is dropped, so a snapshot read again records
        nothing."""
        if not isinstance(rows, list):
            raise AletheiaError("invalid_input", f"{what}s is a list")
        now = self.store.clock()
        changed: dict[str, dict] = {}
        for n, raw in enumerate(rows, 1):
            if not isinstance(raw, dict) or set(raw) != set(fields):
                raise AletheiaError("invalid_input", f"{what} {n}: give {', '.join(fields)}")
            k = key(raw)
            fresh = _parse(model, raw | {"known_from": now, "updated_at": now}, what)
            had = known.get(k)
            if had is not None and had.model_dump(include=set(fields)) == fresh.model_dump(
                include=set(fields)
            ):
                changed.pop(k, None)
                continue
            changed[k] = {f: raw[f] for f in fields}
        return changed

    def _record_read(
        self, tx, who: str, event: str, name: str, source: str, feed: str, changed: dict
    ) -> None:
        if changed:
            self._system(
                tx, who, event, {"source": source, "feed": feed, name: list(changed.values())}
            )

    def record_systems(
        self, source: str, feed: str, systems: list[dict], cursor: str | None = None
    ) -> dict:
        """Record Nomos's systems as its catalog feed gives them
        (connectors.nomos_catalog), so that risks and controls can name them
        (DESIGN 10.8). Only a system that is new or has changed is written to
        the ledger. A system is never removed: one the catalog retires is
        kept and marked retired, and the risks and controls that name it
        show it so."""
        fields = ("id", "name", "owner", "tier", "tier_since", "status", "retired_at")
        with self.store.transaction() as tx:
            changed = self._changed_records(
                tx.state.systems, systems, System, fields, lambda r: r["id"], "system"
            )
            self._record_read(
                tx, f"{CONNECTOR}:{source}", "systems_read", "systems", source, feed, changed
            )
            self._feed_read(tx, source, feed, cursor)
        self._mark_read(_cursor_key(source, feed))
        return {
            "source": source,
            "received": len(systems),
            "changed": sorted(changed),
            "retired": sorted(k for k, v in changed.items() if v["status"] == "retired"),
            "cursor": cursor,
        }

    def record_tiers(
        self, source: str, feed: str, tiers: list[dict], cursor: str | None = None
    ) -> dict:
        """Record what each criticality tier means, from Pallas
        (connectors.pallas_tiers; DESIGN 10.8), shown beside a system's tier."""
        fields = ("tier", "rank", "definition", "rules", "version", "effective_from")
        with self.store.transaction() as tx:
            changed = self._changed_records(
                tx.state.tiers, tiers, Tier, fields, lambda r: r["tier"], "tier"
            )
            self._record_read(
                tx, f"{CONNECTOR}:{source}", "tiers_read", "tiers", source, feed, changed
            )
            self._feed_read(tx, source, feed, cursor)
        self._mark_read(_cursor_key(source, feed))
        return {"source": source, "received": len(tiers), "changed": sorted(changed),
                "cursor": cursor}  # fmt: skip

    def record_third_parties(
        self, source: str, feed: str, parties: list[dict], cursor: str | None = None
    ) -> dict:
        """Record Pallas's third parties (connectors.pallas_third_parties;
        DESIGN 10.8): what sanctions screening screens, and the systems each
        serves. An ended one is kept, marked ended."""
        fields = ("id", "name", "parent", "jurisdictions", "data_kinds", "services",
                  "contract", "systems", "ended")  # fmt: skip
        with self.store.transaction() as tx:
            changed = self._changed_records(
                tx.state.third_parties, parties, ThirdParty, fields, lambda r: r["id"],
                "third_party",
            )  # fmt: skip
            self._record_read(
                tx, f"{CONNECTOR}:{source}", "third_parties_read", "third_parties", source, feed,
                changed,
            )  # fmt: skip
            self._feed_read(tx, source, feed, cursor)
        self._mark_read(_cursor_key(source, feed))
        return {
            "source": source,
            "received": len(parties),
            "changed": sorted(changed),
            "ended": sorted(k for k, v in changed.items() if v["ended"]),
            "cursor": cursor,
        }

    def record_obligations(
        self, source: str, feed: str, obligations: list[dict], cursor: str | None = None
    ) -> dict:
        """Record Pallas's expected controls as obligations
        (connectors.pallas_expected_controls; DESIGN 10.8). Only one that is
        new or has changed is written to the ledger. Then each obligation
        that is excepted, or that a publisher's results show deviating or
        missing, is raised as a signal of kind `obligation`, once for each
        time it reaches that state. Nothing else is created."""
        who = f"{CONNECTOR}:{source}"
        fields = (
            "system", "sub_control", "statement", "type", "owner", "common_control", "basis",
            "effective_from", "provisional", "exception", "frameworks", "status", "retired_at",
        )  # fmt: skip
        with self.store.transaction() as tx:
            changed = self._changed_records(
                tx.state.obligations,
                obligations,
                Obligation,
                fields,
                lambda r: obligation_key(r["system"], r["sub_control"]),
                "obligation",
            )
            self._record_read(tx, who, "obligations_read", "obligations", source, feed, changed)
            self._feed_read(tx, source, feed, cursor)
            raised = self._obligation_signals(tx, who)
        self._mark_read(_cursor_key(source, feed))
        return {
            "source": source,
            "received": len(obligations),
            "changed": sorted(changed),
            "retired": sorted(k for k, v in changed.items() if v["status"] == "retired"),
            "signals": raised,
            "cursor": cursor,
        }

    def _obligation_signals(self, tx: Transaction, who: str) -> list[str]:
        """Raise a signal for each gap an obligation has reached and not yet
        signalled (obligations.gaps). It belongs to the one scope whose
        risks name the system, or else to the company."""
        state = tx.state
        root = state.root()
        if root is None:
            return []
        raised = []
        for k in sorted(state.obligations):
            ob = state.obligations[k]
            for gap, since in obligations.gaps(state, ob):
                sid = f"{OBLIGATION_SOURCE}:{k}:{gap}:{since}"
                if sid in state.signals:
                    continue
                scopes = obligations.naming_scopes(state, ob.system)
                system = state.systems.get(ob.system)
                details = [
                    f"System: {ob.system}" + (f" ({system.name})" if system else ""),
                    f"Sub-control: {ob.sub_control}",
                    f"Statement: {ob.statement}",
                    f"State: {gap} since {since}",
                ]
                if ob.frameworks:
                    details.append(f"Frameworks: {', '.join(ob.frameworks)}")
                if ob.exception:
                    details.append(
                        f"Exception until {ob.exception.get('until')}: "
                        f"{ob.exception.get('instead') or ''}"
                    )
                met = [c.id for c in obligations.meeting(state, ob)]
                details.append(f"Met by: {', '.join(met) if met else 'no control on the register'}")
                signal = Signal(
                    id=sid,
                    source=OBLIGATION_SOURCE,
                    kind="obligation",
                    title=f"{ob.sub_control} on {ob.system} is {gap}",
                    body="\n".join(details),
                    scope_id=scopes[0] if len(scopes) == 1 else root.id,
                    recorded_at=self.store.clock(),
                )
                self._system(tx, who, "signal_recorded", {"signal": signal.model_dump(mode="json")})
                raised.append(sid)
        return raised

    def _create_job(self, tx: Transaction, **fields) -> Job:
        job = Job(id=svcbase._new("job"), created_at=self.store.clock(), **fields)
        self._system(tx, SCHEDULER, "job_created", {"job": job.model_dump(mode="json")})
        return job

    def create_job(
        self, role: str, scope_id: str, question: str, risk_ids: list[str] | None = None
    ) -> dict:
        """Queue one job by hand (the scheduler does this for routine work)."""
        if role not in AGENT_WRITES:
            raise AletheiaError("invalid_input", f"role is one of {', '.join(AGENT_WRITES)}")
        if not question or not question.strip():
            raise AletheiaError("invalid_input", "a job needs a question")
        with self.store.transaction() as tx:
            if scope_id not in tx.state.scopes:
                raise AletheiaError("invalid_input", f"unknown scope {scope_id!r}")
            inside = tx.state.subtree(scope_id)
            for rid in risk_ids or []:
                if rid not in tx.state.risks or tx.state.risks[rid].scope_id not in inside:
                    raise AletheiaError("invalid_input", f"risk {rid!r} is not in that scope")
            job = self._create_job(
                tx,
                role=role,
                scope_id=scope_id,
                question=question.strip(),
                reason="requested by hand",
                risk_ids=risk_ids or [],
            )
            return {"job_id": job.id}

    def plan_jobs(self) -> dict:
        """Queue the routine work: new signals to read, and estimates that
        have had nothing new for too long."""
        with self.store.transaction() as tx:
            state, now = tx.state, self.store.clock()
            created: list[str] = []
            assigned = {sid for j in state.jobs.values() for sid in j.signal_ids}
            fresh: dict[str, list[str]] = {}
            for signal in sorted(state.signals.values(), key=lambda x: x.recorded_at):
                if signal.id not in assigned and signal.scope_id in state.scopes:
                    fresh.setdefault(signal.scope_id, []).append(signal.id)
            cap = state.settings.max_signals_per_job
            for scope_id, ids in sorted(fresh.items()):
                batch = ids[:cap]
                for role, question in (
                    (
                        "update",
                        "Do any of these signals bear on a risk already in the "
                        "register? Where one does, submit it as evidence.",
                    ),
                    (
                        "discovery",
                        "Do any of these signals reveal a risk that is not in the "
                        "register? Where one does, propose it.",
                    ),
                ):
                    job = self._create_job(
                        tx,
                        role=role,
                        scope_id=scope_id,
                        question=question,
                        reason="new signals",
                        signal_ids=batch,
                    )
                    created.append(job.id)

            horizon = timedelta(days=state.settings.stale_after_days)
            busy = {
                rid
                for j in state.jobs.values()
                if j.status in ("queued", "running")
                for rid in j.risk_ids
            }
            reviewed: dict[str, datetime] = {}
            for j in state.jobs.values():
                if j.role == "update" and j.status == "completed":
                    for rid in j.risk_ids:
                        reviewed[rid] = max(reviewed.get(rid, j.finished_at), j.finished_at)
            stale: dict[str, list[str]] = {}
            for risk in state.active_risks():
                last = max(
                    [
                        risk.created_at,
                        *(
                            ev.recorded_at
                            for ev in risk.evidence
                            if ev.submitted_by != escalation.ENGINE
                        ),
                    ]
                    + ([reviewed[risk.id]] if risk.id in reviewed else [])
                )
                if now - last >= horizon and risk.id not in busy:
                    stale.setdefault(risk.scope_id, []).append(risk.id)
            for scope_id, ids in sorted(stale.items()):
                job = self._create_job(
                    tx,
                    role="update",
                    scope_id=scope_id,
                    risk_ids=sorted(ids),
                    question="These estimates have had nothing new for a while. Look for "
                    "evidence that bears on each and submit what you find.",
                    reason="stale estimates",
                )
                created.append(job.id)
            return {"created": created}

    def start_job(self, job_id: str) -> Principal:
        """Mark a queued job as running and return the identity its agent uses."""
        with self.store.transaction() as tx:
            job = tx.state.jobs.get(job_id)
            if job is None:
                raise _not_found("job")
            if job.status != "queued":
                raise AletheiaError("conflict", f"this job is already {job.status}")
            self._system(tx, SCHEDULER, "job_started", {"job_id": job.id})
            return self.job_principal(job)

    @staticmethod
    def job_principal(job: Job) -> Principal:
        return Principal(id=f"agent:{job.role}:{job.id}", job_id=job.id, role=job.role)

    def principal_for_job(self, job_id: str) -> Principal:
        job = self.store.read().jobs.get(job_id)
        if job is None or job.status != "running":
            raise AletheiaError("not_permitted_for_tier", "this job is not running")
        return self.job_principal(job)

    def fail_job(self, job_id: str, reason: str) -> None:
        with self.store.transaction() as tx:
            job = tx.state.jobs.get(job_id)
            if job is not None and job.status in ("queued", "running"):
                self._system(tx, SCHEDULER, "job_failed", {"job_id": job_id, "reason": reason})

    def _job_view(self, job: Job) -> dict:
        return {
            "job_id": job.id,
            "role": job.role,
            "scope_id": job.scope_id,
            "status": job.status,
            "reason": job.reason,
            "question": job.question,
            "created_at": job.created_at.isoformat(),
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "report": job.report,
            "failure": job.failure,
            "ledger_refs": job.calls,
        }

    def list_jobs(self, principal: Principal, status: str | None = None) -> dict:
        """Platform agent runs, for the risk function and audit."""
        state = self.store.read()
        if not self._sees_all(state, principal):
            raise _not_found("job list")
        jobs = [j for j in state.jobs.values() if status is None or j.status == status]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return {"jobs": [self._job_view(j) for j in jobs]}

    def get_job(self, principal: Principal) -> dict:
        """The calling agent's assignment and its bounded context."""
        state = self.store.read()
        job = state.jobs.get(principal.job_id) if principal.job_id else None
        if job is None:
            raise _not_found("job; this tool is for platform agents")
        scope = state.scopes[job.scope_id]
        inside = state.subtree(scope.id)
        named = set(job.risk_ids)
        risks = [
            self._risk_summary(r) | {"in_question": r.id in named}
            for r in state.active_risks()
            if r.scope_id in inside and (not named or r.id in named or job.signal_ids)
        ]
        return {
            "job_id": job.id,
            "role": job.role,
            "status": job.status,
            "question": job.question,
            "scope": {"scope_id": scope.id, "name": scope.name},
            "risks": risks,
            "breaches": [
                self._breach_summary(state, state.breaches[bid])
                for bid in job.breach_ids
                if bid in state.breaches
            ],
            "may_brief": self._briefable(state, job) if job.role == "briefing" else [],
            # What became of this role's recent proposals (AGENTS-CONVENTION 4).
            "earlier_decisions": agentwork.earlier_decisions(state, job),
            "decisions": [
                {
                    "decision_id": d.id,
                    "untrusted_title": d.title,
                    "untrusted_description": d.description,
                    "risks_it_listed": [
                        state.risks[rid].spec.title for rid in d.risk_ids if rid in state.risks
                    ],
                }
                for did in job.decision_ids
                if (d := state.decisions.get(did)) is not None
            ],
            "loss_events": [
                self._loss_view(state, state.losses[eid])
                for eid in job.loss_event_ids
                if eid in state.losses
            ],
            "flags": [
                f for f in (state.calibration or {}).get("flags", []) if f["risk_id"] in named
            ],
            "signals": [
                {
                    "signal_id": sig.id,
                    "source": sig.source,
                    "kind": sig.kind,
                    "untrusted_title": sig.title,
                    "untrusted_body": sig.body,
                    "url": sig.url,
                    "observed_at": sig.observed_at.isoformat() if sig.observed_at else None,
                }
                for sid in job.signal_ids
                if (sig := state.signals.get(sid)) is not None
            ],
            "you_may_write_with": sorted(AGENT_WRITES[job.role]),
            "finish_with": "complete_job",
        }

    def complete_job(
        self,
        principal: Principal,
        summary: str,
        examined: list[str],
        findings: list[str],
        confidence: float,
        idempotency_key: str,
    ) -> dict:
        if principal.job_id is None:
            raise _not_found("job; this tool is for platform agents")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise AletheiaError("invalid_input", "confidence is between 0 and 1")
        if not isinstance(examined, list) or not isinstance(findings, list):
            raise AletheiaError("invalid_input", "examined and findings are lists")

        def run(tx, record):
            job = tx.state.jobs[principal.job_id]
            report = {
                "untrusted_summary": summary,
                "untrusted_examined": [str(x) for x in examined],
                "untrusted_findings": [str(x) for x in findings],
                "confidence": float(confidence),
            }
            result = {"job_id": job.id, "status": "completed", "calls_made": len(job.calls)}
            record("job_completed", {"job_id": job.id, "report": report}, result)
            return result

        return self._write(principal, idempotency_key, summary or "completed", run, "complete_job")
