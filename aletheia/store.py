"""Storage: the append-only ledger, the derived register, and cached trial
vectors (STACK 4). `MemoryStore` is for tests and experiments; `PostgresStore`
is the real one. Both run the same `apply` over the same entries."""

from __future__ import annotations

import json
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import NamedTuple, Protocol

import numpy as np

from .model import Entry
from .simulation import RiskTrials
from .state import RegisterState, apply, fold

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Transaction(Protocol):
    state: RegisterState
    appended: list[Entry]

    def append(self, entry: Entry) -> Entry: ...


class Store(Protocol):
    clock: Clock

    def transaction(self) -> contextmanager[Transaction]: ...
    def read(self, as_of: datetime | None = None) -> RegisterState: ...
    def entries(self, until: datetime | None = None) -> list[Entry]: ...
    def get_trials(self, key: str) -> RiskTrials | None: ...
    def put_trials(self, key: str, trials: RiskTrials) -> None: ...
    def last_run(self, task: str) -> ScheduledRun | None: ...
    def record_run(self, task: str, at: datetime, ok: bool, detail: str) -> None: ...
    def mark_feed_read(self, key: str, at: datetime) -> None: ...
    def feed_reads(self) -> dict[str, datetime]: ...
    def offered(self) -> dict[str, dict]: ...
    def put_offered(self, items: dict[str, dict]) -> None: ...
    def publish(self, feed: str, lines: list[dict]) -> None: ...
    def published(self, feed: str, after: int, limit: int) -> list[dict]: ...
    def published_current(self, feed: str) -> tuple[dict[str, dict], int]: ...


def _key_text(key: dict) -> str:
    """A record's key as text, the same for the same key."""
    return json.dumps(key, sort_keys=True, separators=(",", ":"))


class ScheduledRun(NamedTuple):
    """The last time the worker ran a scheduled task, and how it went. Kept
    beside the ledger, not in it: running a task is not a fact about risk."""

    at: datetime
    ok: bool
    detail: str


def _pack(trials: RiskTrials) -> bytes:
    loss = b"" if trials.loss is None else trials.loss.astype(np.float64).tobytes()
    events = trials.events.astype(np.int32).tobytes()
    header = json.dumps({"n": len(trials.events), "priced": trials.loss is not None}).encode()
    return zlib.compress(len(header).to_bytes(4, "big") + header + events + loss, 1)


def _unpack(blob: bytes) -> RiskTrials:
    raw = zlib.decompress(blob)
    size = int.from_bytes(raw[:4], "big")
    header = json.loads(raw[4 : 4 + size])
    n, body = header["n"], raw[4 + size :]
    events = np.frombuffer(body[: 4 * n], dtype=np.int32)
    loss = np.frombuffer(body[4 * n :], dtype=np.float64) if header["priced"] else None
    return RiskTrials(events=events, loss=loss)


# --- in memory ---------------------------------------------------------------


class _MemoryTx:
    def __init__(self, store: MemoryStore):
        self._store = store
        self.state = store._state.model_copy(deep=True)
        self.pending: list[Entry] = []
        self.appended = self.pending  # every entry written in this transaction

    def append(self, entry: Entry) -> Entry:
        entry = entry.model_copy(update={"seq": len(self._store._entries) + len(self.pending) + 1})
        apply(self.state, entry)
        self.pending.append(entry)
        return entry


# Set for the length of a dry run (STACK 8): every transaction begun under it
# is worked out in full and then dropped, never kept.
DRY_RUN: ContextVar[bool] = ContextVar("aletheia_dry_run", default=False)


@contextmanager
def dry_run() -> Iterator[None]:
    token = DRY_RUN.set(True)
    try:
        yield
    finally:
        DRY_RUN.reset(token)


class MemoryStore:
    def __init__(self, clock: Clock = utcnow):
        self.clock = clock
        self._entries: list[Entry] = []
        self._state = RegisterState()
        self._trials: dict[str, bytes] = {}
        self._runs: dict[str, ScheduledRun] = {}
        self._reads: dict[str, datetime] = {}
        self._offered: dict[str, dict] = {}
        self._published: list[dict] = []

    @contextmanager
    def transaction(self) -> Iterator[_MemoryTx]:
        tx = _MemoryTx(self)
        yield tx
        if DRY_RUN.get():
            return
        self._entries.extend(tx.pending)
        self._state = tx.state

    def read(self, as_of: datetime | None = None) -> RegisterState:
        if as_of is None:
            return self._state.model_copy(deep=True)
        return fold(self.entries(until=as_of))

    def entries(self, until: datetime | None = None) -> list[Entry]:
        return [e for e in self._entries if until is None or e.recorded_at <= until]

    def get_trials(self, key: str) -> RiskTrials | None:
        blob = self._trials.get(key)
        return _unpack(blob) if blob else None

    def put_trials(self, key: str, trials: RiskTrials) -> None:
        self._trials[key] = _pack(trials)

    def last_run(self, task: str) -> ScheduledRun | None:
        return self._runs.get(task)

    def record_run(self, task: str, at: datetime, ok: bool, detail: str) -> None:
        self._runs[task] = ScheduledRun(at, ok, detail)

    def mark_feed_read(self, key: str, at: datetime) -> None:
        self._reads[key] = at

    def feed_reads(self) -> dict[str, datetime]:
        return dict(self._reads)

    def offered(self) -> dict[str, dict]:
        return json.loads(json.dumps(self._offered))

    def put_offered(self, items: dict[str, dict]) -> None:
        if not DRY_RUN.get():
            self._offered.update(json.loads(json.dumps(items, default=str)))

    # --- what Aletheia publishes (DESIGN 10.8) ---

    def publish(self, feed: str, lines: list[dict]) -> None:
        """Append lines to a feed Aletheia publishes, each given the next
        cursor. A line is {op, key, record, recorded_at, effective_at}."""
        if DRY_RUN.get():
            return
        for line in lines:
            self._published.append(
                {"cursor": len(self._published) + 1, "feed": feed}
                | json.loads(json.dumps(line, default=str))
            )

    def published(self, feed: str, after: int, limit: int) -> list[dict]:
        rows = [x for x in self._published if x["feed"] == feed and x["cursor"] > after]
        return [dict(x) for x in rows[:limit]]

    def published_current(self, feed: str) -> tuple[dict[str, dict], int]:
        """The last line of each key still published (not retired), by the
        key as JSON, and the last cursor of all."""
        latest: dict[str, dict] = {}
        for x in self._published:
            if x["feed"] == feed:
                latest[_key_text(x["key"])] = dict(x)
        last = self._published[-1]["cursor"] if self._published else 0
        return {k: v for k, v in latest.items() if v["op"] == "upsert"}, last


# --- postgres ----------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    seq             bigserial PRIMARY KEY,
    id              text NOT NULL UNIQUE,
    type            text NOT NULL,
    payload         jsonb NOT NULL,
    principal       text NOT NULL,
    rationale       text NOT NULL,
    idempotency_key text,
    recorded_at     timestamptz NOT NULL,
    job_id          text
);
ALTER TABLE ledger ADD COLUMN IF NOT EXISTS job_id text;
ALTER TABLE ledger ADD COLUMN IF NOT EXISTS agent text;

CREATE OR REPLACE FUNCTION ledger_is_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'the ledger is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS ledger_no_change ON ledger;
CREATE TRIGGER ledger_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_is_append_only();

-- The register as of the latest entry: a projection of the ledger, rebuilt
-- by replay at any time.
CREATE TABLE IF NOT EXISTS register (
    id       boolean PRIMARY KEY DEFAULT true CHECK (id),
    seq      bigint NOT NULL,
    state    jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS trial_vectors (
    key        text PRIMARY KEY,
    data       bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- The worker's scheduled tasks: when each last ran, and how it went.
CREATE TABLE IF NOT EXISTS scheduled_runs (
    task   text PRIMARY KEY,
    ran_at timestamptz NOT NULL,
    ok     boolean NOT NULL,
    detail text NOT NULL
);

-- When each publisher's feed was last read in full, whether or not it had
-- anything new: a feed not read for long is stale (issue 76).
CREATE TABLE IF NOT EXISTS feed_reads (
    feed    text PRIMARY KEY,
    read_at timestamptz NOT NULL
);

-- What publishers' readings offer that no indicator is registered for yet
-- (DESIGN 10.9): the last of each, and its range. A cache, not a fact about risk.
CREATE TABLE IF NOT EXISTS offered_indicators (
    indicator text PRIMARY KEY,
    offer     jsonb NOT NULL
);

-- The lines of the feeds Aletheia publishes (DESIGN 10.8), in one order:
-- the cursor. Append-only, like the ledger; worked out from it, so it can
-- be rebuilt.
CREATE TABLE IF NOT EXISTS published_lines (
    cursor       bigserial PRIMARY KEY,
    feed         text NOT NULL,
    key          text NOT NULL,
    op           text NOT NULL,
    line         jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS published_lines_feed ON published_lines (feed, cursor);
"""

_LOCK = 4_715_001  # advisory lock: one writer at a time


class _PostgresTx:
    def __init__(self, cur, state: RegisterState):
        self._cur = cur
        self.state = state
        self.last_seq = 0
        self.dirty = False
        self.appended: list[Entry] = []

    def append(self, entry: Entry) -> Entry:
        self._cur.execute(
            "INSERT INTO ledger (id, type, payload, principal, rationale, idempotency_key,"
            " recorded_at, job_id, agent) VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)"
            " RETURNING seq",
            (
                entry.id,
                entry.type,
                json.dumps(entry.payload),
                entry.principal,
                entry.rationale,
                entry.idempotency_key,
                entry.recorded_at,
                entry.job_id,
                entry.agent,
            ),
        )
        entry = entry.model_copy(update={"seq": self._cur.fetchone()[0]})
        apply(self.state, entry)
        self.last_seq, self.dirty = entry.seq, True
        self.appended.append(entry)
        return entry


class PostgresStore:
    def __init__(self, dsn: str, clock: Clock = utcnow):
        import psycopg

        self._psycopg = psycopg
        self._dsn = dsn
        self.clock = clock

    def _connect(self):
        return self._psycopg.connect(self._dsn)

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(SCHEMA)

    @staticmethod
    def _load(cur) -> RegisterState:
        cur.execute("SELECT state FROM register")
        row = cur.fetchone()
        return RegisterState.model_validate(row[0]) if row else RegisterState()

    @contextmanager
    def transaction(self) -> Iterator[_PostgresTx]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            tx = _PostgresTx(cur, self._load(cur))
            yield tx
            if DRY_RUN.get():
                conn.rollback()
                return
            if tx.dirty:
                cur.execute(
                    "INSERT INTO register (id, seq, state) VALUES (true, %s, %s::jsonb)"
                    " ON CONFLICT (id) DO UPDATE SET seq = EXCLUDED.seq, state = EXCLUDED.state",
                    (tx.last_seq, tx.state.model_dump_json()),
                )

    def read(self, as_of: datetime | None = None) -> RegisterState:
        if as_of is not None:
            return fold(self.entries(until=as_of))
        with self._connect() as conn, conn.cursor() as cur:
            return self._load(cur)

    def entries(self, until: datetime | None = None) -> list[Entry]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT seq, id, type, payload, principal, rationale, idempotency_key,"
                " recorded_at, job_id, agent FROM ledger WHERE %s::timestamptz IS NULL OR recorded_at <= %s"
                " ORDER BY seq",
                (until, until),
            )
            return [
                Entry(
                    seq=r[0],
                    id=r[1],
                    type=r[2],
                    payload=r[3],
                    principal=r[4],
                    rationale=r[5],
                    idempotency_key=r[6],
                    recorded_at=r[7],
                    job_id=r[8],
                    agent=r[9],
                )
                for r in cur.fetchall()
            ]

    def get_trials(self, key: str) -> RiskTrials | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT data FROM trial_vectors WHERE key = %s", (key,))
            row = cur.fetchone()
            return _unpack(bytes(row[0])) if row else None

    def put_trials(self, key: str, trials: RiskTrials) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO trial_vectors (key, data) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (key, _pack(trials)),
            )

    def last_run(self, task: str) -> ScheduledRun | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT ran_at, ok, detail FROM scheduled_runs WHERE task = %s", (task,))
            row = cur.fetchone()
            return ScheduledRun(*row) if row else None

    def record_run(self, task: str, at: datetime, ok: bool, detail: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO scheduled_runs (task, ran_at, ok, detail) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (task) DO UPDATE SET ran_at = EXCLUDED.ran_at, ok = EXCLUDED.ok,"
                " detail = EXCLUDED.detail",
                (task, at, ok, detail),
            )

    def mark_feed_read(self, key: str, at: datetime) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO feed_reads (feed, read_at) VALUES (%s, %s)"
                " ON CONFLICT (feed) DO UPDATE SET read_at = EXCLUDED.read_at",
                (key, at),
            )

    def feed_reads(self) -> dict[str, datetime]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT feed, read_at FROM feed_reads")
            return dict(cur.fetchall())

    def offered(self) -> dict[str, dict]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT indicator, offer FROM offered_indicators")
            return dict(cur.fetchall())

    def put_offered(self, items: dict[str, dict]) -> None:
        if DRY_RUN.get() or not items:
            return
        from psycopg.types.json import Jsonb

        with self._connect() as conn:
            for indicator, offer in items.items():
                conn.execute(
                    "INSERT INTO offered_indicators (indicator, offer) VALUES (%s, %s)"
                    " ON CONFLICT (indicator) DO UPDATE SET offer = EXCLUDED.offer",
                    (indicator, Jsonb(json.loads(json.dumps(offer, default=str)))),
                )

    def publish(self, feed: str, lines: list[dict]) -> None:
        if DRY_RUN.get() or not lines:
            return
        from psycopg.types.json import Jsonb

        with self._connect() as conn, conn.cursor() as cur:
            # One publisher at a time, so cursors are handed out in order.
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK + 1,))
            for line in lines:
                cur.execute(
                    "INSERT INTO published_lines (feed, key, op, line) VALUES (%s, %s, %s, %s)",
                    (feed, _key_text(line["key"]), line["op"],
                     Jsonb(json.loads(json.dumps(line, default=str)))),
                )  # fmt: skip

    def published(self, feed: str, after: int, limit: int) -> list[dict]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT cursor, line FROM published_lines WHERE feed = %s AND cursor > %s"
                " ORDER BY cursor LIMIT %s",
                (feed, after, limit),
            )
            return [{"cursor": c, "feed": feed} | line for c, line in cur.fetchall()]

    def published_current(self, feed: str) -> tuple[dict[str, dict], int]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (key) key, cursor, op, line FROM published_lines"
                " WHERE feed = %s ORDER BY key, cursor DESC",
                (feed,),
            )
            current = {
                k: {"cursor": c, "feed": feed} | line
                for k, c, op, line in cur.fetchall()
                if op == "upsert"
            }
            cur.execute("SELECT coalesce(max(cursor), 0) FROM published_lines")
            return current, cur.fetchone()[0]
