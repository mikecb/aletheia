"""Conditions inside the company and their indicators (DESIGN 10.7). Part of Service (service.py)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from . import exposure as exp
from .model import (
    AletheiaError,
    Condition,
    Indicator,
    Principal,
)
from .state import RegisterState
from .svcbase import (
    CONNECTOR,
    _cursor_key,
    _money,
    _not_found,
    _p,
    _parse,
    _parse_date,
)


class ConditionMixin:
    # --- conditions inside the company (DESIGN 10.7) ---------------------------

    def set_condition(
        self, principal: Principal, condition: dict, rationale: str, key: str
    ) -> dict:
        """Create or revise a condition inside the company that several risks
        share: its scope, its bands from the usual state to the worst, the
        chance of each band in a year when it is not measured, the chance a
        band holds from one year to the next, and what each band after the
        first multiplies the odds that linked controls work by
        (`control_odds`). `follows` names drivers that, in a year they are
        present, multiply the odds of the bands after the first
        ([{driver_id, odds_multiplier}], or said as chance_with and
        chance_without: the chance it is out of its first band in a year the
        driver is present, and in one it is not); its chances are then for a
        year in which none of them is. For the risk function, in person. Its band is set by
        its indicator's readings, never here."""
        self._require_human(principal, "change conditions")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can change conditions"
                )
            payload, result = self._condition_change(tx.state, principal.id, condition)
            record("condition_set", payload, result)
            return result

        return self._write(principal, key, rationale, run, "set_condition")

    def _condition_change(
        self, state: RegisterState, by: str, condition: dict
    ) -> tuple[dict, dict]:
        """What setting a condition records, checked against the register, as
        `by` would set it: the ledger payload and the answer."""
        if not isinstance(condition, dict):
            raise AletheiaError("invalid_input", "a condition is an object")
        allowed = {
            "id",
            "name",
            "description",
            "scope_id",
            "bands",
            "chances",
            "stays",
            "stays_range",
            "control_odds",
            "follows",
        }
        if set(condition) - allowed:
            raise AletheiaError(
                "invalid_input",
                f"unknown field {sorted(set(condition) - allowed)[0]!r}; a condition's band "
                "is set by its indicator",
            )

        existing = state.conditions.get(str(condition.get("id", "")))
        kept = {}
        if existing is not None:
            kept = {"created_by": existing.created_by, "created_at": existing.created_at}
            if len(condition.get("bands", existing.bands)) == len(existing.bands):
                kept |= {
                    "state": existing.state,
                    "state_at": existing.state_at,
                    "state_from": existing.state_from,
                }
            elif any(i.condition_id == existing.id for i in state.indicators.values()):
                raise AletheiaError(
                    "conflict",
                    "its indicator maps readings onto the bands it has; change the "
                    "indicator's thresholds with the bands",
                )
            else:
                # New bands: what was measured, or decided, no longer names
                # one of them.
                kept |= {
                    "state": None,
                    "state_at": None,
                    "state_from": None,
                    "decided": [],
                    "history": [],
                    "learned": None,
                }
        if existing is not None and "control_odds" not in condition:
            # Keep the figures for bands that are still there.
            after = condition.get("bands", existing.bands)
            kept["control_odds"] = {
                b: x for b, x in existing.control_odds.items() if b in after[1:]
            }
        base = existing.model_dump() if existing else {}
        c = _parse(
            Condition,
            base | {"created_by": by, "created_at": self.store.clock()} | kept | condition,
            "condition",
        )
        if c.scope_id not in state.scopes:
            raise AletheiaError("invalid_input", f"unknown scope {c.scope_id!r}")
        for follow in c.follows:
            if follow.driver_id not in state.drivers:
                raise AletheiaError(
                    "invalid_input", f"unknown driver {follow.driver_id!r} in follows"
                )
        if c.follows:
            found = exp.circle(
                state.model_copy(update={"conditions": state.conditions | {c.id: c}})
            )
            if found:
                raise AletheiaError("invalid_input", found)
        return {"condition": c.model_dump(mode="json")}, {"condition_id": c.id, "bands": c.bands}

    @staticmethod
    def _follows_view(state: RegisterState, condition) -> dict:
        """The drivers a condition follows: what each does to its chances when
        present, and the chances that result over the next 12 months."""
        follows = [f for f in condition.follows if f.driver_id in state.drivers]
        if not follows:
            return {}

        def shifted(multiplier: float) -> dict:
            weights = [c * (multiplier if i else 1.0) for i, c in enumerate(condition.chances)]
            return {b: _p(w / sum(weights)) for b, w in zip(condition.bands, weights, strict=True)}

        world = exp.World(state)
        bands = world.band(condition.id)
        return {
            "follows": [
                {
                    "driver_id": f.driver_id,
                    "name": state.drivers[f.driver_id].name,
                    "odds_multiplier": f.odds_multiplier,
                    **f.as_said(),
                    "chance_present_this_year": _p(float(world.driver(f.driver_id).mean())),
                    "chances_when_present": shifted(f.odds_multiplier),
                }
                for f in follows
            ],
            # With the drivers it follows drawn in the same simulated years.
            # A condition that is measured is in its measured band this year.
            "chances_this_year": {
                b: _p(float((bands == i).mean())) for i, b in enumerate(condition.bands)
            },
        }

    def set_indicator(
        self, principal: Principal, indicator: dict, rationale: str, key: str
    ) -> dict:
        """Register an indicator as measuring a condition: the publisher's
        identifier for it (`source_ref`), which way is worse, where each band
        after the first begins (`thresholds`), its unit, and how often a
        reading is expected. Once registered, its readings set the condition's
        band and are no longer signals for an agent to weigh. For the risk
        function, in person."""
        self._require_human(principal, "register indicators")

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError(
                    "not_permitted_for_tier", "only the risk function can register indicators"
                )
            payload, result = self._indicator_change(tx.state, principal.id, indicator)
            record("indicator_set", payload, result)
            return result

        return self._write(principal, key, rationale, run, "set_indicator")

    def _indicator_change(
        self, state: RegisterState, by: str, indicator: dict
    ) -> tuple[dict, dict]:
        """What registering an indicator records, checked against the
        register, as `by` would register it: the ledger payload and the answer."""
        if not isinstance(indicator, dict):
            raise AletheiaError("invalid_input", "an indicator is an object")
        allowed = {
            "id",
            "name",
            "condition_id",
            "source_ref",
            "source_refs",
            "combine",
            "direction",
            "thresholds",
            "unit",
            "cadence_days",
        }
        if set(indicator) - allowed:
            raise AletheiaError(
                "invalid_input", f"unknown field {sorted(set(indicator) - allowed)[0]!r}"
            )

        existing = state.indicators.get(str(indicator.get("id", "")))
        base = existing.model_dump() if existing else {}
        refs = indicator.get("source_refs")
        if isinstance(refs, list) and refs and "source_ref" not in indicator:
            # Several readings: the first names it, as one reading does.
            indicator = indicator | {"source_ref": refs[0]}
        ind = _parse(
            Indicator,
            base | {"created_by": by, "created_at": self.store.clock()} | indicator,
            "indicator",
        )
        # A part no longer named is forgotten.
        ind.parts = {r: p for r, p in ind.parts.items() if r in ind.source_refs}
        condition = state.conditions.get(ind.condition_id)
        if condition is None:
            raise AletheiaError("invalid_input", f"unknown condition {ind.condition_id!r}")
        if len(ind.thresholds) != len(condition.bands) - 1:
            raise AletheiaError(
                "invalid_input",
                f"{condition.name} has {len(condition.bands)} bands, so give "
                f"{len(condition.bands) - 1} thresholds: where each band after "
                f"{condition.bands[0]!r} begins",
            )
        for other in state.indicators.values():
            if other.id == ind.id:
                continue
            for ref in set(other.refs()) & set(ind.refs()):
                raise AletheiaError("conflict", f"{ref!r} is already registered as {other.id}")
            if other.condition_id == ind.condition_id:
                raise AletheiaError(
                    "conflict", f"{condition.name} is already measured by {other.id}"
                )
        result = {
            "indicator_id": ind.id,
            "condition_id": condition.id,
            "bands": self._band_edges(condition, ind),
        }
        return {"indicator": ind.model_dump(mode="json")}, result

    @staticmethod
    def _band_edges(condition: Condition, indicator: Indicator) -> list[dict]:
        """Each band, and the reading it begins at."""
        return [
            {"band": band, "from": None if i == 0 else indicator.thresholds[i - 1]}
            for i, band in enumerate(condition.bands)
        ]

    def feed_cursor(self, source: str, feed: str | None = None) -> str | None:
        """The last cursor read from a publisher's feed; None before the first.
        A feed of readings is kept by its source alone, as it always was;
        the other feeds by source and feed, since one publisher has several."""
        return self.store.read().feed_cursors.get(_cursor_key(source, feed))

    def record_readings(self, source: str, readings: list[dict], cursor: str | None = None) -> dict:
        """Record readings from a publisher: each {indicator, value, at, ref?},
        where `indicator` is the publisher's identifier. A reading of a
        registered indicator sets its condition's band at once, as an
        observation; one already recorded, or older than the last, is
        skipped. Readings of indicators not registered are returned, so their
        old path (signals) can take them. `cursor`, for readings from a feed,
        is the position they were read up to: it is recorded with them, so the
        next read starts after it and nothing is read twice or missed."""
        if not isinstance(readings, list):
            raise AletheiaError("invalid_input", "readings is a list")
        with self.store.transaction() as tx:
            state = tx.state
            by_ref = {r: i for i in state.indicators.values() for r in i.refs()}
            recorded, unregistered, moved, released = 0, [], [], []
            offers: list[tuple[dict, datetime]] = []
            for n, raw in enumerate(readings, 1):
                if isinstance(raw, dict) and raw.get("retired") is True and "indicator" in raw:
                    # The publisher retired it: its last reading is no longer
                    # held by reading the feed (DESIGN 10.9).
                    gone = by_ref.get(str(raw["indicator"]))
                    if gone is not None and gone.last_feed is not None and cursor is not None:
                        self._system(tx, f"{CONNECTOR}:{source}", "indicator_released",
                                     {"indicator_id": gone.id})  # fmt: skip
                        released.append(gone.id)
                    continue
                if not isinstance(raw, dict) or not {"indicator", "value", "at"} <= set(raw):
                    raise AletheiaError(
                        "invalid_input", f"reading {n}: give indicator, value and at"
                    )
                if not isinstance(raw["indicator"], (str, int)) or isinstance(
                    raw["indicator"], bool
                ):
                    raise AletheiaError("invalid_input", f"reading {n}: indicator is a name")
                ref = str(raw["indicator"])
                value = raw["value"]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise AletheiaError("invalid_input", f"reading {n}: value is a finite number")
                try:
                    if not isinstance(raw["at"], (str, datetime)):
                        raise ValueError
                    at = _parse_date(raw["at"])
                except ValueError:
                    raise AletheiaError(
                        "invalid_input", f"reading {n}: at is a date or a time"
                    ) from None
                if raw.get("ref") is not None and not isinstance(raw["ref"], str):
                    raise AletheiaError("invalid_input", f"reading {n}: ref is text")
                counts = raw.get("counts")
                if counts is not None and not isinstance(counts, dict):
                    raise AletheiaError("invalid_input", f"reading {n}: counts is an object")
                indicator = by_ref.get(ref)
                if indicator is None:
                    unregistered.append(ref)
                    offers.append((raw | {"indicator": ref, "value": float(value)}, at))
                    continue
                period = raw.get("ref")
                feed = source if cursor is not None else None
                extra: dict = {}
                if indicator.source_refs:
                    # One part of a combination (DESIGN 10.9): kept, and the
                    # combination worked out once every part has a reading.
                    part = indicator.parts.get(ref) or {}
                    if part.get("at") and at <= datetime.fromisoformat(part["at"]):
                        continue
                    parts = {
                        r: p for r, p in indicator.parts.items() if r in indicator.source_refs
                    } | {ref: {"value": float(value), "at": at.isoformat(), "feed": feed,
                               "counts": counts}}  # fmt: skip
                    if set(parts) != set(indicator.source_refs):
                        self._system(tx, f"{CONNECTOR}:{source}", "indicator_part_read",
                                     {"indicator_id": indicator.id, "parts": parts})  # fmt: skip
                        continue
                    values = [p["value"] for p in parts.values()]
                    value = sum(values) if indicator.combine == "sum" else max(values)
                    began = at
                    at = min(datetime.fromisoformat(p["at"]) for p in parts.values())
                    feeds = {p.get("feed") for p in parts.values()}
                    feed = feeds.pop() if len(feeds) == 1 else None
                    period = None
                    extra = {"parts": parts, "began": began.isoformat()}
                elif (period is not None and period == indicator.last_ref) or (
                    indicator.last_at is not None and at <= indicator.last_at
                ):
                    continue
                elif counts is not None:
                    extra = {"counts": counts}
                condition = state.conditions[indicator.condition_id]
                band = indicator.band(float(value))
                before = condition.state
                self._system(
                    tx,
                    f"{CONNECTOR}:{source}",
                    "indicator_read",
                    {
                        "indicator_id": indicator.id,
                        "value": float(value),
                        "at": at.isoformat(),
                        "ref": period,
                        "band": band,
                        "feed": feed,
                    }
                    | extra,
                )
                recorded += 1
                if before != band:
                    moved.append(
                        {
                            "condition_id": condition.id,
                            "from": condition.bands[before] if before is not None else None,
                            "to": condition.bands[band],
                        }
                    )
            if cursor is not None and cursor != state.feed_cursors.get(source):
                self._system(
                    tx, f"{CONNECTOR}:{source}", "feed_read", {"source": source, "cursor": cursor}
                )
            out = {
                "source": source,
                "received": len(readings),
                "cursor": cursor,
                "recorded": recorded,
                "moved": moved,
                "unregistered": sorted(set(unregistered)),
            }
            if released:
                out["released"] = released
        if offers:
            self._offer(source, offers)
        if cursor is not None:
            self._mark_read(source)
        return out

    OFFER_DAYS = 90

    def _offer(self, source: str, offers: list[tuple[dict, datetime]]) -> None:
        """Keep what a publisher offers that no indicator is registered for:
        its name, unit and what it counts, its last value, and the last value
        of each day for 90 days, from which its range is shown (DESIGN 10.9).
        Kept beside the ledger: an offer moves no band."""
        held = self.store.offered()
        cutoff = (self.store.clock() - timedelta(days=self.OFFER_DAYS)).date().isoformat()
        changed: dict[str, dict] = {}
        for raw, at in sorted(offers, key=lambda x: x[1]):
            ref = raw["indicator"]
            was = changed.get(ref) or held.get(ref) or {"first_seen": at.isoformat(), "daily": {}}
            if was.get("last_at") and at.isoformat() < was["last_at"]:
                continue
            daily = {d: v for d, v in was["daily"].items() if d >= cutoff}
            daily[at.date().isoformat()] = raw["value"]
            changed[ref] = was | {
                "source": source,
                "name": raw.get("name") or was.get("name"),
                "unit": raw.get("unit") or was.get("unit"),
                "counts": raw.get("counts", was.get("counts")),
                "last_value": raw["value"],
                "last_at": at.isoformat(),
                "daily": daily,
            }
        self.store.put_offered(changed)

    def list_offered_indicators(
        self, principal: Principal, source: str | None = None, match: str | None = None
    ) -> dict:
        """What publishers offer as indicators that none is registered for yet
        (DESIGN 10.9): each one's identifier (the `source_ref` to register it
        with), name, unit, what it counts, its last value and when, and the
        lowest and highest of its daily values over the last 90 days. Names
        and counts only, as `list_feeds` gives feeds, so anyone may look."""
        import fnmatch

        state = self.store.read()
        registered = {r for i in state.indicators.values() for r in i.refs()}
        cutoff = (self.store.clock() - timedelta(days=self.OFFER_DAYS)).date().isoformat()
        out = []
        for ref, offer in sorted(self.store.offered().items()):
            if ref in registered or (source and offer.get("source") != source):
                continue
            if match and not fnmatch.fnmatchcase(ref, match):
                continue
            values = [v for d, v in offer.get("daily", {}).items() if d >= cutoff]
            out.append(
                {
                    "source_ref": ref,
                    "source": offer.get("source"),
                    "name": offer.get("name"),
                    "unit": offer.get("unit"),
                    "counts": offer.get("counts"),
                    "last_value": offer.get("last_value"),
                    "last_at": offer.get("last_at"),
                    "first_seen": offer.get("first_seen"),
                    "low_90d": min(values) if values else None,
                    "high_90d": max(values) if values else None,
                    "days_seen_90d": len(values),
                }
            )
        return {"offered": out, "count": len(out)}

    def _condition_measured(self, condition: Condition, state: RegisterState) -> dict:
        """Whether a condition's band is measured now, and how fresh it is, and
        the decisions taken that hold it in a band."""
        now = self.store.clock()
        held = {
            "held_by_decisions": [
                {
                    "decision_id": x.decision_id,
                    "band": condition.bands[x.band],
                    "from": x.start.date().isoformat(),
                    "until": x.until.date().isoformat(),
                    "now": x.start <= now < x.until,
                }
                for x in sorted(condition.decided, key=lambda x: x.start)
                if x.until > now
            ]
        }
        indicator = state.indicators.get(condition.state_from or "")
        if condition.state is None or condition.state_at is None or indicator is None:
            return {"measured": False, "band": None} | held
        reads = self.store.feed_reads()
        age = now - self._measured_until(indicator, condition.state_at, reads)
        feed = self._feed_health(indicator.last_feed, reads)
        out = held | {
            "measured": True,
            "band": condition.bands[condition.state],
            "read_at": condition.state_at.isoformat(),
            # Older than its cadence: stale. Past twice it, the engine stops
            # taking it as measured. A reading from a feed not read for long
            # is stale too, however recent: nothing newer could have arrived.
            "stale": age > timedelta(days=indicator.cadence_days) or bool(feed and feed["stale"]),
        }
        if feed is not None:
            out["feed"] = feed
        return out

    def _condition_summary(self, state: RegisterState, condition: Condition) -> dict:
        return {
            "condition_id": condition.id,
            "name": condition.name,
            "scope_id": condition.scope_id,
            "scope": self._scope_name(state, condition.scope_id),
            "bands": condition.bands,
            **self._condition_measured(condition, state),
        }

    def list_conditions(self, principal: Principal, scope_id: str | None = None) -> dict:
        """Conditions inside the company in scopes you can see, with the band
        each is measured in now."""
        state = self.store.read()
        inside = state.subtree(self._scope(state, principal, scope_id).id) if scope_id else None
        return {
            "conditions": [
                self._condition_summary(state, c)
                for c in sorted(state.conditions.values(), key=lambda c: c.id)
                if self._can_see(state, principal, c.scope_id)
                and (inside is None or c.scope_id in inside)
            ]
        }

    def get_condition(self, principal: Principal, condition_id: str) -> dict:
        """One condition: its bands, the band it is measured in, its
        indicator, the risks that depend on it, and what its scope's measures
        would be in each band, with the band at which the scope's budget state
        would first change: the indicator's red line, worked out rather than
        chosen."""
        state = self.store.read()
        condition = state.conditions.get(condition_id)
        if condition is None or not self._can_see(state, principal, condition.scope_id):
            raise _not_found("condition")
        indicator = next(
            (i for i in state.indicators.values() if i.condition_id == condition.id), None
        )
        risks = [
            {
                "risk_id": r.id,
                "title": r.spec.title,
                "scope": self._scope_name(state, r.scope_id),
                "multipliers": {b: link.multipliers.get(b, 1.0) for b in condition.bands[1:]},
                # In use: what the link has learned from the record, where it has.
                "in_use": dict(
                    zip(
                        condition.bands[1:],
                        exp.risk_band_multipliers(link, condition, r.id)[1:],
                        strict=True,
                    )
                ),
            }
            for r in sorted(state.active_risks(), key=lambda r: r.id)
            for link in r.spec.conditions
            if link.condition_id == condition.id and self._can_see(state, principal, r.scope_id)
        ]
        controls = [
            {
                "control_id": c.id,
                "name": c.name,
                "risk_id": c.risk_id,
                "odds_by_band": dict(
                    zip(
                        condition.bands[1:],
                        exp.control_band_odds(link, condition, c.id)[1:],
                        strict=True,
                    )
                ),
                "own_figures_for": sorted(link.odds),
            }
            for c in sorted(state.controls.values(), key=lambda c: c.id)
            if c.status == "active"
            and c.risk_id in state.risks
            and state.risks[c.risk_id].status == "active"
            and self._can_see(state, principal, state.risks[c.risk_id].scope_id)
            for link in c.conditions
            if link.condition_id == condition.id
        ]
        by_band, red_line = self._condition_bands(state, condition)
        out = self._condition_summary(state, condition) | {
            "untrusted_description": condition.description,
            "chances_when_not_measured": dict(zip(condition.bands, condition.chances, strict=True)),
            "chance_a_band_holds_a_year": (
                condition.stays_range.model_dump(exclude_none=True)
                if condition.stays_range
                else condition.stays
            ),
            **self._follows_view(state, condition),
            "indicator": (
                {
                    "indicator_id": indicator.id,
                    "name": indicator.name,
                    "source_ref": indicator.source_ref,
                    "direction": indicator.direction,
                    "unit": indicator.unit,
                    "bands": self._band_edges(condition, indicator),
                    "cadence_days": indicator.cadence_days,
                    "last_value": indicator.last_value,
                    "last_read": indicator.last_at.isoformat() if indicator.last_at else None,
                }
                if indicator
                else None
            ),
            "risks_depending_on_it": risks,
            # What each band after the first multiplies the odds that a linked
            # control works by, unless the control gives its own figure.
            "control_odds": {b: condition.control_odds.get(b, 1.0) for b in condition.bands[1:]},
            "controls_it_weakens": controls,
            # What its links have learned from losses and tests in each band,
            # and how far each side is counted for its predictions.
            "learning": (
                {
                    "at": condition.learned.at.isoformat(),
                    "risks": condition.learned.risks,
                    "controls": condition.learned.controls,
                }
                if condition.learned
                else None
            ),
            # The scope's 12-month measures with the condition held in each band.
            "if_in_band": by_band,
            "red_line": red_line,
        }
        if indicator and red_line:
            i = condition.bands.index(red_line["band"])
            red_line["reading"] = indicator.thresholds[i - 1]
        return out

    def _condition_bands(self, state: RegisterState, condition: Condition):
        """The condition's scope measured with the condition held in each band,
        and the first band in which its budget state differs from the usual
        band's."""
        rows, red = [], None
        usual = None
        for i, band in enumerate(condition.bands):
            held = condition.model_copy(update={"state": i, "decided": []})
            after = state.model_copy(update={"conditions": state.conditions | {held.id: held}})
            e = exp.scope_exposure(after, exp.Trials(after, self.store), condition.scope_id)
            status = exp.budget_status(after, e)["state"]
            rows.append(
                {
                    "band": band,
                    "eal": _money(e.eal),
                    "tail": _money(e.tail),
                    "intangible": {c: _p(p) for c, p in e.intangible.items() if p > 0},
                    "budget_state": status,
                }
            )
            if i == 0:
                usual = status
            elif red is None and status != usual:
                red = {"band": band, "budget_state": status, "usual_budget_state": usual}
        return rows, red
