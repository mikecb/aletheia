"""Conditions inside the company, and the indicators that measure them (DESIGN 10.7)."""

import json
from datetime import timedelta

import numpy as np
import pytest

from aletheia import cli, connectors, simulation
from aletheia.model import AletheiaError, Condition
from tests.conftest import agent, person

STAFFING = {
    "id": "cond_staffing",
    "name": "Operations staffing against plan",
    "bands": ["normal", "stretched", "critical"],
    "chances": [0.7, 0.2, 0.1],
    "stays": 0.6,
}
VACANCY = {
    "id": "ind_vacancy",
    "name": "Operations vacancy rate",
    "condition_id": "cond_staffing",
    "source_ref": "Ops vacancy rate",
    "thresholds": [10, 25],
    "unit": "%",
    "cadence_days": 31,
}


def condition(company, key="cond", **extra):
    return company.service.set_condition(
        person("rita"), STAFFING | {"scope_id": company.platform} | extra, "test", key
    )


def indicator(company, key="ind", **extra):
    return company.service.set_indicator(person("rita"), VACANCY | extra, "test", key)


def link(company, multipliers=None, key="link"):
    s = company.service
    out = s.propose_risk_change(
        agent("pat"),
        company.risks["outage"],
        "staffing drives outages",
        key,
        changes={
            "conditions": [
                {
                    "condition_id": "cond_staffing",
                    "multipliers": multipliers or {"stretched": 1.5, "critical": 3},
                }
            ]
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")


def read(company, value, at=None, ref=None):
    reading = {
        "indicator": "Ops vacancy rate",
        "value": value,
        "at": at or company.store.clock.now.isoformat(),
    }
    if ref:
        reading["ref"] = ref
    return company.service.record_readings("hr", [reading])


def outage_eal(company) -> int:
    view = company.service.get_scope(agent("pat"), company.platform)
    return int(view["eal"])


def test_a_condition_is_the_risk_function_s_and_well_formed(company):
    s = company.service
    with pytest.raises(AletheiaError) as e:
        s.set_condition(agent("rita"), STAFFING | {"scope_id": company.platform}, "x", "a")
    assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError) as e:
        s.set_condition(person("pat"), STAFFING | {"scope_id": company.platform}, "x", "b")
    assert e.value.code == "not_permitted_for_tier"
    for bad, word in (
        ({"chances": [0.5, 0.5]}, "each band"),
        ({"chances": [0.5, 0.4, 0.3]}, "add up to 1"),
        ({"bands": ["a", "a", "b"]}, "each once"),
        ({"bands": ["only"], "chances": [1.0]}, "bands"),
        ({"scope_id": "scope_nowhere"}, "unknown scope"),
        ({"state": 2}, "indicator"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_condition(
                person("rita"), STAFFING | {"scope_id": company.platform} | bad, "x", f"bad{word}"
            )
        assert e.value.code == "invalid_input" and word in e.value.message, e.value.message
    out = condition(company)
    assert out["bands"] == ["normal", "stretched", "critical"]
    # Revised with other bands and no indicator: nothing is taken as measured.
    s.set_condition(
        person("rita"),
        {"id": "cond_staffing", "bands": ["fine", "not fine"], "chances": [0.8, 0.2]},
        "fewer bands",
        "fewer",
    )
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["bands"] == ["fine", "not fine"] and c["measured"] is False
    assert s.verify()["consistent"]


def test_an_indicator_maps_readings_onto_bands(company):
    s = company.service
    condition(company)
    for bad, word in (
        ({"thresholds": [10]}, "give 2 thresholds"),
        ({"thresholds": [25, 10]}, "thresholds run"),
        ({"condition_id": "cond_none"}, "unknown condition"),
        ({"cadence_days": 0}, "cadence_days"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_indicator(person("rita"), VACANCY | bad, "x", f"bad{word}")
        assert word in e.value.message, e.value.message
    out = indicator(company)
    assert out["bands"] == [
        {"band": "normal", "from": None},
        {"band": "stretched", "from": 10},
        {"band": "critical", "from": 25},
    ]
    # One indicator per condition, and one registration per publisher's name.
    with pytest.raises(AletheiaError) as e:
        indicator(company, "again", id="ind_other")
    assert e.value.code == "conflict"
    # Bands cannot change under an indicator without its thresholds.
    with pytest.raises(AletheiaError) as e:
        condition(company, "four", bands=["a", "b", "c", "d"], chances=[0.4, 0.3, 0.2, 0.1])
    assert e.value.code == "conflict"


def test_lower_can_be_worse():
    from aletheia.model import Indicator

    fill = Indicator(
        id="i",
        name="fill rate",
        condition_id="c",
        source_ref="fill",
        direction="lower_is_worse",
        thresholds=[90, 75],
        cadence_days=30,
        created_by="x",
        created_at="2026-01-01T00:00:00Z",
    )
    assert [fill.band(v) for v in (95, 90, 80, 75, 60)] == [0, 1, 1, 2, 2]


def test_a_reading_sets_the_band_and_the_risk_follows(company):
    s = company.service
    base = outage_eal(company)
    condition(company)
    indicator(company)
    link(company)
    # Unmeasured, the band is drawn: three in ten trials are worse than usual.
    drawn = outage_eal(company)
    assert drawn > base
    (row,) = s.get_risk(agent("pat"), company.risks["outage"])["conditions"]
    assert row["measured"] is False and row["multipliers"] == {"stretched": 1.5, "critical": 3}

    out = read(company, 30, ref="2026-11")
    assert out["recorded"] == 1 and out["moved"] == [
        {"condition_id": "cond_staffing", "from": None, "to": "critical"}
    ]
    critical = outage_eal(company)
    assert critical > drawn
    (row,) = s.get_risk(agent("pat"), company.risks["outage"])["conditions"]
    assert row["measured"] and row["band"] == "critical" and row["stale"] is False

    # The same period again, or an older reading, is skipped.
    assert read(company, 2, ref="2026-11")["recorded"] == 0
    old = (company.store.clock.now - timedelta(days=40)).isoformat()
    assert read(company, 2, at=old)["recorded"] == 0

    company.store.clock.now += timedelta(days=1)
    assert read(company, 2)["moved"][0]["to"] == "normal"
    # In the usual band the linked risk is exactly as estimated.
    assert outage_eal(company) == base
    # A reading for an indicator nobody registered is handed back.
    other = s.record_readings(
        "hr", [{"indicator": "Something else", "value": 1, "at": "2026-12-01"}]
    )
    assert other["unregistered"] == ["Something else"] and other["recorded"] == 0
    with pytest.raises(AletheiaError):
        s.record_readings("hr", [{"indicator": "Ops vacancy rate", "value": "high", "at": "x"}])
    assert s.verify()["consistent"]


def test_a_reading_goes_stale_then_lapses(company):
    s = company.service
    condition(company)
    indicator(company)
    read(company, 30)
    company.store.clock.now += timedelta(days=40)
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["measured"] and c["stale"] is True
    s.tick()
    assert s.list_conditions(agent("pat"))["conditions"][0]["measured"] is True
    company.store.clock.now += timedelta(days=30)
    s.tick()
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["measured"] is False and c["band"] is None
    entry = [e for e in company.store.entries() if e.type == "condition_lapsed"][-1]
    assert entry.payload["condition_id"] == "cond_staffing"
    assert s.verify()["consistent"]


def test_quiet_time_in_a_bad_band_says_more_about_the_usual_rate(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company)
    read(company, 30)
    company.store.clock.now += timedelta(days=31)
    s.tick()
    entry = [
        e
        for e in company.store.entries()
        if e.type == "quiet_period_applied" and e.payload["risk_id"] == company.risks["outage"]
    ][-1]
    assert entry.payload["evidence"]["scale"] == pytest.approx(3.0)
    other = [
        e
        for e in company.store.entries()
        if e.type == "quiet_period_applied" and e.payload["risk_id"] == company.risks["supplier"]
    ][-1]
    assert other.payload["evidence"]["scale"] == pytest.approx(1.0)


def test_the_red_line_is_worked_out_from_the_budget(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company, {"stretched": 2, "critical": 6})
    # A budget the usual band sits inside and the worst band does not.
    eal = int(s.get_scope(agent("pat"), company.platform)["eal"])
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 100e6, "tail": 400e6},
        allocations={company.platform: {"eal": eal * 2.2, "tail": 100e6}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    view = s.get_condition(agent("pat"), "cond_staffing")
    states = [row["budget_state"] for row in view["if_in_band"]]
    assert [row["band"] for row in view["if_in_band"]] == STAFFING["bands"]
    assert int(view["if_in_band"][2]["eal"]) > int(view["if_in_band"][0]["eal"])
    assert states[0] != states[2]
    red = view["red_line"]
    first = next(i for i, st in enumerate(states) if st != states[0])
    assert red["band"] == STAFFING["bands"][first] and red["usual_budget_state"] == states[0]
    assert red["reading"] == VACANCY["thresholds"][first - 1]
    (r,) = view["risks_depending_on_it"]
    assert r["risk_id"] == company.risks["outage"]
    # Someone who cannot see the scope cannot see its condition.
    with pytest.raises(AletheiaError) as e:
        s.get_condition(agent("dee"), "cond_staffing")
    assert e.value.code == "not_found"
    assert s.list_conditions(agent("dee"))["conditions"] == []
    assert s.get_scope(agent("pat"), company.platform)["conditions"][0]["name"] == STAFFING["name"]


def test_links_name_real_bands(company):
    s = company.service
    condition(company)
    for bad, word in (
        ([{"condition_id": "cond_none", "multipliers": {"critical": 2}}], "unknown condition"),
        ([{"condition_id": "cond_staffing", "multipliers": {"normal": 2}}], "bands after"),
        (
            [
                {"condition_id": "cond_staffing", "multipliers": {"critical": 2}},
                {"condition_id": "cond_staffing", "multipliers": {"critical": 3}},
            ],
            "twice",
        ),
    ):
        with pytest.raises(AletheiaError) as e:
            s.propose_risk_change(
                agent("pat"),
                company.risks["outage"],
                "x",
                f"bad{word}",
                changes={"conditions": bad},
            )
        assert word in e.value.message, e.value.message


def test_over_the_horizon_a_band_holds_or_moves_on(company):
    def run(stays):
        c = Condition(
            **STAFFING
            | {
                "scope_id": "s",
                "stays": stays,
                "state": 2,
                "created_by": "x",
                "created_at": "2026-01-01T00:00:00Z",
            }
        )
        settings = company.store.read().settings
        was = simulation.simulate_condition(c, settings)
        assert (was == 2).all()
        for year in range(2, 6):
            was = simulation.simulate_condition(c, settings, year, was)
        return was

    assert (run(1.0) == 2).all()
    moved = run(0.0)
    # Drawn afresh from the chances: about seven in ten trials are back to normal.
    assert 0.6 < float(np.mean(moved == 0)) < 0.8


def test_readings_arrive_in_the_feed_shape(tmp_path):
    path = tmp_path / "readings.jsonl"
    path.write_text(
        "\n".join(
            json.dumps(x)
            for x in (
                {"cursor": "41", "schema_version": 1},
                {"schema_version": 1, "indicator": "a", "value": 3, "at": "2026-11-30"},
                {"schema_version": 1, "indicator": "b", "value": None, "at": "2026-11-30"},
            )
        )
    )
    assert connectors.read_readings(str(path)) == [
        {"indicator": "a", "value": 3, "at": "2026-11-30"}
    ]
    path.write_text(json.dumps({"schema_version": 2, "indicator": "a", "value": 1, "at": "x"}))
    with pytest.raises(AletheiaError, match="schema_version"):
        connectors.read_readings(str(path))
    assert connectors.period_end("2026-11").isoformat() == "2026-11-30T23:59:59+00:00"
    assert connectors.period_end("2026-Q4").isoformat() == "2026-12-31T23:59:59+00:00"
    assert connectors.period_end("2026-02-14").day == 14
    assert connectors.period_end("week 47") is None


def test_a_registered_indicator_leaves_the_signal_path(company, tmp_path, monkeypatch, capsys):
    condition(company)
    indicator(company)
    path = tmp_path / "kris.csv"
    path.write_text(
        "kri,period,value,amber,red\n"
        "Ops vacancy rate,2026-11,30,10,25\n"
        "Failed changes,2026-11,12,5,10\n"
    )
    monkeypatch.setattr(cli, "_service", lambda: (company.service, company.store))
    cli.main(["ingest", "kris", str(path)])
    out = json.loads(capsys.readouterr().out)
    assert out["readings"]["recorded"] == 1
    assert out["readings"]["unregistered"] == ["Failed changes"]
    # Only the indicator that measures no condition became a signal.
    assert out["signals"]["new"] == 1
    signals = company.store.read().signals
    assert [x.title for x in signals.values() if x.source == "kri"] == [
        "Key risk indicator at red: Failed changes, 2026-11"
    ]
    (c,) = company.service.list_conditions(agent("pat"))["conditions"]
    assert c["band"] == "critical"
