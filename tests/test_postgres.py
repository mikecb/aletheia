"""What only the real database can show."""

import numpy as np
import psycopg
import pytest

from aletheia.model import AletheiaError
from aletheia.service import Service
from aletheia.simulation import RiskTrials
from tests.conftest import TEST_DSN, add_risk, agent, person


@pytest.fixture
def service(pg_store):
    s = Service(pg_store)
    root = s.bootstrap(person("ceo"), "Acme", "ceo", {"trials": 1000})["scope_id"]
    add_risk(s, "ceo", root, "Outage")
    return s


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger SET principal = 'someone else'",
        "DELETE FROM ledger",
        "TRUNCATE ledger",
    ],
)
def test_the_ledger_cannot_be_rewritten(service, statement):
    with psycopg.connect(TEST_DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(statement)
    assert service.verify()["consistent"]


def test_a_failed_call_leaves_no_trace(service, pg_store):
    before = len(pg_store.entries())
    with pytest.raises(AletheiaError):
        service.propose_risk(agent("ceo"), {"scope_id": "nowhere"}, "r", "k")
    with pytest.raises(AletheiaError):
        service.decide_proposal(agent("ceo"), "prop_missing", "accept", "r", "k2")
    assert len(pg_store.entries()) == before and service.verify()["consistent"]


def test_the_register_can_be_rebuilt_from_the_ledger_alone(service, pg_store):
    live = pg_store.read()
    with psycopg.connect(TEST_DSN) as conn:
        conn.execute("DELETE FROM register")
    assert pg_store.read().scopes == {}
    from aletheia.state import fold

    assert fold(pg_store.entries()) == live


def test_a_second_process_sees_the_same_register(service, pg_store):
    from aletheia.store import PostgresStore

    other = Service(PostgresStore(TEST_DSN))
    assert other.get_scope(agent("ceo")) == service.get_scope(agent("ceo"))


def test_trial_vectors_survive_storage_exactly(pg_store):
    rng = np.random.default_rng(1)
    priced = RiskTrials(
        events=rng.integers(0, 5, 1000).astype(np.int32), loss=rng.random(1000) * 1e6
    )
    counted = RiskTrials(events=rng.integers(0, 2, 1000).astype(np.int32), loss=None)
    pg_store.put_trials("a", priced)
    pg_store.put_trials("b", counted)
    got = pg_store.get_trials("a")
    assert np.array_equal(got.events, priced.events) and np.array_equal(got.loss, priced.loss)
    assert pg_store.get_trials("b").loss is None
    assert pg_store.get_trials("missing") is None


def test_simulation_results_are_reused(service, pg_store):
    service.get_scope(agent("ceo"))
    with psycopg.connect(TEST_DSN) as conn:
        first = conn.execute("SELECT count(*) FROM trial_vectors").fetchone()[0]
    service.get_scope(agent("ceo"))
    service.what_if(
        agent("ceo"),
        service.whoami(agent("ceo"))["company_scope_id"],
        [
            {
                "type": "add_risk",
                "risk": {
                    "scope_id": service.whoami(agent("ceo"))["company_scope_id"],
                    "title": "h",
                    "origin": "endogenous",
                    "arises_from": "x",
                    "frequency": {"low": 1, "high": 2},
                    "magnitude": {"low": 10, "high": 20},
                },
            }
        ],
    )
    with psycopg.connect(TEST_DSN) as conn:
        assert conn.execute("SELECT count(*) FROM trial_vectors").fetchone()[0] == first == 1
