"""Reading Nomos's catalog, and risks and controls that name its systems
(DESIGN 10.8, step 1)."""

import json

import pytest

from aletheia import connectors, schedule
from aletheia.model import AletheiaError
from tests.conftest import agent, person
from tests.test_nomos_feeds import CONTROL, envelope, publisher, run, trailer  # noqa: F401

FEED = "catalog"
ARGS = ["--feed", FEED, "--source", "nomos", "--kind", "catalog"]


def system(
    cursor, key, name, tier="tier_1", status="active", op="upsert", retired_at=None, since=None
):
    record = {
        "name": name,
        "status": status,
        "confirmed_at": "2026-11-01T00:00:00Z",
        "retired_at": retired_at,
        "owner": {"person": "per_0002", "item": "person:olu", "class": "Person",
                  "email": "olu@example.test"},
        "attributes": {
            "criticality": {"value": tier, "basis": "asserted"} | ({"since": since} if since else {})
            if tier else
            {"value": None, "basis": "absent"},
            "data_kinds": {"value": ["cardholder"], "basis": "asserted"},
        },
        "composition": [],
        "operator_evidence": [],
    }  # fmt: skip
    return envelope(FEED, cursor, {"system": key}, record, "2026-12-01T00:00:00Z", op)


def read(publisher, capsys):  # noqa: F811
    return run(capsys, "--url", publisher.url, *ARGS)


@pytest.fixture
def catalog(company, publisher, capsys):  # noqa: F811
    publisher.snapshots[FEED] = [
        system(1, "sys_A", "Payments"),
        system(2, "sys_B", "Ledger", tier="tier_2"),
        system(3, "sys_C", "Old billing", status="retired", retired_at="2026-10-01T00:00:00Z"),
        trailer(FEED, 3, 3),
    ]
    publisher.changes[FEED] = []
    out = read(publisher, capsys)
    assert out["read"] == "snapshot"
    assert out["changed"] == ["sys_A", "sys_B", "sys_C"] and out["retired"] == ["sys_C"]
    return publisher


def test_the_connector_keeps_what_a_risk_needs():
    lines = [
        json.dumps(system(1, "sys_A", "Payments")),
        json.dumps(system(2, "sys_B", "Ledger", tier=None)),
        json.dumps(system(3, "sys_C", "Gone", op="retire")),
        json.dumps(trailer(FEED, 3, 3)),
    ]
    rows, cursor = connectors.nomos_catalog(lines)
    assert cursor == "3"
    a, b, c = rows
    assert a == {
        "id": "sys_A",
        "name": "Payments",
        "owner": {"person": "per_0002", "item": "person:olu", "class": "Person",
                  "email": "olu@example.test"},
        "tier": "tier_1",
        "tier_since": None,
        "status": "active",
        "retired_at": None,
    }  # fmt: skip
    assert b["tier"] is None  # absent is not a tier
    assert c["status"] == "retired" and c["retired_at"] == "2026-12-01T00:00:00+00:00"
    with pytest.raises(AletheiaError, match="needs a system"):
        connectors.nomos_catalog([json.dumps(envelope(FEED, 1, {}, {}, "2026-12-01T00:00:00Z"))])


def test_reading_the_catalog_again_records_only_changes(company, catalog, capsys):
    s = company.service
    names = {x["system_id"]: x for x in s.list_systems(agent("pat"))["systems"]}
    assert sorted(names) == ["sys_A", "sys_B"]  # the retired one only when asked
    assert names["sys_A"] == {
        "system_id": "sys_A",
        "name": "Payments",
        "tier": "tier_1",
        "owner": "per_0002",
        "retired": False,
        "owner_email": "olu@example.test",
        "risks": [],
        "controls": [],
        "tier_meaning": None,
        "hour_down_costs": None,
        "tier_evidence": None,
        "third_parties": None,
    }
    every = s.list_systems(agent("pat"), include_retired=True)
    assert [x["system_id"] for x in every["systems"]] == ["sys_B", "sys_C", "sys_A"]
    assert every["catalog"]["feed"] == "nomos/catalog" and not every["catalog"]["stale"]

    entries = len(company.store.entries())
    catalog.changes[FEED] = [
        system(4, "sys_A", "Payments"),  # read again, unchanged
        system(5, "sys_B", "Ledger", tier="tier_1"),
        trailer(FEED, 5, 2),
    ]
    out = read(catalog, capsys)
    assert out["read"] == "changes" and out["changed"] == ["sys_B"] and out["cursor"] == "5"
    assert len(company.store.entries()) == entries + 2  # the change and the cursor
    tiers = {x["system_id"]: x["tier"] for x in s.list_systems(agent("pat"))["systems"]}
    assert tiers == {"sys_A": "tier_1", "sys_B": "tier_1"}


def test_a_risk_names_the_systems_it_bears_on(company, catalog, capsys):
    s = company.service
    rid = company.risks["outage"]
    out = s.propose_risk_change(
        agent("pat"), rid, "it runs on both", "sys", changes={"systems": ["sys_A", "sys_B"]}
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "yes", "sys-ok")
    risk = s.get_risk(agent("pat"), rid)
    assert [x["system_id"] for x in risk["systems"]] == ["sys_A", "sys_B"]
    assert risk["systems"][0]["name"] == "Payments"
    scope = company.platform
    listed = s.list_risks(agent("pat"), scope, system_id="sys_A")["risks"]
    assert [r["risk_id"] for r in listed] == [rid] and listed[0]["systems"] == ["sys_A", "sys_B"]
    assert s.list_risks(agent("pat"), scope, system_id="sys_X")["risks"] == []

    # Others see the system, and only the risks they can see.
    (a,) = [x for x in s.list_systems(agent("dee"))["systems"] if x["system_id"] == "sys_A"]
    assert a["risks"] == []
    (a,) = [x for x in s.list_systems(agent("pat"))["systems"] if x["system_id"] == "sys_A"]
    assert a["risks"] == [rid]

    # Nomos retires one: it stays named, shown retired, and other changes still go through.
    catalog.changes[FEED] = [
        system(6, "sys_B", "Ledger", status="retired", retired_at="2026-12-05T00:00:00Z"),
        trailer(FEED, 6, 1),
    ]
    assert read(catalog, capsys)["retired"] == ["sys_B"]
    risk = s.get_risk(agent("pat"), rid)
    assert [(x["system_id"], x["retired"]) for x in risk["systems"]] == [
        ("sys_A", False),
        ("sys_B", True),
    ]
    out = s.propose_risk_change(
        agent("pat"), rid, "clearer", "title", changes={"title": "Regional outage (EU)"}
    )
    assert out["outcome"] == "proposed"


@pytest.mark.parametrize(
    "systems, needle",
    [
        (["sys_X"], "'sys_X' is not a system in Nomos's catalog"),
        (["sys_C"], r"sys_C \(Old billing\) is retired in Nomos"),
        (["sys_A", "sys_A"], "names a system twice"),
        ("sys_A", "systems: Input should be a valid list"),
    ],
)
def test_a_system_must_be_in_the_catalog(company, catalog, systems, needle):
    s = company.service
    with pytest.raises(AletheiaError, match=needle):
        s.propose_risk_change(
            agent("pat"), company.risks["outage"], "x", "bad", changes={"systems": systems}
        )


def test_no_system_can_be_named_before_the_catalog_is_read(company):
    with pytest.raises(AletheiaError, match="no catalog has been read yet"):
        company.service.propose_risk_change(
            agent("pat"), company.risks["outage"], "x", "early", changes={"systems": ["sys_A"]}
        )


def test_a_control_names_the_systems_it_protects(company, catalog):
    s = company.service
    rid = company.risks["outage"]
    out = s.record_control(
        agent("pat"), rid, "protects payments", "c1",
        control=CONTROL | {"systems": ["sys_A"], "in_place_since": "2026-01-01"},
    )  # fmt: skip
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "c1-ok")
    (c,) = s.get_risk(agent("pat"), rid)["controls"]
    assert [x["system_id"] for x in c["systems"]] == ["sys_A"]
    (a,) = [x for x in s.list_systems(agent("pat"))["systems"] if x["system_id"] == "sys_A"]
    assert a["controls"] == [c["control_id"]]

    # A change to anything else keeps the systems.
    out = s.record_control(
        agent("pat"), rid, "renamed", "c2", control_id=c["control_id"], control={"name": "Enc"}
    )
    s.decide_proposal(person("pat"), out["proposal_id"], "accept", "ok", "c2-ok")
    (c,) = s.get_risk(agent("pat"), rid)["controls"]
    assert c["name"] == "Enc" and [x["system_id"] for x in c["systems"]] == ["sys_A"]

    with pytest.raises(AletheiaError, match="is retired in Nomos"):
        s.record_control(agent("pat"), rid, "x", "c3", control=CONTROL | {"systems": ["sys_C"]})


def test_the_worker_reads_the_catalog():
    (task,) = [t for t in schedule.load(None) if t.name == "nomos-catalog"]
    assert "catalog" in task.run
