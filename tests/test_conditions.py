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


def test_a_reading_from_a_feed_not_read_for_long_is_stale(company):
    """Issue 76: a feed not read in full for longer than the threshold makes
    what came from it stale, however recent the reading itself."""
    s = company.service
    condition(company)
    indicator(company)
    at = company.store.clock.now.isoformat()
    s.record_readings("hr", [{"indicator": "Ops vacancy rate", "value": 30, "at": at}], "5")
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["stale"] is False and c["feed"]["feed"] == "hr" and c["feed"]["stale"] is False
    (f,) = s.list_feeds(agent("pat"))["feeds"]
    assert f["feed"] == "hr" and f["stale"] is False

    # Read again with nothing new: still fresh.
    company.store.clock.now += timedelta(hours=20)
    s.record_readings("hr", [], "5")
    company.store.clock.now += timedelta(hours=20)
    assert s.list_conditions(agent("pat"))["conditions"][0]["stale"] is False

    # Not read for longer than the threshold: stale, though the reading is days old only.
    company.store.clock.now += timedelta(hours=10)
    (c,) = s.list_conditions(agent("pat"))["conditions"]
    assert c["stale"] is True and c["feed"]["stale"] is True
    assert s.list_feeds(agent("pat"))["feeds"][0]["stale"] is True
    # A reading not from a feed names none.
    read(company, 5)
    assert "feed" not in s.list_conditions(agent("pat"))["conditions"][0]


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


# --- conditions acting on controls ---------------------------------------------

SECOND_REGION = {
    "name": "Second region",
    "factor": "frequency",
    "reduction": {"low": 0.6, "high": 0.8},
    "reliability": {"low": 0.9, "high": 0.99},
}


def weakened_control(company, conditions, key="ctl", risk="outage"):
    """Record a control linked to conditions as Pat's agent, accepted."""
    s = company.service
    out = s.record_control(
        agent("pat"),
        company.risks[risk],
        "failover",
        key,
        control=SECOND_REGION | {"name": f"Second region {key}", "conditions": conditions},
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
    (c,) = [
        c
        for c in s.get_risk(agent("pat"), company.risks[risk])["controls"]
        if c["name"] == f"Second region {key}"
    ]
    return c


def test_a_change_in_odds_takes_more_from_a_weak_control():
    for odds in (0.5, 0.1):
        strong, weak = simulation.weakened(0.99, odds), simulation.weakened(0.6, odds)
        assert 0 < weak < strong < 0.99
        assert 0.99 - strong < 0.6 - weak
    assert simulation.weakened(0.7, 1.0) == pytest.approx(0.7)
    assert simulation.weakened(0.0, 0.3) == 0.0 and simulation.weakened(1.0, 0.3) == 1.0


def test_controls_a_condition_weakens_fail_together():
    from aletheia import inference
    from aletheia.model import Control, Range, Settings
    from aletheia.service import Service

    settings = Settings(trials=20_000)
    band = (np.arange(settings.trials) % 4 == 0).astype(int)  # a bad band in a quarter
    odds = np.array([1.0, 0.05])[band]

    def ctl(cid):
        r = Range(low=0.5, high=0.6)
        w = Range(low=0.9, high=0.95)
        return Control(
            id=cid,
            risk_id="r",
            name=cid,
            factor="frequency",
            reduction_range=r,
            reduction=inference.fit_beta(r),
            reliability_range=w,
            reliability=Service._reliability_prior(w),
            created_by="t",
            created_at="2026-01-01T00:00:00+00:00",
        )

    fails = {}
    for linked in (False, True):
        a = simulation._control_multiplier(ctl("a"), settings, odds=odds if linked else None)
        b = simulation._control_multiplier(ctl("b"), settings, odds=odds if linked else None)
        fails[linked] = (a == 1.0, b == 1.0)
    alone = np.corrcoef(*fails[False])[0, 1]
    shared = np.corrcoef(*fails[True])[0, 1]
    assert abs(alone) < 0.05 and shared > 0.15
    # And only in the bad band.
    a, _ = fails[True]
    assert a[band == 1].mean() > 5 * a[band == 0].mean()


def test_a_condition_weakens_the_controls_linked_to_it(company):
    s = company.service
    condition(company, control_odds={"stretched": 0.5, "critical": 0.1})
    indicator(company)
    with pytest.raises(AletheiaError) as e:
        condition(company, key="bad", control_odds={"normal": 0.5})
    assert "after the first" in e.value.message
    with pytest.raises(AletheiaError) as e:
        condition(company, key="bad2", control_odds={"critical": 0})
    assert "positive" in e.value.message
    for bad, word in (
        ([{"condition_id": "cond_none"}], "unknown condition"),
        ([{"condition_id": "cond_staffing", "odds": {"normal": 0.5}}], "after the first"),
        ([{"condition_id": "cond_staffing"}] * 2, "linked twice"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(
                agent("pat"),
                company.risks["outage"],
                "x",
                f"bad:{word}",
                control=SECOND_REGION | {"conditions": bad},
            )
        assert e.value.code == "invalid_input" and word in e.value.message, e.value.message

    read(company, 2)  # measured, in the usual band
    before = outage_eal(company)
    c = weakened_control(company, [{"condition_id": "cond_staffing"}])
    usual = outage_eal(company)
    assert usual < before
    (row,) = c["conditions"]
    assert row["band_now"] == "normal" and row["odds_by_band"] == {
        "stretched": 0.5,
        "critical": 0.1,
    }
    assert "reliability_in_measured_bands" not in c

    company.store.clock.now += timedelta(days=1)
    read(company, 30)  # critical
    critical = outage_eal(company)
    assert usual < critical <= before
    (c,) = s.get_risk(agent("pat"), company.risks["outage"])["controls"]
    assert c["reliability_in_measured_bands"] == pytest.approx(
        simulation.weakened(c["reliability"]["now"], 0.1), abs=0.002
    )
    assert c["conditions"][0]["band_now"] == "critical"

    view = s.get_condition(agent("pat"), "cond_staffing")
    assert view["control_odds"] == {"stretched": 0.5, "critical": 0.1}
    (weak,) = view["controls_it_weakens"]
    assert weak["control_id"] == c["control_id"] and weak["own_figures_for"] == []
    # The red line now counts the weakened control too.
    rows = {r["band"]: int(r["eal"]) for r in view["if_in_band"]}
    assert rows["normal"] < rows["stretched"] < rows["critical"]
    assert s.verify()["consistent"]


def test_a_control_may_give_its_own_figure(company):
    s = company.service
    condition(company, control_odds={"stretched": 0.5, "critical": 0.1})
    indicator(company)
    read(company, 30)
    shared = weakened_control(company, [{"condition_id": "cond_staffing"}], key="a")
    own = weakened_control(
        company,
        [{"condition_id": "cond_staffing", "odds": {"critical": 0.9}}],
        key="b",
        risk="supplier",
    )
    assert own["conditions"][0]["odds_by_band"] == {"stretched": 0.5, "critical": 0.9}
    assert own["conditions"][0]["own_figures_for"] == ["critical"]
    assert (
        own["reliability"]["now"] - own["reliability_in_measured_bands"]
        < shared["reliability"]["now"] - shared["reliability_in_measured_bands"]
    )
    # Revising the condition's bands keeps the figures for bands still there.
    s.set_indicator(person("rita"), VACANCY | {"thresholds": [10, 25]}, "same", "same")
    s.set_condition(
        person("rita"),
        {"id": "cond_staffing", "description": "now with a description"},
        "described",
        "described",
    )
    assert s.get_condition(agent("pat"), "cond_staffing")["control_odds"] == {
        "stretched": 0.5,
        "critical": 0.1,
    }
    assert s.verify()["consistent"]


def test_tests_in_a_bad_band_say_less_about_the_usual_band(company):
    s = company.service
    condition(company, control_odds={"stretched": 0.5, "critical": 0.25})
    indicator(company)
    read(company, 30)  # critical
    c = weakened_control(company, [{"condition_id": "cond_staffing"}])
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "quarterly failover test",
        "t1",
        control_id=c["control_id"],
        tests={"tests": 4, "failures": 2},
    )
    after = out["control"]
    # Two failures at a quarter of the usual odds count as half a failure.
    entry = [e for e in company.store.entries() if e.type == "control_tested"][-1]
    (ev,) = entry.payload["evidence"]
    assert ev["scale"] == pytest.approx(0.25)
    assert ev["in_bands"] == {"cond_staffing": "critical"}
    assert after["reliability"]["failures_recorded"] == 2

    # The same tests in the usual band would have lowered it further.
    company.store.clock.now += timedelta(days=1)
    read(company, 2)
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "the same again, staffed",
        "t2",
        control_id=c["control_id"],
        tests={"tests": 4, "failures": 2},
    )
    drop_bad = c["reliability"]["now"] - after["reliability"]["now"]
    drop_usual = after["reliability"]["now"] - out["control"]["reliability"]["now"]
    assert 0 < drop_bad < drop_usual
    assert s.verify()["consistent"]


# --- decisions that set conditions ---------------------------------------------


def migrate(company, months=18, band="critical", key="mig", condition_id="cond_staffing"):
    return company.service.propose_decision(
        agent("pat"),
        company.platform,
        "Move the platform to the new data centre",
        [
            {
                "type": "set_condition",
                "condition_id": condition_id,
                "band": band,
                "months": months,
            }
        ],
        "the old lease ends",
        key,
    )


def test_a_decision_holds_a_condition_in_a_band(company):
    from aletheia import exposure as exp

    s = company.service
    condition(company, control_odds={"stretched": 0.5, "critical": 0.1})
    link(company)
    drawn = outage_eal(company)

    for bad, word in (
        ({"band": "normal"}, "after the first"),
        ({"months": 0}, "1 to 120"),
        ({"band": "critical", "months": 6, "condition_id": "cond_none"}, "condition"),
    ):
        args = {"months": 18, "band": "critical"} | bad
        with pytest.raises(AletheiaError) as e:
            migrate(company, key=f"bad:{word}", **args)
        assert word in e.value.message, e.value.message
    s.set_condition(
        person("rita"),
        STAFFING | {"id": "cond_data", "scope_id": company.data},
        "data staffing",
        "data",
    )
    with pytest.raises(AletheiaError) as e:
        migrate(company, key="elsewhere", condition_id="cond_data")
    assert "its own scope" in e.value.message

    out = migrate(company)
    (row,) = [r for r in out["effect"] if r["scope_id"] == company.platform]
    assert int(row["eal"]["after"]) > int(row["eal"]["before"]) == drawn
    taken = s.decide_decision(agent("pat"), out["decision_id"], "take", "go", "take")
    assert taken["conditions_set"][0]["band"] == "critical"
    held = outage_eal(company)
    assert held == int(row["eal"]["after"])

    view = s.get_condition(agent("pat"), "cond_staffing")
    (setting,) = view["held_by_decisions"]
    assert setting["decision_id"] == out["decision_id"] and setting["now"] is True
    assert view["measured"] is False
    (r,) = s.get_risk(agent("pat"), company.risks["outage"])["conditions"]
    assert r["held_by_decisions"][0]["band"] == "critical"

    # Held in year one and two of the horizon, not in year three.
    state = company.store.read()
    c = state.conditions["cond_staffing"]
    assert [exp.year_floor(state, c, y) for y in (1, 2, 3)] == [2, 2, None]
    # Once it has run its course, the condition is drawn again.
    later = state.model_copy(update={"as_of": state.as_of + timedelta(days=600)})
    assert exp.year_floor(later, c) is None

    # A reading in a better band does not undo the decision: it is a floor.
    indicator(company)
    read(company, 2)
    assert outage_eal(company) == held
    # And what is observed now is scaled for the band it holds.
    assert (
        exp.band_multiplier(
            company.store.read(), company.store.read().risks[company.risks["outage"]]
        )
        == 3
    )
    assert s.verify()["consistent"]


# --- losses record conditions, and links are learned and scored -----------------


def loss(company, on, key, risk="outage"):
    return company.service.report_loss_event(
        person("pat"),
        "loss",
        on.date().isoformat(),
        "it went down",
        "postmortem",
        key,
        risk_id=company.risks[risk],
        cost=50_000,
    )


def spend(company, days, value):
    """Let time pass, then read the indicator."""
    company.store.clock.now += timedelta(days=days)
    read(company, value)


def test_a_loss_records_the_band_its_conditions_were_in(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company)
    before = company.store.clock.now
    spend(company, 1, 30)  # critical from here
    spend(company, 40, 2)  # back to normal
    critical_day = company.store.clock.now - timedelta(days=20)
    loss(company, critical_day, "l1")
    loss(company, company.store.clock.now, "l2")
    loss(company, before - timedelta(days=30), "l3")  # before any reading
    rows = {
        r["occurred_at"][:10]: r["in_bands"] for r in s.list_losses(agent("pat"))["loss_events"]
    }
    assert rows[critical_day.date().isoformat()] == {"cond_staffing": "critical"}
    assert rows[company.store.clock.now.date().isoformat()] == {"cond_staffing": "normal"}
    assert rows[(before - timedelta(days=30)).date().isoformat()] == {}
    assert s.verify()["consistent"]


def test_links_learn_from_losses_in_each_band(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company, {"stretched": 1.5, "critical": 2})
    spend(company, 0, 2)  # normal for half a year
    spend(company, 182, 30)  # then critical for half a year
    for k in range(8):
        spend(company, 20, 30)  # still critical
        loss(company, company.store.clock.now - timedelta(days=10), f"c{k}")
    company.store.clock.now += timedelta(days=30)
    out = s.calibrate()
    assert out["links_flagged"] == []
    view = s.get_condition(agent("pat"), "cond_staffing")
    learned = view["learning"]["risks"]
    assert learned["by_band"]["critical"]["events"] == 8
    assert learned["by_band"]["normal"]["events"] == 0
    assert learned["by_band"]["critical"]["correction"] > 1
    assert learned["log_gain"] > 0 and learned["counted_for"] == 1
    (row,) = view["risks_depending_on_it"]
    # Worse in the critical band than was said, and so in use.
    assert row["multipliers"]["critical"] == 2 and row["in_use"]["critical"] > 2
    (r,) = s.get_risk(agent("pat"), company.risks["outage"])["conditions"]
    assert r["in_use"] == row["in_use"]
    assert s.verify()["consistent"]


def test_a_link_that_predicts_badly_counts_for_less_and_is_flagged(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company, {"stretched": 3, "critical": 6})
    spend(company, 0, 30)  # critical for half a year, and nothing happens
    spend(company, 182, 2)  # then normal, and everything does
    for k in range(10):
        spend(company, 15, 2)  # still normal
        loss(company, company.store.clock.now - timedelta(days=5), f"n{k}")
    company.store.clock.now += timedelta(days=40)
    out = s.calibrate()
    assert out["links_flagged"] == ["cond_staffing"]
    learned = s.get_condition(agent("pat"), "cond_staffing")["learning"]["risks"]
    assert learned["log_gain"] < 0 and learned["counted_for"] == pytest.approx(0.25)
    (row,) = s.get_condition(agent("pat"), "cond_staffing")["risks_depending_on_it"]
    assert row["in_use"]["critical"] < 2
    (item,) = [
        a
        for a in s.list_my_actions(person("rita"))["actions"]
        if a["type"] == "review_condition_links"
    ]
    assert item["condition_id"] == "cond_staffing" and item["sides"] == ["risks"]
    assert not [
        a
        for a in s.list_my_actions(agent("pat"))["actions"]
        if a["type"] == "review_condition_links"
    ]
    assert s.verify()["consistent"]


def test_control_links_learn_from_tests_in_each_band(company):
    s = company.service
    condition(company, control_odds={"stretched": 0.5, "critical": 0.1})
    indicator(company)
    read(company, 30)  # critical
    c = weakened_control(company, [{"condition_id": "cond_staffing"}])
    # A tenth of the odds, and yet it passes every test.
    for k in range(6):
        s.record_control(
            agent("pat"),
            company.risks["outage"],
            "drill",
            f"drill{k}",
            control_id=c["control_id"],
            tests={"tests": 5, "failures": 0},
        )
    s.calibrate()
    learning = s.get_condition(agent("pat"), "cond_staffing")["learning"]["controls"]
    assert learning["by_band"]["critical"]["tests"] == 30
    assert learning["by_band"]["critical"]["failures"] == 0
    assert learning["log_gain"] < 0 and learning["flagged"]
    (weak,) = s.get_condition(agent("pat"), "cond_staffing")["controls_it_weakens"]
    assert weak["odds_by_band"]["critical"] > 0.1
    assert s.verify()["consistent"]


# --- a feed followed by cursor ---------------------------------------------------


def test_readings_are_followed_from_a_feed_by_cursor(company, monkeypatch, capsys):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    condition(company)
    indicator(company)

    def line(cursor, value, at, op="upsert", indicator="Ops vacancy rate"):
        return {
            "feed": "readings",
            "v": 1,
            "cursor": cursor,
            "op": op,
            "recorded_at": at,
            "effective_at": at,
            "key": {"indicator": indicator},
            "record": {"indicator": indicator, "value": value, "at": at, "unit": "%", "ref": at},
        }

    changes = [
        line("12", 30, "2026-11-30T00:00:00Z"),
        line("13", None, "2026-11-30T00:00:00Z", indicator="Overtime hours"),
        line("14", 5, "2026-11-30T00:00:00Z", op="retire", indicator="Old metric"),
    ]
    seen = []

    class Feed(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            seen.append((url.path, parse_qs(url.query), self.headers.get("Authorization")))
            if url.path == "/feeds/v1/readings/snapshot":
                rows = [
                    line("10", 12, "2026-10-31T00:00:00Z"),
                    {"feed": "readings", "v": 1, "trailer": True, "cursor": "11", "count": 1},
                ]
            elif url.path == "/feeds/v1/readings/changes":
                after = int(parse_qs(url.query)["after"][0])
                rows = [x for x in changes if int(x["cursor"]) > after]
            else:
                self.send_error(404)
                return
            body = "\n".join(json.dumps(r) for r in rows).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Feed)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(cli, "_service", lambda: (company.service, company.store))
    monkeypatch.setenv("ALETHEIA_FEED_TOKEN", "reader-token")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    args = ["ingest", "feed", "--url", url, "--feed", "readings", "--source", "hr"]
    try:
        cli.main(args)
        first = json.loads(capsys.readouterr().out)
        assert first["read"] == "snapshot" and first["recorded"] == 1 and first["cursor"] == "11"
        (c,) = company.service.list_conditions(agent("pat"))["conditions"]
        assert c["band"] == "stretched"

        cli.main(args)
        second = json.loads(capsys.readouterr().out)
        assert second["read"] == "changes" and second["recorded"] == 1
        assert second["cursor"] == "14"
        (c,) = company.service.list_conditions(agent("pat"))["conditions"]
        assert c["band"] == "critical"

        cli.main(args)  # nothing new
        third = json.loads(capsys.readouterr().out)
        assert third["received"] == 0 and third["cursor"] == "14"
    finally:
        server.shutdown()
    assert [(p, q.get("after"), auth) for p, q, auth in seen] == [
        ("/feeds/v1/readings/snapshot", None, "Bearer reader-token"),
        ("/feeds/v1/readings/changes", ["11"], "Bearer reader-token"),
        ("/feeds/v1/readings/changes", ["14"], "Bearer reader-token"),
    ]
    assert company.service.feed_cursor("hr") == "14"
    assert company.service.verify()["consistent"]


def test_a_snapshot_needs_a_cursor_to_follow():
    lines = [json.dumps({"feed": "readings", "v": 1, "record": {"indicator": "a", "at": "x"}})]
    with pytest.raises(AletheiaError, match="needs indicator, value and at"):
        connectors.parse_readings(lines)
    readings, cursor = connectors.parse_readings(
        [json.dumps({"schema_version": 1, "indicator": "a", "value": 2, "at": "2026-11-30"})]
    )
    assert readings == [{"indicator": "a", "value": 2, "at": "2026-11-30"}] and cursor is None


def test_a_preview_of_observed_evidence_is_the_move_it_makes(company):
    s = company.service
    condition(company)
    indicator(company)
    link(company)
    read(company, 30)  # critical: a quiet year here is three of the usual band
    quiet = {"events": 0, "years": 1}
    preview = s.what_if(
        agent("pat"),
        company.platform,
        [{"type": "add_evidence", "risk_id": company.risks["outage"], "factor": "frequency",
          "observations": quiet}],
    )  # fmt: skip
    (row,) = [r for r in preview["scopes"] if r["scope_id"] == company.platform]
    s.submit_evidence(
        agent("pat"),
        company.risks["outage"],
        "observed",
        "a quiet year",
        [{"factor": "frequency", "observations": quiet}],
        "incident export",
        "quiet",
        source={"ref": "export"},
    )
    assert outage_eal(company) == int(row["after"]["eal"])


def test_a_link_is_learned_over_the_time_its_risk_has_been_watched(company):
    # Issue #50: a band's time and the events in it are counted over the same
    # window. The condition was measured for years before the risk was
    # registered; those years held no record of the risk's events, so they
    # are not expected to have held any.
    s = company.service
    registered = s.store.read().risks[company.risks["outage"]].created_at
    condition(company)
    indicator(company)
    link(company, {"stretched": 1.5, "critical": 2})
    start = registered - timedelta(days=365)
    company.store.clock.now = registered + timedelta(days=182)
    for month in range(19):  # critical, read monthly, from a year before
        read(company, 30, at=(start + timedelta(days=30 * month)).isoformat())
    read(company, 30)
    loss(company, registered - timedelta(days=100), "before")  # before it was watched
    s.calibrate()
    learned = s.get_condition(agent("pat"), "cond_staffing")["learning"]["risks"]
    critical = learned["by_band"]["critical"]
    assert critical["years"] == pytest.approx(1.5, abs=0.02)  # the condition's own time
    assert critical["risk_years"] == pytest.approx(0.5, abs=0.02)  # the risk's
    assert critical["events"] == 0
    rate = s.get_risk(agent("pat"), company.risks["outage"])["estimate"]["frequency"]["mean"]
    assert critical["expected"] == pytest.approx(rate * 2 * critical["risk_years"], rel=0.05)
    assert s.verify()["consistent"]


@pytest.mark.parametrize(
    "bad, says",
    [
        ({"value": float("nan")}, "finite number"),
        ({"value": float("inf")}, "finite number"),
        ({"at": 5}, "date or a time"),
        ({"at": ["2026-01-01"]}, "date or a time"),
        ({"indicator": ["Ops vacancy rate"]}, "indicator is a name"),
        ({"ref": {"q": 3}}, "ref is text"),
    ],
)
def test_a_reading_that_is_not_one_is_refused_not_a_crash(company, bad, says):
    # Issue #53: Python's JSON reads NaN and Infinity, and a NaN passes every
    # threshold as the usual band.
    condition(company)
    indicator(company)
    reading = {
        "indicator": "Ops vacancy rate",
        "value": 12,
        "at": company.store.clock.now.isoformat(),
    }
    with pytest.raises(AletheiaError, match=says):
        company.service.record_readings("hr", [reading | bad])
    assert company.store.read().conditions["cond_staffing"].history == []
