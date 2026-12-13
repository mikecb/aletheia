from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from aletheia.model import Principal
from aletheia.service import Service
from aletheia.store import MemoryStore, PostgresStore

TEST_DSN = os.environ.get(
    "ALETHEIA_TEST_DATABASE_URL", "postgresql://aletheia:aletheia@localhost/aletheia_test"
)


class Clock:
    """A clock that moves one minute forward each time it is read."""

    def __init__(self):
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now


def _postgres(clock):
    import psycopg

    try:
        with psycopg.connect(TEST_DSN, connect_timeout=3) as conn:
            conn.execute(
                "DROP TABLE IF EXISTS ledger, register, trial_vectors, scheduled_runs, feed_reads, offered_indicators, "
                "published_lines"
            )
    except psycopg.OperationalError as e:
        if os.environ.get("ALETHEIA_REQUIRE_POSTGRES"):
            raise
        pytest.skip(f"no test database at {TEST_DSN}: {e}")
    store = PostgresStore(TEST_DSN, clock)
    store.init_schema()
    return store


@pytest.fixture(autouse=True)
def repeatable_ids(monkeypatch):
    """Ids seed each risk's random stream, so fixed ids make every simulated
    number in a test the same on every run and on both stores."""
    import itertools

    from aletheia import svcbase

    counter = itertools.count(1)
    monkeypatch.setattr(svcbase, "_new", lambda prefix: f"{prefix}_{next(counter):010d}")


@pytest.fixture(params=["memory", "postgres"])
def store(request):
    clock = Clock()
    return MemoryStore(clock) if request.param == "memory" else _postgres(clock)


@pytest.fixture
def pg_store():
    return _postgres(Clock())


def agent(who: str) -> Principal:
    return Principal(id=who)


def person(who: str) -> Principal:
    return Principal(id=who, human=True)


FREQ = {"low": 0.1, "high": 2.0}
MAG = {"low": 20_000, "high": 600_000}


def add_risk(service: Service, owner: str, scope_id: str, title: str, **overrides) -> str:
    """Propose a risk as the owner's agent and accept it."""
    spec = {
        "scope_id": scope_id,
        "title": title,
        "origin": "endogenous",
        "arises_from": "a test condition",
        "frequency": FREQ,
        "magnitude": MAG,
    } | overrides
    if spec.get("harm_class"):
        spec.pop("magnitude", None)
    prop = service.propose_risk(agent(owner), spec, "test", f"propose:{title}")
    done = service.decide_proposal(
        agent(owner), prop["proposal_id"], "accept", "test", f"accept:{title}"
    )
    return done["risk_id"]


def add_scope(service: Service, parent_owner: str, parent_id: str, name: str, owner: str) -> str:
    draft = service.draft_scope_change(
        agent(parent_owner),
        "add",
        "test",
        f"scope:{name}",
        parent_id=parent_id,
        name=name,
        owner=owner,
    )
    done = service.commit_draft(person(parent_owner), draft["draft_id"])
    return done["scopes"][0]["id"]


@pytest.fixture
def company(store):
    """Acme: ceo owns the company; pat owns Platform; dee owns Data."""
    service = Service(store)
    root = service.bootstrap(person("ceo"), "Acme", "ceo", {"trials": 2000})["scope_id"]
    service.grant_role(person("ceo"), "rita", "risk_function")
    service.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "probability": 0.15},
        "test",
        "drv",
    )
    platform = add_scope(service, "ceo", root, "Platform", "pat")
    data = add_scope(service, "ceo", root, "Data", "dee")
    risks = {
        "outage": add_risk(service, "pat", platform, "Regional outage"),
        "supplier": add_risk(
            service,
            "pat",
            platform,
            "Supplier compromise",
            origin="exogenous",
            arises_from=None,
            drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 3.0}],
        ),
        "leak": add_risk(service, "dee", data, "Data leak"),
    }
    return type(
        "Company",
        (),
        {
            "service": service,
            "root": root,
            "platform": platform,
            "data": data,
            "risks": risks,
            "store": store,
        },
    )
