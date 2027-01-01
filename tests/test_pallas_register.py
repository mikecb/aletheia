"""Pallas's criticality tiers and third parties, and sanctions screening of
the register (DESIGN 10.8, step 3)."""

import json

import pytest

from aletheia import cli, connectors
from aletheia.model import AletheiaError
from tests.conftest import agent
from tests.test_nomos_catalog import catalog, system  # noqa: F401
from tests.test_nomos_feeds import envelope, publisher, run  # noqa: F401

AT = "2026-12-01T00:00:00Z"


def line(feed, cursor, key, record, op="upsert"):
    return envelope(feed, cursor, key, record, AT, op) | {"v": 2}


def end(feed, cursor, count):
    return {"feed": feed, "v": 2, "trailer": True, "cursor": str(cursor), "count": count,
            "more": False}  # fmt: skip


def tier(cursor, name, rank, definition, version=1):
    record = {"tier": name, "rank": rank, "definition": definition,
              "rules": ["A system takes the highest tier any one line puts it in."],
              "version": version, "effective_from": "2026-12-02"}  # fmt: skip
    return line("criticality-tiers", cursor, {"tier": name}, record)


def party(cursor, pid, name, systems=(), ended=False, parent=None):
    record = {"third_party": pid, "name": name, "parent": parent, "jurisdictions": ["GB"],
              "data_kinds": ["cardholder"], "services": ["card processing"],
              "contract": {"reference": "MSA-1", "start": "2024-03-01", "end": "2027-02-28"},
              "other_facts": {}, "systems": [{"system_id": s, "service": "card processing"}
                                             for s in systems], "ended": ended}  # fmt: skip
    return line("third-parties", cursor, {"third_party": pid}, record)


def read(publisher, capsys, feed):  # noqa: F811
    return run(capsys, "--url", publisher.url, "--feed", feed, "--source", "pallas",
               "--kind", feed)  # fmt: skip


@pytest.fixture
def register(company, catalog, capsys):  # noqa: F811
    catalog.snapshots["criticality-tiers"] = [
        tier(1, "tier_1", 1, "Its failure stops the company serving customers."),
        tier(2, "tier_2", 2, "Its failure hurts."),
        tier(3, "tier_3", 3, "Its failure is an inconvenience."),
        end("criticality-tiers", 3, 3),
    ]
    catalog.snapshots["third-parties"] = [
        party(4, "ent_acme", "Acme Payments Ltd", ["sys_A"]),
        party(5, "ent_old", "Old Vendor Inc", ["sys_B"], ended=True),
        end("third-parties", 5, 2),
    ]
    assert read(catalog, capsys, "criticality-tiers")["changed"] == ["tier_1", "tier_2", "tier_3"]
    out = read(catalog, capsys, "third-parties")
    assert out["changed"] == ["ent_acme", "ent_old"] and out["ended"] == ["ent_old"]
    return catalog


def test_the_connectors_read_pallas_schema_2():
    rows, cursor = connectors.pallas_tiers([json.dumps(tier(1, "tier_1", 1, "Stops us"))])
    assert cursor == "1" and rows[0]["definition"] == "Stops us" and rows[0]["version"] == 1
    with pytest.raises(AletheiaError, match="needs a tier"):
        connectors.pallas_tiers([json.dumps(tier(1, "tier_9", 1, "x"))])
    (acme,), _ = connectors.pallas_third_parties(
        [json.dumps(party(1, "ent_acme", "Acme", ["sys_A"]))]
    )
    assert acme["systems"] == [{"system_id": "sys_A", "service": "card processing"}]
    assert acme["contract"]["end"] == "2027-02-28" and acme["ended"] is False
    with pytest.raises(AletheiaError, match="needs a third_party and a name"):
        connectors.pallas_third_parties([json.dumps(line("third-parties", 1, {}, {}))])


def test_a_system_shows_its_tier_and_third_parties(company, register, capsys):
    s = company.service
    systems = {x["system_id"]: x for x in s.list_systems(agent("pat"))["systems"]}
    a, b = systems["sys_A"], systems["sys_B"]
    assert a["tier_meaning"] == {
        "untrusted_definition": "Its failure stops the company serving customers.",
        "version": 1,
    }
    assert a["third_parties"] == [
        {"third_party": "ent_acme", "name": "Acme Payments Ltd", "service": "card processing"}
    ]
    assert b["tier_meaning"]["version"] == 1
    assert b["third_parties"] is None  # its only supplier ended: unknown, not none

    entries = len(company.store.entries())
    register.changes["third-parties"] = [
        party(6, "ent_acme", "Acme Payments Ltd", ["sys_A"]),
        end("third-parties", 6, 1),
    ]
    assert read(register, capsys, "third-parties")["changed"] == []
    assert len(company.store.entries()) == entries + 1  # the cursor only


SDN = (
    '36,"ACME PAYMENTS LIMITED","entity","SDGT",-0-,-0-,-0-,-0-,-0-,-0-,-0-,"Listed."\n'
    '37,"SOMEONE ELSE","entity","SDGT",-0-,-0-,-0-,-0-,-0-,-0-,-0-,-0-\n'
)


def screen(capsys, monkeypatch, company, tmp_path, *more):
    monkeypatch.setattr(cli, "_service", lambda: (company.service, company.store))
    sdn, alt = tmp_path / "sdn.csv", tmp_path / "alt.csv"
    sdn.write_text(SDN)
    alt.write_text("")
    cli.main(["ingest", "sanctions", "--sdn", str(sdn), "--alt", str(alt), *more])
    return json.loads(capsys.readouterr().out)


def test_sanctions_screens_the_register(company, register, capsys, monkeypatch, tmp_path):
    out = screen(capsys, monkeypatch, company, tmp_path)
    assert out["screened"] == 1 and out["new"] == 1  # the ended one is not screened
    (signal,) = [x for x in company.store.read().signals.values() if x.kind == "sanctions"]
    assert signal.id == "ofac-sdn:36:ent_acme"
    assert "sys_A (Payments): card processing" in signal.body
    assert screen(capsys, monkeypatch, company, tmp_path)["new"] == 0


def test_without_a_register_or_a_csv_nothing_is_downloaded(company, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_service", lambda: (company.service, company.store))
    monkeypatch.setattr(connectors, "fetch_text", lambda *a, **k: pytest.fail("downloaded"))
    cli.main(["ingest", "sanctions"])
    out = json.loads(capsys.readouterr().out)
    assert out["screened"] == 0 and "no third parties" in out["note"]
