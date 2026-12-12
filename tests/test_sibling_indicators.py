"""Indicators from the siblings (DESIGN 10.9): Nomos's and Horae's readings,
what is on offer, readings held while the feed is read, and signals an
indicator already counts."""

import json
from datetime import timedelta

import pytest

from aletheia.model import AletheiaError
from tests.conftest import agent, person
from tests.test_conditions import STAFFING
from tests.test_horae_feeds import line as anomaly
from tests.test_nomos_catalog import ARGS as CATALOG_ARGS
from tests.test_nomos_catalog import FEED as CATALOG
from tests.test_nomos_catalog import system
from tests.test_nomos_feeds import finding, publisher, run, trailer  # noqa: F401

HIGH = {"feed": "findings", "state": ["open", "acknowledged", "remediating"],
        "severity": ["high", "critical"], "older_than_days": None}  # fmt: skip
BACKLOG = {
    "id": "ind_backlog",
    "name": "High findings open on tier 1",
    "condition_id": "cond_staffing",
    "source_ref": "nomos:tier_1:findings.open_high",
    "thresholds": [3, 10],
    "unit": "count",
    "cadence_days": 7,
}


def reading(cursor, where, measure, value, at="2026-12-01T00:00:00Z", op="upsert", **counts):
    ident = f"nomos:{where}:{measure}"
    record = {
        "indicator": ident,
        "name": f"{measure}, {where}",
        "value": value,
        "unit": "count",
        "at": at,
        "ref": None,
        "where": where,
        "counts": HIGH | {"system": None, "tier": None} | counts,
    }
    return {"feed": "readings", "v": 1, "cursor": str(cursor), "op": op, "recorded_at": at,
            "effective_at": at, "key": {"indicator": ident}, "record": record}  # fmt: skip


def read(publisher, capsys, company, feed="readings", kind="readings", source="nomos"):  # noqa: F811
    return run(capsys, "--url", publisher.url, "--feed", feed, "--source", source,
               "--kind", kind, "--scope", company.platform)  # fmt: skip


def setup(company):
    s = company.service
    s.set_condition(person("rita"), STAFFING | {"scope_id": company.platform}, "t", "cond")


def test_nomos_readings_are_offered_until_registered_then_set_a_band(
    company,
    publisher,  # noqa: F811
    capsys,
):
    setup(company)
    s = company.service
    publisher.snapshots["readings"] = [
        reading(5, "all", "findings.open_high", 4),
        reading(6, "tier_1", "findings.open_high", 2, tier="tier_1"),
        trailer("readings", 6, 2),
    ]
    publisher.changes["readings"] = []
    out = read(publisher, capsys, company)
    assert out["recorded"] == 0 and len(out["unregistered"]) == 2

    # What is on offer is listed, with what it counts and its range.
    offered = {o["source_ref"]: o for o in s.list_offered_indicators(agent("pat"))["offered"]}
    tier = offered["nomos:tier_1:findings.open_high"]
    assert tier["source"] == "nomos" and tier["unit"] == "count" and tier["last_value"] == 2
    assert tier["counts"]["tier"] == "tier_1" and tier["low_90d"] == tier["high_90d"] == 2
    only = s.list_offered_indicators(agent("pat"), match="nomos:all:*")["offered"]
    assert [o["source_ref"] for o in only] == ["nomos:all:findings.open_high"]

    # A day on, a higher value widens the range.
    company.store.clock.now += timedelta(days=1)
    publisher.changes["readings"] = [
        reading(9, "tier_1", "findings.open_high", 5, at="2026-12-02T00:00:00Z", tier="tier_1")
    ]
    read(publisher, capsys, company)
    tier = {o["source_ref"]: o for o in s.list_offered_indicators(agent("pat"))["offered"]}[
        "nomos:tier_1:findings.open_high"
    ]
    assert (tier["low_90d"], tier["high_90d"], tier["days_seen_90d"]) == (2, 5, 2)

    # Registered, it leaves the offer and its next reading sets the band.
    s.set_indicator(person("rita"), BACKLOG, "t", "ind")
    assert "nomos:tier_1:findings.open_high" not in {
        o["source_ref"] for o in s.list_offered_indicators(agent("pat"))["offered"]
    }
    publisher.changes["readings"] = [
        reading(12, "tier_1", "findings.open_high", 11, at="2026-12-02T06:00:00Z", tier="tier_1")
    ]
    out = read(publisher, capsys, company)
    assert out["recorded"] == 1 and out["moved"][0]["to"] == "critical"
    ind = s.store.read().indicators["ind_backlog"]
    assert ind.last_counts["tier"] == "tier_1" and ind.last_feed == "nomos"
    assert s.verify()["consistent"]


def test_an_unchanged_reading_holds_while_its_feed_is_read(company, publisher, capsys):  # noqa: F811
    setup(company)
    s = company.service
    s.set_indicator(person("rita"), BACKLOG, "t", "ind")
    publisher.snapshots["readings"] = [
        reading(6, "tier_1", "findings.open_high", 5, at=company.store.clock.now.isoformat(),
                tier="tier_1"),
        trailer("readings", 6, 1),
    ]  # fmt: skip
    publisher.changes["readings"] = []
    read(publisher, capsys, company)

    # Three weeks with nothing new, the feed read every day: still measured.
    for _ in range(21):
        company.store.clock.now += timedelta(days=1)
        read(publisher, capsys, company)
        s.tick()
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["measured"] is True and c["stale"] is False and c["band"] == "stretched"

    # The feed stops being read: the reading runs out twice its cadence after
    # the last read, not after its own time.
    company.store.clock.now += timedelta(days=15)
    s.tick()
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["measured"] is False
    cond = s.store.read().conditions["cond_staffing"]
    assert cond.history[-1].band is None
    assert cond.history[-1].at.date() == (company.store.clock.now - timedelta(days=1)).date()
    assert s.verify()["consistent"]


def test_a_retired_reading_is_no_longer_held(company, publisher, capsys):  # noqa: F811
    setup(company)
    s = company.service
    s.set_indicator(person("rita"), BACKLOG, "t", "ind")
    at = company.store.clock.now.isoformat()
    publisher.snapshots["readings"] = [
        reading(6, "tier_1", "findings.open_high", 5, at=at, tier="tier_1"),
        trailer("readings", 6, 1),
    ]
    publisher.changes["readings"] = [
        reading(8, "tier_1", "findings.open_high", 5, at=at, op="retire", tier="tier_1")
    ]
    read(publisher, capsys, company)
    out = read(publisher, capsys, company)
    assert out["released"] == ["ind_backlog"]
    assert s.store.read().indicators["ind_backlog"].last_feed is None
    publisher.changes["readings"] = []
    for _ in range(15):
        company.store.clock.now += timedelta(days=1)
        read(publisher, capsys, company)
    s.tick()
    assert s.list_conditions(agent("pat"))["conditions"][0]["measured"] is False
    assert s.verify()["consistent"]


def test_a_finding_an_indicator_counts_is_not_weighed_again(company, publisher, capsys):  # noqa: F811
    setup(company)
    s = company.service
    publisher.snapshots[CATALOG] = [
        system(1, "sys_01JE6Z3K8Q", "Payments"),
        system(2, "sys_B", "Ledger", tier="tier_2"),
        trailer(CATALOG, 2, 2),
    ]
    publisher.changes[CATALOG] = []
    run(capsys, "--url", publisher.url, *CATALOG_ARGS)
    s.set_indicator(person("rita"), BACKLOG, "t", "ind")
    publisher.snapshots["readings"] = [
        reading(6, "tier_1", "findings.open_high", 1, tier="tier_1"),
        trailer("readings", 6, 1),
    ]
    publisher.changes["readings"] = []
    read(publisher, capsys, company)

    # A high finding on the tier 1 system is counted; a low one is not.
    publisher.snapshots["findings"] = [
        finding(7, "fnd_HIGH", "open"),
        finding(8, "fnd_LOW", "open", effective="low"),
        trailer("findings", 8, 2),
    ]
    publisher.changes["findings"] = [finding(9, "fnd_HIGH", "resolved", op="retire")]
    read(publisher, capsys, company, feed="findings", kind="findings")
    read(publisher, capsys, company, feed="findings", kind="findings")
    signals = s.store.read().signals
    for sid in ("nomos:fnd_HIGH:open", "nomos:fnd_HIGH:resolved"):
        assert signals[sid].counted_by == ["ind_backlog"], sid
        assert "Counted by indicator ind_backlog" in signals[sid].body
    assert signals["nomos:fnd_LOW:open"].counted_by == []
    assert "Counted by" not in signals["nomos:fnd_LOW:open"].body
    assert s.verify()["consistent"]


def test_an_anomaly_an_indicator_counts_is_not_weighed_again(company, publisher, capsys):  # noqa: F811
    setup(company)
    s = company.service
    s.set_indicator(
        person("rita"),
        BACKLOG | {"source_ref": "horae:default:system.sys_01JE6Z3K8Q.anomalies.open"},
        "t",
        "ind",
    )
    counts = {"feed": "anomalies", "status": ["open"], "site": "default",
              "system": "sys_01JE6Z3K8Q"}  # fmt: skip
    record = {"indicator": "horae:default:system.sys_01JE6Z3K8Q.anomalies.open", "name": "x",
              "value": 1, "unit": "count", "at": "2026-12-01T00:00:00Z", "ref": None,
              "site": "default", "counts": counts}  # fmt: skip
    publisher.snapshots["readings"] = [
        {"feed": "readings", "v": 1, "cursor": "3", "op": "upsert", "recorded_at": record["at"],
         "effective_at": record["at"], "key": {"indicator": record["indicator"]},
         "record": record},
        trailer("readings", 3, 1),
    ]  # fmt: skip
    publisher.changes["readings"] = []
    read(publisher, capsys, company, source="horae")
    publisher.snapshots["anomalies"] = [
        json.loads(anomaly(4, "upsert", "open")),
        json.loads(anomaly(5, "upsert", "open", n=413, system="sys_OTHER")),
        trailer("anomalies", 5, 2),
    ]
    publisher.changes["anomalies"] = []
    read(publisher, capsys, company, feed="anomalies", kind="anomalies", source="horae")
    signals = s.store.read().signals
    assert signals["horae:horae:default:anomaly:412:open"].counted_by == ["ind_backlog"]
    assert signals["horae:horae:default:anomaly:413:open"].counted_by == []


def test_the_worker_reads_nomos_readings():
    from aletheia import schedule

    (task,) = [t for t in schedule.load(None) if t.name == "nomos-readings"]
    assert task.run[task.run.index("--feed") + 1] == "readings"
    assert "ALETHEIA_NOMOS" in task.run


def test_an_indicator_can_combine_several_readings(company, publisher, capsys):  # noqa: F811
    """A scope with two systems: one indicator over both, summed."""
    setup(company)
    s = company.service
    both = BACKLOG | {
        "source_refs": ["nomos:sys_A:findings.open_high", "nomos:sys_B:findings.open_high"],
        "combine": "sum",
    }
    del both["source_ref"]
    for bad, word in (
        ({"source_refs": ["nomos:sys_A:findings.open_high"]}, "two or more"),
        ({"combine": None}, "combine says"),
        ({"source_refs": ["x", "x"]}, "each once"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_indicator(person("rita"), both | bad, "t", f"bad-{word}")
        assert word in e.value.message, e.value.message
    out = s.set_indicator(person("rita"), both, "t", "ind")
    assert s.store.read().indicators[out["indicator_id"]].source_ref == both["source_refs"][0]

    # One part read: kept, and the condition is not yet measured.
    publisher.snapshots["readings"] = [
        reading(5, "sys_A", "findings.open_high", 2, at="2026-12-01T00:00:00Z", system="sys_A"),
        trailer("readings", 5, 1),
    ]
    publisher.changes["readings"] = []
    out = read(publisher, capsys, company)
    assert out["recorded"] == 0 and out["unregistered"] == []
    assert s.list_conditions(agent("pat"))["conditions"][0]["measured"] is False

    # Both read: their sum sets the band, timed by the older of the two.
    publisher.changes["readings"] = [
        reading(8, "sys_B", "findings.open_high", 2, at="2026-12-02T00:00:00Z", system="sys_B"),
    ]
    out = read(publisher, capsys, company)
    assert out["recorded"] == 1 and out["moved"][0]["to"] == "stretched"
    ind = s.store.read().indicators["ind_backlog"]
    assert ind.last_value == 4 and ind.last_at.isoformat().startswith("2026-12-01")
    assert ind.last_feed == "nomos"

    # Either part moving moves the whole.
    publisher.changes["readings"] = [
        reading(9, "sys_A", "findings.open_high", 9, at="2026-12-03T00:00:00Z", system="sys_A"),
    ]
    out = read(publisher, capsys, company)
    assert out["moved"][0]["to"] == "critical"
    cond = s.store.read().conditions["cond_staffing"]
    assert cond.history[-1].at.isoformat().startswith("2026-12-03")

    # A finding on either system is counted by it; one on another is not.
    company.service.ingest(
        "nomos", company.platform,
        [{"id": "f1", "title": "t", "kind": "finding",
          "facts": {"feed": "findings", "system": "sys_B", "severity": "high"}},
         {"id": "f2", "title": "t", "kind": "finding",
          "facts": {"feed": "findings", "system": "sys_C", "severity": "high"}}],
    )  # fmt: skip
    signals = s.store.read().signals
    assert signals["nomos:f1"].counted_by == ["ind_backlog"]
    assert signals["nomos:f2"].counted_by == []
    # Its parts are not offered, and cannot be registered again.
    assert s.list_offered_indicators(agent("pat"))["offered"] == []
    s.set_condition(
        person("rita"), STAFFING | {"id": "cond_other", "scope_id": company.platform}, "t", "c2"
    )
    with pytest.raises(AletheiaError) as e:
        s.set_indicator(
            person("rita"),
            BACKLOG | {"id": "ind_other", "condition_id": "cond_other",
                       "source_ref": "nomos:sys_B:findings.open_high"},
            "t", "ind2",
        )  # fmt: skip
    assert e.value.code == "conflict"
    assert s.verify()["consistent"]
