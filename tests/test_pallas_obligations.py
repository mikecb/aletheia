"""Pallas's expected controls as obligations; controls that meet them; gaps
as actions and signals (DESIGN 10.8, step 2)."""

import json
from datetime import UTC, datetime

import pytest

from aletheia import connectors
from aletheia.model import AletheiaError
from tests.conftest import agent
from tests.test_nomos_catalog import catalog, system  # noqa: F401
from tests.test_nomos_feeds import (  # noqa: F401
    CONTROL,
    envelope,
    publisher,
    result,
    run,
    trailer,
)

FEED = "expected-controls"
OLD = "2026-11-20T00:00:00Z"


def expected(cursor, sys_, sub, statement="Encrypt it", exception=None, op="upsert", to=None):
    record = {
        "system_id": sys_,
        "sub_control": {"id": sub, "statement": statement, "type": "preventive",
                        "relevant_kinds": None,
                        "owner": {"email": "dana@example.test", "person": None}},
        "common_control": {"id": "cc_data_at_rest", "name": "Data at rest is protected"},
        "basis": "both",
        "effective_from": "2026-03-01",
        "provisional": False,
        "provisional_because": None,
        "exception": exception,
        "system_owner": {"email": "sam@example.test", "person": None},
        "provenance": [
            {"via": "source", "source": {"id": "src_pci", "name": "PCI DSS", "version": "4.0.1"}},
            {"via": "source", "source": {"id": "src_pci", "name": "PCI DSS", "version": "4.0.1"}},
            {"via": "document", "document": {"id": "doc_std", "kind": "standard", "version": 4}},
        ],
    }  # fmt: skip
    if to:
        record["effective_to"] = to
    line = envelope(FEED, cursor, {"system_id": sys_, "sub_control_id": sub}, record, OLD, op)
    return line | {"v": 2}


EXCEPTION = {"id": "exc_0412", "until": "2027-06-30", "instead": "Provider-managed keys",
             "granted_by": {"email": "dana@example.test", "person": None},
             "granted_on": "2026-11-20"}  # fmt: skip


def read(publisher, capsys, feed=FEED, kind=FEED, source="pallas"):  # noqa: F811
    return run(capsys, "--url", publisher.url, "--feed", feed, "--source", source, "--kind", kind)


@pytest.fixture
def pallas(company, catalog, capsys):  # noqa: F811
    catalog.snapshots[FEED] = [
        expected(1, "sys_A", "sc_enc"),
        expected(2, "sys_A", "sc_keys", "Rotate keys", exception=EXCEPTION),
        expected(3, "sys_B", "sc_log", "Log access"),
        {"feed": FEED, "v": 2, "trailer": True, "cursor": "3", "count": 3, "more": False},
    ]
    catalog.changes[FEED] = []
    out = read(catalog, capsys)
    assert out["changed"] == ["sys_A/sc_enc", "sys_A/sc_keys", "sys_B/sc_log"]
    assert out["signals"] == ["obligations:sys_A/sc_keys:excepted:exc_0412"]
    return catalog


def test_the_connector_reads_pallas_schema_2():
    lines = [json.dumps(expected(1, "sys_A", "sc_enc")),
             json.dumps(expected(2, "sys_A", "sc_old", op="retire", to="2026-12-01"))]  # fmt: skip
    (a, b), cursor = connectors.pallas_expected_controls(lines)
    assert cursor == "2"
    assert a["frameworks"] == ["PCI DSS 4.0.1"]  # once, and only outside sources
    assert a["owner"] == {"email": "dana@example.test", "person": None}
    assert a["status"] == "active" and a["statement"] == "Encrypt it"
    assert b["status"] == "retired" and b["retired_at"] == "2026-12-01T00:00:00+00:00"
    with pytest.raises(AletheiaError, match="schema version 2"):
        connectors.pallas_expected_controls([json.dumps(expected(1, "s", "c") | {"v": 1})])
    with pytest.raises(AletheiaError, match="needs a system_id and a sub_control_id"):
        bad = envelope(FEED, 1, {"system_id": "s"}, {}, OLD) | {"v": 2}
        connectors.pallas_expected_controls([json.dumps(bad)])


def test_obligations_are_listed_with_their_state(company, pallas, capsys):
    s = company.service
    listed = s.list_obligations(agent("dee"))
    assert listed["total"] == 3 and listed["feed"]["feed"] == "pallas/expected-controls"
    keys = listed["obligations"][1]
    assert keys["sub_control"] == "sc_keys" and keys["gaps"] == ["excepted"]
    assert keys["system_name"] == "Payments" and keys["frameworks"] == ["PCI DSS 4.0.1"]
    assert keys["met"] is False and keys["met_by"] == []
    only_b = s.list_obligations(agent("dee"), system_id="sys_B")["obligations"]
    assert [o["sub_control"] for o in only_b] == ["sc_log"]

    # Read again: nothing changed, no signal twice.
    entries = len(company.store.entries())
    pallas.changes[FEED] = [expected(4, "sys_A", "sc_enc")]
    out = read(pallas, capsys)
    assert out["changed"] == [] and out["signals"] == []
    assert len(company.store.entries()) == entries + 1  # the cursor only

    # Pallas closes one: it leaves the list.
    pallas.changes[FEED] = [expected(5, "sys_B", "sc_log", op="retire", to="2026-12-01")]
    assert read(pallas, capsys)["retired"] == ["sys_B/sc_log"]
    assert s.list_obligations(agent("dee"))["total"] == 2


def meet(company, key, meets, risk="outage", who="pat", **more):
    s = company.service
    out = s.record_control(
        agent(who), company.risks[risk], "it meets it", key,
        control=CONTROL | {"meets": meets, "in_place_since": "2026-01-01"} | more,
    )  # fmt: skip
    s.decide_proposal(agent(who), out["proposal_id"], "accept", "ok", f"{key}-ok")
    return [c for c in s.get_risk(agent(who), company.risks[risk])["controls"]][-1]


def test_gaps_are_actions_for_whoever_can_close_them(company, pallas):
    s = company.service

    def unmet(who):
        return {
            a["system"]: [o["sub_control"] for o in a["obligations"]]
            for a in s.list_my_actions(agent(who))["actions"]
            if a["type"] == "meet_obligations"
        }

    # No risk names either system yet: the risk function sees both.
    assert unmet("rita") == {"sys_A": ["sc_enc", "sc_keys"], "sys_B": ["sc_log"]}
    assert unmet("pat") == {}

    # Pat's risk names sys_A: now it is Pat's.
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "runs there", "sys", changes={"systems": ["sys_A"]}
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "sys-ok")
    assert unmet("pat") == {"sys_A": ["sc_enc", "sc_keys"]}
    assert unmet("rita") == {"sys_B": ["sc_log"]}
    assert unmet("dee") == {}

    c = meet(company, "m1", [{"system": "sys_A", "sub_control": "sc_enc"}])
    assert c["meets"][0]["frameworks"] == ["PCI DSS 4.0.1"]
    assert c["meets"][0]["untrusted_statement"] == "Encrypt it"
    assert unmet("pat") == {"sys_A": ["sc_keys"]}
    (enc,) = s.list_obligations(agent("pat"), system_id="sys_A", unmet_only=False)["obligations"][
        :1
    ]
    assert enc["met"] and enc["met_by"][0]["control_id"] == c["control_id"]
    assert s.list_obligations(agent("dee"), system_id="sys_A")["obligations"][0]["met_by"] == []
    assert [o["sub_control"] for o in s.list_obligations(agent("pat"), unmet_only=True)[
        "obligations"]] == ["sc_keys", "sc_log"]  # fmt: skip


def test_results_for_an_obligation_are_tests_of_the_controls_meeting_it(company, pallas, capsys):
    s, clock = company.service, company.store.clock
    c = meet(company, "m1", [{"system": "sys_A", "sub_control": "sc_enc"}])
    pallas.snapshots["control-results"] = [
        result(3, "sys_A", "sc_enc", "conforms", OLD),
        result(4, "sys_A", "sc_keys", "unbound", OLD),
        trailer("control-results", 4, 2),
    ]
    pallas.changes["control-results"] = [
        result(5, "sys_A", "sc_enc", "deviates", "2026-12-09T10:00:00Z"),
    ]
    first = read(pallas, capsys, "control-results", "control-results", "nomos")
    assert first["signals"] == [f"obligations:sys_A/sc_keys:missing:{OLD[:-1]}+00:00"]
    assert first["unmatched"] == 1  # sc_keys: nothing meets it

    clock.now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    second = read(pallas, capsys, "control-results", "control-results", "nomos")
    assert second["weeks_counted"] == ["2026-11-30"]
    assert [(t["control_id"], t["tests"], t["failures"]) for t in second["tests_recorded"]] == [
        (c["control_id"], 1, 0)
    ]
    assert second["signals"] == ["obligations:sys_A/sc_enc:deviating:2026-12-09T10:00:00+00:00"]
    signal = next(x for x in company.store.read().signals.values() if x.id == second["signals"][0])
    assert signal.kind == "obligation" and f"Met by: {c['control_id']}" in signal.body
    assert s.list_obligations(agent("pat"))["obligations"][0]["gaps"] == ["deviating"]


@pytest.mark.parametrize(
    "meets, needle",
    [
        ([{"system": "sys_A", "sub_control": "sc_nope"}], "sys_A/sc_nope is not an obligation"),
        ([{"system": "sys_A", "sub_control": "sc_enc"}] * 2, "names an obligation twice"),
        ([{"system": "sys_A"}], "meets is a list of"),
        ("sys_A/sc_enc", "meets is a list of"),
    ],
)
def test_a_control_meets_only_what_pallas_expects(company, pallas, meets, needle):
    with pytest.raises(AletheiaError, match=needle):
        company.service.record_control(
            agent("pat"), company.risks["outage"], "x", "bad", control=CONTROL | {"meets": meets}
        )


def test_nothing_can_be_met_before_pallas_is_read(company):
    with pytest.raises(AletheiaError, match="no expected controls have been read yet"):
        company.service.record_control(
            agent("pat"), company.risks["outage"], "x", "early",
            control=CONTROL | {"meets": [{"system": "sys_A", "sub_control": "sc_enc"}]},
        )  # fmt: skip
