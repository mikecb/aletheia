"""The register as derived from the ledger.

`apply` is the only place state changes. Current state is the fold of `apply`
over every ledger entry; state at a past time is the fold over the entries
recorded up to then (DESIGN 10.1). Commands are validated before an entry is
written, so `apply` itself never rejects."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import Field

from . import control_results
from .model import (
    DEFAULT_HARM_CLASSES,
    BandSpell,
    Beliefs,
    Breach,
    Budget,
    Condition,
    ConditionSetting,
    Control,
    Decision,
    Draft,
    Driver,
    Entry,
    Evidence,
    HarmClassDef,
    Indicator,
    Job,
    LinkLearning,
    LossEvent,
    Model,
    Notification,
    Obligation,
    OutsideResult,
    Proposal,
    Risk,
    RiskSpec,
    Scope,
    Settings,
    Signal,
    System,
    ThirdParty,
    Tier,
    TierPrice,
)


class RegisterState(Model):
    # When the last entry was recorded: the moment the register describes.
    as_of: datetime | None = None
    settings: Settings = Settings()
    # The allowance each scope carries for what the register does not contain,
    # as a share added to its measures. A scope without one uses the nearest
    # one above it.
    unmodelled: dict[str, float] = {}
    # The share of its children's measured diversification benefit a scope may
    # allocate on (DESIGN 6.2). A scope without one uses the nearest one above
    # it; none anywhere means no credit.
    diversification: dict[str, float] = {}
    # Each platform agent role's latest evaluation (evalbar.py), by role.
    eval_results: dict[str, dict[str, Any]] = {}
    # Outside data recorded for a reference class, by "<class>|<factor>"
    # (see pooling.py).
    class_data: dict[str, dict[str, Any]] = {}
    # Reference classes merged into another: name key -> the class's key.
    class_aliases: dict[str, str] = {}
    # Pairs of risks someone with authority has said are not the same, each
    # as "a|b" with a < b, so that they are no longer offered as duplicates.
    distinct_risks: list[str] = []
    # Pairs of risks the risk function has said share no cause, though they
    # share a system (DESIGN 10.12): "a|b", no longer offered for a link.
    independent_risks: list[str] = []
    # The last cursor read from each publisher's feed: by source for a feed
    # of readings, and by "<source>/<feed>" for the others.
    feed_cursors: dict[str, str] = {}
    # Outside control results still to be counted as tests, by publisher,
    # system and control (control_results.py), and for each publisher the
    # start of the first week not yet counted.
    outside_results: dict[str, OutsideResult] = {}
    results_counted_to: dict[str, datetime] = {}
    # Nomos's systems, by Nomos's system id, as its catalog feed last said
    # (DESIGN 10.8). What risks and controls name in `systems`.
    systems: dict[str, System] = {}
    # Pallas's expected controls, by "<system>/<sub-control>", as its
    # expected-controls feed last said (DESIGN 10.8).
    obligations: dict[str, Obligation] = {}
    # Pallas's criticality tiers, by tier, and its third parties, by id.
    tiers: dict[str, Tier] = {}
    # What an hour down costs for a system of each tier, set here by the
    # risk function (DESIGN 10.10).
    tier_prices: dict[str, TierPrice] = {}
    # The systems whose outages were last said to contradict their tier,
    # and what was said (asserted, suggests, since), so that each is said
    # once (DESIGN 10.10). Cleared when the owner asserts the tier again.
    tier_flags: dict[str, dict[str, Any]] = {}
    third_parties: dict[str, ThirdParty] = {}
    # The feeds Aletheia publishes that each reader, a service client of the
    # identity provider, may read (DESIGN 10.8): client id -> feeds.
    feed_grants: dict[str, list[str]] = {}
    scopes: dict[str, Scope] = {}
    # The harm classes an intangible risk may be in, by id: three to start
    # with, and whatever the risk function defines (DESIGN 5.5).
    harm_classes: dict[str, HarmClassDef] = Field(
        default_factory=lambda: {c.id: c.model_copy() for c in DEFAULT_HARM_CLASSES}
    )
    drivers: dict[str, Driver] = {}
    conditions: dict[str, Condition] = {}
    indicators: dict[str, Indicator] = {}
    risks: dict[str, Risk] = {}
    budgets: dict[str, Budget] = {}
    proposals: dict[str, Proposal] = {}
    drafts: dict[str, Draft] = {}
    breaches: dict[str, Breach] = {}
    signals: dict[str, Signal] = {}
    jobs: dict[str, Job] = {}
    losses: dict[str, LossEvent] = {}
    decisions: dict[str, Decision] = {}
    controls: dict[str, Control] = {}
    notifications: dict[str, Notification] = {}
    # "<scope id>|<limit>" for each limit whose owner has been warned.
    warned: list[str] = []
    # The latest scoring of sources against outcomes (see calibration.py).
    calibration: dict[str, Any] | None = None
    # "<scope id>|<limit>" -> when the limit was first seen exceeded
    watches: dict[str, datetime] = {}
    roles: dict[str, list[str]] = {}
    # principal + idempotency key -> the result first returned
    results: dict[str, Any] = Field(default_factory=dict)

    # --- tree helpers ---

    def root(self) -> Scope | None:
        return next((s for s in self.scopes.values() if s.parent_id is None), None)

    def children(self, scope_id: str) -> list[Scope]:
        return sorted(
            (s for s in self.scopes.values() if s.parent_id == scope_id), key=lambda s: s.name
        )

    def subtree(self, scope_id: str) -> set[str]:
        """The scope and all its descendants."""
        out, frontier = {scope_id}, [scope_id]
        while frontier:
            current = frontier.pop()
            for s in self.scopes.values():
                if s.parent_id == current and s.id not in out:
                    out.add(s.id)
                    frontier.append(s.id)
        return out

    def allowance(self, scope_id: str) -> float:
        """The share added to a scope's measures for what is not modelled."""
        for current in (scope_id, *self.ancestors(scope_id)):
            if current in self.unmodelled:
                return self.unmodelled[current]
        return 0.0

    def diversification_share(self, scope_id: str) -> float:
        """The share of its children's diversification benefit a scope may
        allocate on."""
        for current in (scope_id, *self.ancestors(scope_id)):
            if current in self.diversification:
                return self.diversification[current]
        return 0.0

    def ancestors(self, scope_id: str) -> list[str]:
        """Parent, grandparent, ... up to the root."""
        out: list[str] = []
        current = self.scopes[scope_id].parent_id
        while current is not None:
            out.append(current)
            current = self.scopes[current].parent_id
        return out

    def harm_classes_in_order(self) -> list[HarmClassDef]:
        """The defined harm classes in a fixed order: the three defined from
        the start, then the rest by id. (A store may not keep the order they
        were defined in.)"""
        first = [c.id for c in DEFAULT_HARM_CLASSES]
        return sorted(
            self.harm_classes.values(),
            key=lambda c: (first.index(c.id) if c.id in first else len(first), c.id),
        )

    def harm_class_ids(self) -> list[str]:
        """Every harm class a measure is reported for: those defined and in
        use, and any a risk still names."""
        named = {r.spec.harm_class for r in self.active_risks() if r.spec.harm_class}
        return [
            c.id for c in self.harm_classes_in_order() if c.status == "active" or c.id in named
        ] + sorted(named - set(self.harm_classes))

    def active_risks(self) -> list[Risk]:
        return [r for r in self.risks.values() if r.status == "active"]

    def live_risks(self) -> list[Risk]:
        """Active risks that can happen yet: not those waiting on a start date."""
        return [r for r in self.active_risks() if r.live]

    def controls_on(self, risk_id: str, planned: bool = False) -> tuple[Control, ...]:
        """The working controls recorded on a risk, in a fixed order; or, with
        `planned`, the ones that are planned and not yet in place."""
        return tuple(
            sorted(
                (
                    c
                    for c in self.controls.values()
                    if c.risk_id == risk_id
                    and c.status == "active"
                    and (c.planned_for is not None) == planned
                ),
                key=lambda c: c.id,
            )
        )

    def active_breaches(self) -> list[Breach]:
        return [b for b in self.breaches.values() if b.status != "closed"]


def apply(state: RegisterState, entry: Entry) -> None:
    """Apply one ledger entry to the register."""
    p = entry.payload
    state.as_of = entry.recorded_at
    match entry.type:
        case "company_bootstrapped":
            state.settings = Settings(**p["settings"])
            scope = Scope(**p["scope"])
            state.scopes[scope.id] = scope
        case "role_granted":
            roles = state.roles.setdefault(p["principal"], [])
            if p["role"] not in roles:
                roles.append(p["role"])
        case "driver_set":
            driver = Driver(**p["driver"])
            state.drivers[driver.id] = driver
        case "harm_class_set":
            harm = HarmClassDef(**p["harm_class"])
            state.harm_classes[harm.id] = harm
        case "limit_warning":
            key = f"{p['scope_id']}|{p['limit']}"
            if key not in state.warned:
                state.warned.append(key)
        case "limit_warning_cleared":
            key = f"{p['scope_id']}|{p['limit']}"
            if key in state.warned:
                state.warned.remove(key)
        case "notification_queued":
            note = Notification(**p["notification"])
            state.notifications[note.id] = note
        case "notification_delivered":
            note = state.notifications[p["notification_id"]]
            note.attempts += 1
            note.status, note.last_error = p["status"], p.get("error")
            if p["status"] == "sent":
                note.sent_at = entry.recorded_at
        case "risk_started":
            risk = state.risks[p["risk_id"]]
            # Quiet time counts as evidence only from when it could happen.
            risk.started_at = risk.clock_at = entry.recorded_at
        case "control_tested":
            for ev in p["evidence"]:
                state.controls[p["control_id"]].evidence.append(Evidence(**ev))
        case "driver_evidence_applied":
            for ev in p["evidence"]:
                state.drivers[p["driver_id"]].evidence.append(Evidence(**ev))
        case "risk_proposed":
            proposal = Proposal(**p["proposal"])
            state.proposals[proposal.id] = proposal
        case "unmodelled_set":
            if p["share"] is None:
                state.unmodelled.pop(p["scope_id"], None)
            else:
                state.unmodelled[p["scope_id"]] = p["share"]
        case "eval_recorded":
            state.eval_results[p["role"]] = {k: v for k, v in p.items() if k != "result"}
        case "diversification_set":
            if p["share"] is None:
                state.diversification.pop(p["scope_id"], None)
            else:
                state.diversification[p["scope_id"]] = p["share"]
        case "condition_set":
            state.conditions[p["condition"]["id"]] = Condition(**p["condition"])
        case "indicator_set":
            state.indicators[p["indicator"]["id"]] = Indicator(**p["indicator"])
        case "indicator_read":
            indicator = state.indicators[p["indicator_id"]]
            indicator.last_value = p["value"]
            indicator.last_at = datetime.fromisoformat(p["at"])
            indicator.last_ref = p.get("ref")
            indicator.last_feed = p.get("feed")
            if "counts" in p:
                indicator.last_counts = p["counts"]
            if "parts" in p:
                indicator.parts = p["parts"]
            condition = state.conditions[indicator.condition_id]
            condition.state = p["band"]
            condition.state_at = indicator.last_at
            condition.state_from = indicator.id
            # A combination's time is its oldest part's; its band began when
            # the part that moved it was read.
            began = datetime.fromisoformat(p["began"]) if p.get("began") else indicator.last_at
            condition.history.append(BandSpell(at=began, band=p["band"]))
        case "indicator_part_read":
            # A part of a combination read before every part has been.
            state.indicators[p["indicator_id"]].parts = p["parts"]
        case "indicator_released":
            # The publisher retired what it measured: its last reading no
            # longer holds while the feed is read, and runs out by its age.
            state.indicators[p["indicator_id"]].last_feed = None
        case "condition_lapsed":
            condition = state.conditions[p["condition_id"]]
            lapsed = entry.recorded_at
            indicator = state.indicators.get(p.get("indicator_id") or "")
            if indicator is not None and condition.state_at is not None:
                # Unmeasured from when the reading ran out, not from when
                # noticed. A reading from a feed held until the feed was last
                # read (DESIGN 10.9).
                held = p.get("measured_until")
                since = datetime.fromisoformat(held) if held else condition.state_at
                lapsed = min(lapsed, since + timedelta(days=2 * indicator.cadence_days))
            condition.state = None
            condition.history.append(BandSpell(at=lapsed, band=None))
        case "links_learned":
            for cid, raw in p["learned"].items():
                if cid in state.conditions:
                    state.conditions[cid].learned = LinkLearning(**raw)
        case "feed_read":
            state.feed_cursors[p["source"]] = p["cursor"]
        case "control_results_read":
            source = p["source"]
            if source not in state.results_counted_to:
                state.results_counted_to[source] = control_results.week_start(entry.recorded_at)
            for line in p["results"]:
                control_results.take(state.outside_results, source, line, entry.recorded_at)
        case "systems_read":
            for raw in p["systems"]:
                known = state.systems.get(raw["id"])
                fresh = System(
                    **raw,
                    known_from=known.known_from if known else entry.recorded_at,
                    updated_at=entry.recorded_at,
                )
                state.systems[fresh.id] = fresh
                if known and (known.tier, known.tier_since) != (fresh.tier, fresh.tier_since):
                    # The owner asserted its tier again: what was said of the
                    # old assertion no longer stands.
                    state.tier_flags.pop(fresh.id, None)
        case "obligations_read":
            for raw in p["obligations"]:
                k = f"{raw['system']}/{raw['sub_control']}"
                known = state.obligations.get(k)
                state.obligations[k] = Obligation(
                    **raw,
                    known_from=known.known_from if known else entry.recorded_at,
                    updated_at=entry.recorded_at,
                )
        case "tiers_read":
            for raw in p["tiers"]:
                known = state.tiers.get(raw["tier"])
                state.tiers[raw["tier"]] = Tier(
                    **raw,
                    known_from=known.known_from if known else entry.recorded_at,
                    updated_at=entry.recorded_at,
                )
        case "third_parties_read":
            for raw in p["third_parties"]:
                known = state.third_parties.get(raw["id"])
                state.third_parties[raw["id"]] = ThirdParty(
                    **raw,
                    known_from=known.known_from if known else entry.recorded_at,
                    updated_at=entry.recorded_at,
                )
        case "feed_granted":
            feeds = [f for f in state.feed_grants.get(p["client"], []) if f != p["feed"]]
            if p["granted"]:
                feeds.append(p["feed"])
            if feeds:
                state.feed_grants[p["client"]] = sorted(feeds)
            else:
                state.feed_grants.pop(p["client"], None)
        case "control_results_counted":
            through = datetime.fromisoformat(p["through"])
            state.results_counted_to[p["source"]] = through
            control_results.trim(state.outside_results, p["source"], through)
        case "risks_marked_distinct":
            pair = "|".join(sorted(p["risk_ids"]))
            if pair not in state.distinct_risks:
                state.distinct_risks.append(pair)
        case "risks_marked_independent":
            pair = "|".join(sorted(p["risk_ids"]))
            if pair not in state.independent_risks:
                state.independent_risks.append(pair)
        case "reference_classes_merged":
            into = p["into"]
            for key in p["merged"]:
                state.class_aliases[key] = into
            for key, target in list(state.class_aliases.items()):
                if target in p["merged"]:
                    state.class_aliases[key] = into
            for key, factor in p.get("data_moved", []):
                rec = state.class_data.pop(f"{key}|{factor}")
                state.class_data[f"{into}|{factor}"] = rec | {"reference_class": into}
        case "class_data_recorded":
            key = f"{p['reference_class']}|{p['factor']}"
            if p["data"] is None:
                state.class_data.pop(key, None)
            else:
                state.class_data[key] = {
                    k: p[k] for k in ("reference_class", "factor", "data", "relevance", "source")
                } | {"recorded_by": entry.principal, "recorded_at": entry.recorded_at}
        case "proposal_endorsed":
            proposal = state.proposals[p["proposal_id"]]
            proposal.accepted_for = sorted({*proposal.accepted_for, *p["scopes"]})
        case "proposal_decided":
            proposal = state.proposals[p["proposal_id"]]
            proposal.status = p["status"]
            proposal.decided_by, proposal.decided_at = entry.principal, entry.recorded_at
            proposal.decision_rationale = entry.rationale
            if p["status"] == "accepted" and proposal.kind == "control":
                control = Control(**p["control"])
                state.controls[control.id] = control
            elif p["status"] == "accepted" and proposal.kind == "risk_change":
                risk = state.risks[p["risk_id"]]
                if p.get("retire"):
                    risk.status, risk.retired_at = "retired", entry.recorded_at
                    risk.duplicate_of = p.get("duplicate_of")
                else:
                    risk.spec = RiskSpec(**p["spec"])
            elif p["status"] == "accepted" and proposal.kind == "driver_evidence":
                for ev in p["evidence"]:
                    state.drivers[p["driver_id"]].evidence.append(Evidence(**ev))
            elif p["status"] == "accepted" and proposal.kind in ("estimate", "repool"):
                risk = state.risks[p["risk_id"]]
                proposal.risk_id = risk.id
                risk.spec = RiskSpec(**p["spec"])
                risk.priors = Beliefs(**p["priors"])
                if "pooled" in p:
                    risk.pooled = p["pooled"]
                if proposal.kind == "estimate":
                    # Re-pooling keeps the estimator's own belief, so the
                    # estimate is still theirs.
                    risk.estimated_by = proposal.proposed_by
                    risk.estimated_at = entry.recorded_at
            elif p["status"] == "accepted" and proposal.kind == "withdrawal":
                risk = state.risks[p["risk_id"]]
                risk.evidence = [ev for ev in risk.evidence if ev.id != p["evidence_id"]]
            elif p["status"] == "accepted" and proposal.kind == "evidence":
                proposal.risk_id = p["risk_id"]
                for ev in p["evidence"]:
                    state.risks[p["risk_id"]].evidence.append(Evidence(**ev))
            elif p["status"] == "accepted":
                risk = Risk(
                    id=p["risk_id"],
                    spec=RiskSpec(**p["spec"]),
                    priors=Beliefs(**p["priors"]),
                    pooled=p.get("pooled"),
                    created_at=entry.recorded_at,
                    # An owner who amended the ranges owns the estimate.
                    estimated_by=(
                        entry.principal
                        if p.get("result", {}).get("amended")
                        else proposal.proposed_by
                    ),
                    estimated_at=entry.recorded_at,
                )
                state.risks[risk.id] = risk
                proposal.risk_id = risk.id
                proposal.spec = risk.spec
        case "evidence_applied":
            risk = state.risks[p["risk_id"]]
            for ev in p["evidence"]:
                risk.evidence.append(Evidence(**ev))
        case "evidence_withdrawn":
            risk = state.risks[p["risk_id"]]
            risk.evidence = [ev for ev in risk.evidence if ev.id != p["evidence_id"]]
        case "decision_proposed":
            decision = Decision(**p["decision"])
            state.decisions[decision.id] = decision
        case "decision_decided":
            decision = state.decisions[p["decision_id"]]
            decision.status = p["status"]
            decision.decided_by, decision.decided_at = entry.principal, entry.recorded_at
            decision.evaluation_when_taken = p.get("evaluation", [])
            for raw in p.get("risks", []):
                risk = Risk(**raw)
                state.risks[risk.id] = risk
                decision.risk_ids.append(risk.id)
            for risk_id in p.get("retired", []):
                state.risks[risk_id].status = "retired"
                state.risks[risk_id].retired_at = entry.recorded_at
            for raw in p.get("controls", []):
                control = Control(**raw)
                state.controls[control.id] = control
            for control_id in p.get("controls_removed", []):
                state.controls[control_id].status = "removed"
            for item in p.get("conditions_set", []):
                if item["condition_id"] in state.conditions:
                    state.conditions[item["condition_id"]].decided.append(
                        ConditionSetting(**item["setting"])
                    )
            for change in p.get("restated", []):
                risk = state.risks[change["risk_id"]]
                risk.spec = RiskSpec(**change["spec"])
                risk.priors = Beliefs(**change["priors"])
                if "pooled" in change:
                    risk.pooled = change["pooled"]
                risk.estimated_by = decision.proposed_by
                risk.estimated_at = entry.recorded_at
        case "decision_outcome_recorded":
            decision = state.decisions[p["decision_id"]]
            decision.realised_gain = p["realised_gain"]
            decision.outcome_notes = p.get("notes", "")
            decision.outcome_recorded_at = entry.recorded_at
        case "loss_reported":
            event = LossEvent(**p["event"])
            state.losses[event.id] = event
            _apply_loss_evidence(state, p)
        case "tier_price_set":
            price = TierPrice(**p["price"])
            state.tier_prices[price.tier] = price
        case "tier_flagged":
            state.tier_flags[p["system"]] = {
                k: p["evidence"][k] for k in ("asserted", "suggests", "since")
            }
        case "loss_decided":
            event = state.losses[p["event_id"]]
            event.status, event.decided_by = p["status"], entry.principal
            if "cost" in p:
                # The figure its confirmer put in, or took from the tier's price.
                event.cost, event.cost_from = p["cost"], p.get("cost_from")
            _apply_loss_evidence(state, p)
        case "quiet_period_applied":
            risk = state.risks[p["risk_id"]]
            risk.evidence.append(Evidence(**p["evidence"]))
            risk.clock_at = datetime.fromisoformat(p["until"])
        case "calibration_updated":
            state.calibration = p["calibration"]
        case "signal_recorded":
            signal = Signal(**p["signal"])
            state.signals[signal.id] = signal
        case "job_created":
            job = Job(**p["job"])
            state.jobs[job.id] = job
        case "job_started":
            job = state.jobs[p["job_id"]]
            job.status, job.started_at = "running", entry.recorded_at
        case "job_completed":
            job = state.jobs[p["job_id"]]
            job.status, job.finished_at, job.report = "completed", entry.recorded_at, p["report"]
        case "job_run":
            state.jobs[p["job_id"]].run = p["run"]
        case "job_failed":
            job = state.jobs[p["job_id"]]
            job.status, job.finished_at, job.failure = "failed", entry.recorded_at, p["reason"]
        case "draft_created":
            draft = Draft(**p["draft"])
            state.drafts[draft.id] = draft
        case "draft_declined":
            state.drafts[p["draft_id"]].status = "declined"
        case "draft_committed":
            draft = state.drafts[p["draft_id"]]
            draft.status = "committed"
            for scope in p.get("scopes", []):
                state.scopes[scope["id"]] = Scope(**scope)
            for budget in p.get("budgets", []):
                state.budgets[budget["scope_id"]] = Budget(**budget)
            for move in p.get("risk_moves", []):
                risk = state.risks[move["risk_id"]]
                risk.spec = risk.spec.model_copy(update={"scope_id": move["to"]})
            for change in p.get("breach_changes", []):
                _change_breach(state, change, entry)
            for merged in p.get("merged_into", []):
                _repoint(state, merged["from"], merged["to"])
            for scope_id in p.get("scopes_removed", []):
                state.scopes.pop(scope_id, None)
                state.budgets.pop(scope_id, None)
        case "breach_observed":
            state.watches[f"{p['scope_id']}|{p['limit']}"] = datetime.fromisoformat(p["since"])
        case "breach_observation_cleared":
            state.watches.pop(f"{p['scope_id']}|{p['limit']}", None)
        case "breach_opened":
            breach = Breach(**p["breach"])
            state.breaches[breach.id] = breach
            state.watches.pop(f"{breach.scope_id}|{breach.limit}", None)
        case "breach_changed":
            _change_breach(state, p, entry)
    if entry.job_id is not None and not entry.type.startswith("job_"):
        state.jobs[entry.job_id].calls.append(entry.id)
    if entry.idempotency_key is not None and "result" in p:
        state.results[f"{entry.principal}\x1f{entry.idempotency_key}"] = p["result"]


def _repoint(state: RegisterState, old: str, new: str) -> None:
    """After a merge, everything that referred to the old scope refers to the
    one it was merged into. History stays with the risks and records."""
    for risk in state.risks.values():
        shares = risk.spec.apportionment
        if shares and old in shares:
            merged = dict(shares)
            merged[new] = merged.get(new, 0.0) + merged.pop(old)
            risk.spec = risk.spec.model_copy(update={"apportionment": merged})
    for collection in (state.losses, state.decisions, state.jobs, state.signals, state.proposals):
        for item in collection.values():
            if item.scope_id == old:
                item.scope_id = new
    for key in [k for k in state.watches if k.startswith(f"{old}|")]:
        state.watches.pop(key)


def _apply_loss_evidence(state: RegisterState, p: dict) -> None:
    if "in_bands" in p:
        event_id = p.get("event_id") or p["event"]["id"]
        state.losses[event_id].in_bands = p["in_bands"]
    for ev in p.get("evidence", []):
        state.risks[p["risk_id"]].evidence.append(Evidence(**ev))


def _change_breach(state: RegisterState, change: dict, entry: Entry) -> None:
    breach = state.breaches[change["breach_id"]]
    data = breach.model_dump(mode="json") | change["patch"]
    for event in change["events"]:
        data["history"].append(
            {"at": entry.recorded_at.isoformat(), "by": entry.principal, **event}
        )
    state.breaches[breach.id] = Breach.model_validate(data)


def fold(entries: list[Entry]) -> RegisterState:
    state = RegisterState()
    for entry in entries:
        apply(state, entry)
    return state
