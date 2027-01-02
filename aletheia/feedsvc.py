"""The feeds Aletheia publishes, and who may read them (DESIGN 10.8). Part
of Service (service.py)."""

from __future__ import annotations

import re
from datetime import date

from . import agentwork, riskfeed
from .model import AletheiaError, Principal
from .svcbase import _not_found

# The most lines one changes response carries (FEED-CONVENTION v0.3).
MAX_LIMIT = 10_000
# What a reader may be granted: the risk feed, its figures, and what the
# platform's agents did (agentwork.py).
GRANTS = (*riskfeed.GRANTS, agentwork.FEED)
FEEDS = (riskfeed.FEED, agentwork.FEED)
_CLIENT = re.compile(r"^[A-Za-z0-9._:@-]{1,200}$")


class FeedMixin:
    def grant_feed(
        self, principal: Principal, client: str, feed: str, revoke: bool = False
    ) -> dict:
        """Let a reader, a service client of the identity provider, read one
        of the feeds Aletheia publishes, or stop it. Only the risk function
        grants, in person: `risk-figures` gives a reader the company's own
        view of its losses."""
        self._require_human(principal, "grant a feed")
        if feed not in GRANTS:
            raise AletheiaError("invalid_input", f"feed is one of {', '.join(GRANTS)}")
        if not isinstance(client, str) or not _CLIENT.match(client):
            raise AletheiaError("invalid_input", "client is the reader's client id")
        when = self.store.clock().isoformat()

        def run(tx, record):
            if "risk_function" not in self._roles(tx.state, principal):
                raise AletheiaError("not_permitted_for_tier", "only the risk function grants feeds")
            result = {"client": client, "feed": feed, "granted": not revoke}
            record("feed_granted", dict(result), result)
            return result

        verb = "Stop" if revoke else "Let"
        return self._write(
            principal,
            f"feed:{client}:{feed}:{not revoke}:{when}",
            f"{verb} {client} read {feed}.",
            run,
        )

    def publish_feeds(self) -> dict:
        """Work out the risk feed's records from the register and publish a
        line for each that is new, has changed or has gone. Nothing is
        worked out while no reader is granted the feed."""
        state = self.store.read()
        if not state.feed_grants:
            return {"published": 0, "note": "no reader is granted a feed"}
        work = self.publish_agent_work()  # type: ignore[attr-defined]
        if not any(riskfeed.FEED in grants for grants in state.feed_grants.values()):
            return {"published": work}
        now = self.store.clock().isoformat()
        records = riskfeed.records(state, self.store)
        current, _ = self.store.published_current(riskfeed.FEED)
        lines = []
        for k, (key, record) in sorted(records.items()):
            had = current.get(k)
            if had is None or had["record"] != record:
                lines.append({"op": "upsert", "key": key, "record": record,
                              "recorded_at": now, "effective_at": now})  # fmt: skip
        for k, had in sorted(current.items()):
            if k not in records:
                lines.append({"op": "retire", "key": had["key"], "record": had["record"],
                              "recorded_at": now, "effective_at": now})  # fmt: skip
        self.store.publish(riskfeed.FEED, lines)
        return {"published": len(lines) + work}

    def _reader(self, client: str, feed: str) -> list[str]:
        grants = self.store.read().feed_grants.get(client, [])
        if feed not in FEEDS or feed not in grants:
            raise _not_found("feed")
        return grants

    def feed_snapshot(self, client: str, feed: str, as_of: str | None = None) -> list[dict]:
        """The feed as it stands: one line per record, ordered by cursor,
        then the trailer naming the cursor it is consistent with. Only the
        current view is held, so `as_of` may name a date no earlier than the
        last line published: the answer is the same for every such date."""
        grants = self._reader(client, feed)
        current, last = self.store.published_current(feed)
        if as_of is not None:
            try:
                asked = date.fromisoformat(as_of)
            except ValueError:
                raise AletheiaError("invalid_input", "as_of is a date") from None
            newest = max((x["recorded_at"] for x in current.values()), default=None)
            if newest is not None and asked < date.fromisoformat(newest[:10]):
                raise AletheiaError(
                    "invalid_input", "only the current view is held; ask as of a later date"
                )
        lines = sorted(current.values(), key=lambda x: x["cursor"])
        out = [self._line(x, grants) for x in lines]
        return [*out, self._trailer(feed, last, len(out), False)]

    def feed_changes(self, client: str, feed: str, after: str, limit: int | None) -> list[dict]:
        """The lines after a cursor, at most `limit` of them, then the
        trailer: `more` says to ask again from its cursor."""
        grants = self._reader(client, feed)
        try:
            start = int(after)
            size = MAX_LIMIT if limit is None else int(limit)
        except (TypeError, ValueError):
            raise AletheiaError("invalid_input", "after is a cursor and limit a number") from None
        if start < 0 or not 1 <= size <= MAX_LIMIT:
            raise AletheiaError("invalid_input", f"limit is between 1 and {MAX_LIMIT}")
        rows = self.store.published(feed, start, size + 1)
        more = len(rows) > size
        rows = rows[:size]
        cursor = rows[-1]["cursor"] if rows else start
        out = [self._line(x, grants) for x in rows]
        return [*out, self._trailer(feed, cursor, len(out), more)]

    @staticmethod
    def _line(row: dict, grants: list[str]) -> dict:
        line = {
            "feed": row["feed"],
            "v": 1,
            "cursor": str(row["cursor"]),
            "op": row["op"],
            "recorded_at": row["recorded_at"],
            "effective_at": row["effective_at"],
            "key": row["key"],
            "record": row["record"],
        }
        return riskfeed.for_reader(line, grants)

    @staticmethod
    def _trailer(feed: str, cursor: int, count: int, more: bool) -> dict:
        return {"feed": feed, "v": 1, "trailer": True, "cursor": str(cursor), "count": count,
                "more": more}  # fmt: skip
