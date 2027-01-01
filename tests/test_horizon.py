"""The longer view: intangible harms over 1, 5 and 10 years (DESIGN 5.6)."""

from datetime import timedelta

import pytest

from aletheia.model import AletheiaError
from tests.conftest import add_risk, agent, person


def arrival(company, persistent, probability=0.2):
    company.service.set_driver(
        person("rita"),
        {
            "id": "drv_arrival",
            "name": "The technology exists",
            "probability": probability,
            "persistent": persistent,
        },
        "test",
        f"arrival:{persistent}:{probability}",
    )


def unsafe(company, **overrides):
    return add_risk(
        company.service,
        "pat",
        company.platform,
        overrides.pop("title", "Catastrophic misuse"),
        harm_class="life_and_safety",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.001, "high": 0.01},
        drivers=[{"driver_id": "drv_arrival", "frequency_multiplier": 40}],
        **overrides,
    )


def within(view, harm_class="life_and_safety"):
    (row,) = [c for c in view["harm_classes"] if c["harm_class"] == harm_class]
    return {int(y): p for y, p in row["chance_within"].items()}


def test_the_first_year_is_the_twelve_month_view(company):
    arrival(company, persistent=True)
    unsafe(company)
    s = company.service
    for who, scope in (("pat", company.platform), ("ceo", company.root)):
        year = s.get_scope(agent(who), scope)["intangible"]["life_and_safety"]
        assert within(s.get_horizon(agent(who), scope))[1] == year
    # Marking a driver persistent changes nothing about the next 12 months.
    arrival(company, persistent=False)
    assert s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"] == year


def test_a_condition_that_stays_makes_the_years_add_up_to_more(company):
    s = company.service
    unsafe_after = {}
    for persistent in (False, True):
        arrival(company, persistent)
        if not unsafe_after:
            unsafe(company)
        view = s.get_horizon(agent("pat"), company.platform)
        unsafe_after[persistent] = within(view)
        (driver,) = [d for d in view["drivers"] if d["driver_id"] == "drv_arrival"]
        assert driver["persistent"] is persistent
        present = {int(y): p for y, p in driver["present_in_year"].items()}
        if persistent:
            # 1 - 0.8^n: once it has arrived it is still there.
            assert present[5] == pytest.approx(1 - 0.8**5, abs=0.03)
            assert present[10] == pytest.approx(1 - 0.8**10, abs=0.03)
        else:
            assert present[5] == pytest.approx(0.2, abs=0.03)
    fresh, stays = unsafe_after[False], unsafe_after[True]
    assert fresh[1] == stays[1]
    assert stays[5] > 1.3 * fresh[5] and stays[10] > 1.5 * fresh[10]
    for chances in (fresh, stays):
        assert chances[1] < chances[5] < chances[10] < 1


def test_what_is_believed_holds_across_a_trials_years(company):
    """A rate that may be high is high every year of that trial, so ten years
    add up to less than ten independent years would."""
    s = company.service
    add_risk(
        s,
        "pat",
        company.platform,
        "Uncertain hazard",
        harm_class="life_and_safety",
        frequency={"low": 0.005, "high": 0.5},
    )
    chances = within(s.get_horizon(agent("pat"), company.platform))
    assert chances[1] < chances[10] < 1 - (1 - chances[1]) ** 10


def test_it_is_set_beside_what_the_yearly_limit_allows(company):
    s = company.service
    arrival(company, persistent=True)
    risk_id = unsafe(company)
    bare = s.get_horizon(agent("pat"), company.platform)
    assert "yearly_limit" not in bare["harm_classes"][0]
    year = within(bare)[1]
    limit = round(year * 1.5, 4)  # within the yearly limit today
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e9, "tail": 1e10, "intangible": {"life_and_safety": limit}},
        allocations={
            company.platform: {"eal": 1e8, "tail": 1e9, "intangible": {"life_and_safety": limit}}
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    scope = s.get_scope(agent("pat"), company.platform)
    assert scope["limits"]["intangible:life_and_safety"]["state"] != "breached"
    (row,) = s.get_horizon(agent("pat"), company.platform)["harm_classes"]
    assert row["yearly_limit"] == limit
    assert row["limit_allows_within"]["5"] == pytest.approx(1 - (1 - limit) ** 5, abs=1e-6)
    # Inside the limit this year, and past what it allows over ten.
    assert row["over_what_the_limit_allows"] == {"1": False, "5": True, "10": True}
    (risk,) = s.get_horizon(agent("pat"), company.platform)["risks"]
    assert risk["risk_id"] == risk_id and risk["chance_within"]["1"] == year


def test_a_driver_influenced_by_a_persistent_one_follows_it(company):
    s = company.service
    arrival(company, persistent=True)
    s.set_driver(
        person("rita"),
        {
            "id": "drv_unrest",
            "name": "Unrest",
            "probability": 0.05,
            "influenced_by": [{"driver_id": "drv_arrival", "odds_multiplier": 10}],
        },
        "test",
        "unrest",
    )
    add_risk(
        s,
        "pat",
        company.platform,
        "Harm in unrest",
        harm_class="integrity",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.01, "high": 0.05},
        drivers=[{"driver_id": "drv_unrest", "frequency_multiplier": 5}],
    )
    view = s.get_horizon(agent("pat"), company.platform)
    drivers = {d["driver_id"]: d["present_in_year"] for d in view["drivers"]}
    assert drivers["drv_unrest"]["10"] > 1.5 * drivers["drv_unrest"]["1"]
    assert [c["harm_class"] for c in view["harm_classes"]] == ["integrity"]


def test_only_what_you_can_see(company):
    s = company.service
    view = s.get_horizon(agent("pat"))  # your own scope; nothing intangible in it
    assert view["scope"]["name"] == "Platform" and view["years"] == [1, 5, 10]
    assert view["harm_classes"] == [] and view["risks"] == []
    assert {r["title"] for r in view["priced_risks"]} == {"Regional outage", "Supplier compromise"}
    with pytest.raises(AletheiaError) as e:
        s.get_horizon(agent("pat"), company.data)
    assert e.value.code == "not_found"


# --- money over the horizon ---------------------------------------------------


def test_the_first_year_of_money_is_the_twelve_month_view(company):
    s = company.service
    for who, scope in (("pat", company.platform), ("ceo", company.root)):
        now, money = s.get_scope(agent(who), scope), s.get_horizon(agent(who), scope)["money"]
        assert money["expected_loss_in_year"]["1"] == now["eal"]
        assert money["tail_loss_in_year"]["1"] == now["tail"]
        assert money["expected_loss_to_date"]["1"] == now["eal"]
        # With nothing that changes over time, each year looks like this one
        # and the years add up.
        assert int(money["expected_loss_in_year"]["10"]) == pytest.approx(int(now["eal"]), rel=0.1)
        assert int(money["expected_loss_to_date"]["10"]) == pytest.approx(
            10 * int(now["eal"]), rel=0.1
        )
        assert int(money["tail_loss_to_date"]["10"]) < 10 * int(now["tail"])
        assert "yearly_limits" not in money


def test_a_priced_risk_behind_a_persistent_driver_grows_with_the_years(company):
    s = company.service
    arrival(company, persistent=True)
    add_risk(
        s,
        "pat",
        company.platform,
        "Data read once it exists",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.0005, "high": 0.003},
        magnitude={"low": 1_000_000, "high": 50_000_000},
        drivers=[{"driver_id": "drv_arrival", "frequency_multiplier": 300}],
    )
    view = s.get_horizon(agent("pat"), company.platform)
    risk = next(r for r in view["priced_risks"] if r["title"] == "Data read once it exists")
    chance = {int(y): p for y, p in risk["chance_of_a_loss_within"].items()}
    yearly = {int(y): int(v) for y, v in risk["expected_loss_in_year"].items()}
    assert chance[1] < chance[5] < chance[10] and chance[10] > 4 * chance[1]
    assert yearly[10] > 2 * yearly[1]
    money = view["money"]
    assert int(money["expected_loss_in_year"]["10"]) > int(money["expected_loss_in_year"]["1"])
    # Held to the yearly limits as each year comes.
    eal = int(money["expected_loss_in_year"]["1"])
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e12, "tail": 1e13},
        allocations={company.platform: {"eal": eal * 1.3, "tail": 1e12}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    money = s.get_horizon(agent("pat"), company.platform)["money"]
    assert money["yearly_limits"]["eal"] == str(round(eal * 1.3))
    assert money["over_the_yearly_limit"]["eal"] == {"1": False, "5": True, "10": True}
    assert money["over_the_yearly_limit"]["tail"] == {"1": False, "5": False, "10": False}
    # The horizon's trials are cached like the 12-month ones.
    assert s.get_horizon(agent("pat"), company.platform)["money"] == money


# --- a chance that changes by year --------------------------------------------


def present(company, driver_id="drv_arrival"):
    add_risk(
        company.service,
        "pat",
        company.platform,
        f"Depends on {driver_id}",
        harm_class="integrity",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.01, "high": 0.02},
        drivers=[{"driver_id": driver_id, "frequency_multiplier": 2}],
    )
    view = company.service.get_horizon(agent("pat"), company.platform)
    (driver,) = [d for d in view["drivers"] if d["driver_id"] == driver_id]
    return {int(y): p for y, p in driver["present_in_year"].items()}


def test_a_yearly_chance_can_change_in_later_years(company):
    s = company.service
    s.set_driver(
        person("rita"),
        {
            "id": "drv_arrival",
            "name": "Unlikely now, likelier later",
            "probability": 0.02,
            "later": [{"from_year": 4, "probability": 0.3}, {"from_year": 8, "probability": 0.6}],
        },
        "test",
        "later",
    )
    seen = present(company)
    assert seen[1] == pytest.approx(0.02, abs=0.01)
    assert seen[5] == pytest.approx(0.3, abs=0.04) and seen[10] == pytest.approx(0.6, abs=0.04)
    assert s.get_driver(agent("rita"), "drv_arrival")["later"][0] == {
        "from_year": 4,
        "probability": 0.3,
    }
    for later in (
        [{"from_year": 1, "probability": 0.3}],
        [{"from_year": 5, "probability": 0.3}] * 2,
    ):
        with pytest.raises(AletheiaError):
            s.set_driver(
                person("rita"),
                {"id": "d", "name": "d", "probability": 0.1, "later": later},
                "test",
                "bad",
            )


def test_an_arrival_curve_is_entered_as_published(company):
    s = company.service
    s.set_driver(
        person("rita"),
        {
            "id": "drv_arrival",
            "name": "The machine exists",
            "probability": 0.005,
            "persistent": True,
            "arrives_within": {"5": 0.1, "10": 0.4},
        },
        "survey",
        "curve",
    )
    seen = present(company)
    assert seen[1] == pytest.approx(0.005, abs=0.005)
    assert seen[5] == pytest.approx(0.1, abs=0.02) and seen[10] == pytest.approx(0.4, abs=0.03)
    later = s.get_driver(agent("rita"), "drv_arrival")["later"]
    assert [x["from_year"] for x in later] == [2, 6]
    assert later[0]["probability"] < later[1]["probability"]
    for bad in (
        {"probability": 0.005, "arrives_within": {"5": 0.1}},  # not persistent
        {"probability": 0.2, "persistent": True, "arrives_within": {"5": 0.1}},  # falls
        {"probability": 0.01, "persistent": True, "arrives_within": {"5": 0.3, "10": 0.2}},
        {"probability": 0.01, "persistent": True, "arrives_within": {"1": 0.3}},
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_driver(person("rita"), {"id": "d", "name": "d"} | bad, "test", "bad")
        assert "arrives_within" in e.value.message


def test_evidence_on_a_driver_moves_its_later_years_too(company):
    s = company.service
    s.set_driver(
        person("rita"),
        {
            "id": "drv_arrival",
            "name": "The machine exists",
            "range": {"low": 0.002, "high": 0.02},
            "persistent": True,
            "arrives_within": {"5": 0.1, "10": 0.4},
        },
        "survey",
        "curve",
    )
    before = present(company)
    # Uncertainty about the first year carries into the rest: still near the curve.
    assert before[10] == pytest.approx(0.4, abs=0.08)
    median = s.get_driver(agent("rita"), "drv_arrival")["chain"][-1]["summary"]["p50"]
    out = s.submit_driver_evidence(
        agent("rita"),
        "drv_arrival",
        "judged",
        "The attack got much cheaper",
        "test",
        "ev",
        likelihood_ratio=8.0,
        threshold=median,
        reasoning="sooner",
        source={"ref": "paper"},
        confidence=0.9,
    )
    if out.get("proposal_id"):
        s.decide_proposal(agent("rita"), out["proposal_id"], "accept", "ok", "ok")
    after = {
        int(y): p
        for d in s.get_horizon(agent("pat"), company.platform)["drivers"]
        if d["driver_id"] == "drv_arrival"
        for y, p in d["present_in_year"].items()
    }
    assert after[1] > before[1] and after[5] > before[5] and after[10] > before[10]


# --- dated changes --------------------------------------------------------------


def on(company, **delta):
    """A date that far from the register's clock, as text."""
    return (company.store.clock.now + timedelta(**delta)).date().isoformat()


def deadline(company, starts_on):
    return add_risk(
        company.service,
        "pat",
        company.platform,
        "Past the deadline on old algorithms",
        harm_class="licence_to_operate",
        frequency={"low": 0.2, "high": 0.6},
        starts_on=starts_on,
    )


def chance(view, harm_class):
    rows = [c for c in view["harm_classes"] if c["harm_class"] == harm_class]
    return {int(y): p for y, p in rows[0]["chance_within"].items()} if rows else {}


def test_a_risk_with_a_start_date_cannot_happen_before_it(company):
    s = company.service
    risk_id = deadline(company, on(company, days=int(3.5 * 365)))
    risk = s.get_risk(agent("pat"), risk_id)
    assert risk["live"] is False and risk["starts_on"] == on(company, days=int(3.5 * 365))
    # Not in the 12-month measures, and no quiet time counted while it cannot happen.
    assert s.get_scope(agent("pat"), company.platform)["intangible"] == {}
    company.store.clock.now += timedelta(days=200)
    s.tick()
    assert s.get_risk(agent("pat"), risk_id)["evidence_count"] == 0
    view = s.get_horizon(agent("pat"), company.platform)
    seen = chance(view, "licence_to_operate")
    # It starts just under three years out, so it counts from year three.
    assert seen[1] == 0 and 0.2 < seen[5] < seen[10]
    (dated,) = view["dated_changes"]
    assert dated["what"] == "risk starts" and dated["counted_from_year"] == 3


def test_the_engine_starts_a_risk_when_its_date_comes(company):
    s = company.service
    risk_id = deadline(company, on(company, days=30))
    assert s.get_scope(agent("pat"), company.platform)["intangible"] == {}
    company.store.clock.now += timedelta(days=31)
    assert s.tick()["changes"] == 0  # no budget, so nothing to escalate
    assert s.get_risk(agent("pat"), risk_id)["live"] is True
    entry = [e for e in company.store.entries() if e.type == "risk_started"][-1]
    assert entry.principal == "aletheia:engine" and entry.payload["risk_id"] == risk_id
    assert s.get_scope(agent("pat"), company.platform)["intangible"]["licence_to_operate"] > 0.2
    assert s.get_horizon(agent("pat"), company.platform)["dated_changes"] == []
    assert s.verify()["consistent"]
    # A date already past when the risk is accepted starts it straight away.
    other = add_risk(
        s,
        "dee",
        company.data,
        "Already in force",
        harm_class="integrity",
        frequency={"low": 0.2, "high": 0.6},
        starts_on="2020-01-01",
    )
    assert s.get_risk(agent("dee"), other)["live"] is True


def planned(company, risk_id, planned_for, key="plan"):
    s = company.service
    out = s.record_control(
        agent("pat"),
        risk_id,
        "the migration plan",
        key,
        control={
            "name": "Migrate to new algorithms",
            "factor": "frequency",
            "reduction": {"low": 0.9, "high": 0.99},
            "reliability": {"low": 0.9, "high": 0.99},
            "planned_for": planned_for,
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
    return out


def test_a_planned_control_counts_from_its_date_and_not_before(company):
    s = company.service
    arrival(company, persistent=True)
    risk_id = unsafe(company)
    before_year = s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"]
    before = within(s.get_horizon(agent("pat"), company.platform))
    out = planned(company, risk_id, on(company, days=int(2.5 * 365)))
    # A plan lowers nothing today, and says so when it is proposed.
    assert out["effect"]["eal"]["after"] == out["effect"]["eal"]["before"]
    assert out["control"]["planned_for"] == on(company, days=int(2.5 * 365))
    assert (
        s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"] == before_year
    )
    view = s.get_horizon(agent("pat"), company.platform)
    after = within(view)
    assert after[1] == before[1] and after[5] < before[5] and after[10] < 0.6 * before[10]
    (dated,) = view["dated_changes"]
    assert dated["what"] == "control planned" and dated["counted_from_year"] == 4
    assert dated["overdue"] is False
    (control,) = s.get_risk(agent("pat"), risk_id)["controls"]
    assert control["planned_for"]

    # The date passes and nobody has said it is in place: it stops counting.
    company.store.clock.now += timedelta(days=3 * 365)
    view = s.get_horizon(agent("pat"), company.platform)
    assert view["dated_changes"][0]["overdue"] is True
    assert within(view)[10] > after[10]

    # Recorded as in place: it now lowers the 12-month measure too.
    done = s.record_control(
        agent("pat"),
        risk_id,
        "migration finished",
        "done",
        control_id=control["control_id"],
        control={"planned_for": None},
    )
    s.decide_proposal(agent("pat"), done["proposal_id"], "accept", "ok", "ok:done")
    assert (
        s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"] < before_year
    )
    assert s.get_horizon(agent("pat"), company.platform)["dated_changes"] == []


def test_a_plan_on_a_priced_risk_lowers_the_later_years_of_money(company):
    s = company.service
    base = s.get_horizon(agent("pat"), company.platform)["money"]
    planned(company, company.risks["outage"], on(company, days=400))
    money = s.get_horizon(agent("pat"), company.platform)["money"]
    assert money["expected_loss_in_year"]["1"] == base["expected_loss_in_year"]["1"]
    assert int(money["expected_loss_in_year"]["5"]) < int(base["expected_loss_in_year"]["5"])
    assert s.get_scope(agent("pat"), company.platform)["eal"] == base["expected_loss_in_year"]["1"]


def test_dates_must_make_sense(company):
    s = company.service
    for control in (
        {"planned_for": "soon"},
        {"planned_for": "2030-01-01", "included_in_estimate": True},
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(
                agent("pat"),
                company.risks["outage"],
                "x",
                "bad",
                control={
                    "name": "c",
                    "factor": "frequency",
                    "reduction": {"low": 0.1, "high": 0.2},
                }
                | control,
            )
        assert e.value.code == "invalid_input" and "planned" in e.value.message


# --- exposure already banked ---------------------------------------------------


def harvest(company, lasts=6.0):
    arrival(company, persistent=True)
    return add_risk(
        company.service,
        "pat",
        company.platform,
        "Recorded traffic is read",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.001, "high": 0.004},
        magnitude={"low": 1_000_000, "high": 50_000_000},
        drivers=[{"driver_id": "drv_arrival", "frequency_multiplier": 300}],
        exposure_lasts_years=lasts,
    )


ENCRYPT = {
    "name": "Encrypt new traffic",
    "factor": "frequency",
    "reduction": {"low": 0.97, "high": 0.999},
    "reliability": {"low": 0.97, "high": 0.999},
}


def record(company, risk_id, key, **control):
    s = company.service
    out = s.record_control(agent("pat"), risk_id, "why", key, control=ENCRYPT | control)
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
    return out


def read_within(company, risk_id):
    view = company.service.get_horizon(agent("pat"), company.platform)
    (risk,) = [r for r in view["priced_risks"] if r["risk_id"] == risk_id]
    return {int(y): p for y, p in risk["chance_of_a_loss_within"].items()}


def test_a_control_that_protects_only_what_comes_after_does_nothing_at_first(company):
    s = company.service
    risk_id = harvest(company)
    before = int(s.get_risk(agent("pat"), risk_id)["eal"])
    bare = read_within(company, risk_id)
    out = record(company, risk_id, "now", from_now_on=True)
    # Everything recorded so far is still readable: no effect today.
    assert out["control"]["covers_share_of_exposure_now"] < 0.01
    assert out["effect"]["eal"]["after"] == out["effect"]["eal"]["before"]
    assert int(s.get_risk(agent("pat"), risk_id)["eal"]) == pytest.approx(before, rel=0.01)
    # It covers more as the old exposure ages out: a sixth a year over six years.
    company.store.clock.now += timedelta(days=3 * 365.25)
    s.tick()
    risk = s.get_risk(agent("pat"), risk_id)
    (control,) = risk["controls"]
    assert control["covers_share_of_exposure_now"] == pytest.approx(0.5, abs=0.01)
    assert control["expected_share_removed"] == pytest.approx(0.49, abs=0.02)
    assert risk["exposure_lasts_years"] == 6
    # The same control without the flag would have removed nearly all of it.
    company.store.clock.now -= timedelta(days=3 * 365.25)
    assert bare[10] > 0.3


def test_the_horizon_shows_protection_arriving_late(company):
    risk_id = harvest(company)
    bare = read_within(company, risk_id)
    record(company, risk_id, "all", name="Protects everything at once")
    at_once = read_within(company, risk_id)
    s = company.service
    (control,) = s.get_risk(agent("pat"), risk_id)["controls"]
    gone = s.record_control(
        agent("pat"), risk_id, "x", "rm", control_id=control["control_id"], remove=True
    )
    s.decide_proposal(agent("pat"), gone["proposal_id"], "accept", "ok", "ok:rm")
    record(company, risk_id, "new", from_now_on=True)
    banked = read_within(company, risk_id)
    # The first year is hardly protected at all; later years are, and the ten
    # year figure sits between no control and one that works on the past too.
    assert banked[1] == pytest.approx(bare[1], abs=0.002)
    assert at_once[10] < banked[10] < bare[10]
    assert banked[10] - at_once[10] > 0.05
    # A longer shelf life keeps the old exposure readable for longer.
    change = s.propose_risk_change(
        agent("pat"), risk_id, "data kept longer", "longer", changes={"exposure_lasts_years": 20}
    )
    if change.get("proposal_id"):
        s.decide_proposal(agent("pat"), change["proposal_id"], "accept", "ok", "ok:longer")
    assert read_within(company, risk_id)[10] > banked[10]


def test_a_control_already_in_place_for_a_while_covers_its_share(company):
    s = company.service
    risk_id = harvest(company)
    since = on(company, days=-int(2 * 365.25))
    out = record(company, risk_id, "old", from_now_on=True, in_place_since=since)
    assert out["control"]["in_place_since"] == since
    assert out["control"]["covers_share_of_exposure_now"] == pytest.approx(1 / 3, abs=0.01)
    # A plan counts from its date, and covers from then.
    planned_risk = harvest_again = add_risk(
        s,
        "pat",
        company.platform,
        "Recorded backups are read",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.001, "high": 0.004},
        magnitude={"low": 1_000_000, "high": 50_000_000},
        drivers=[{"driver_id": "drv_arrival", "frequency_multiplier": 300}],
        exposure_lasts_years=6,
    )
    bare = read_within(company, planned_risk)
    record(company, harvest_again, "plan", from_now_on=True, planned_for=on(company, days=300))
    planned = read_within(company, planned_risk)
    assert planned[1] == bare[1] and planned[5] < bare[5] and planned[10] < bare[10]
    assert s.verify()["consistent"]


def test_banked_exposure_has_to_make_sense(company):
    s = company.service
    risk_id = harvest(company)
    for bad, word in (
        ({"from_now_on": True, "included_in_estimate": True}, "comes after"),
        ({"from_now_on": True, "in_place_since": "2999-01-01"}, "future"),
        ({"in_place_since": "2020-01-01", "planned_for": "2999-01-01"}, "not in place"),
        ({"in_place_since": "whenever"}, "date"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(agent("pat"), risk_id, "x", "bad", control=ENCRYPT | bad)
        assert word in e.value.message
    with pytest.raises(AletheiaError) as e:
        s.record_control(
            agent("pat"),
            company.risks["outage"],
            "x",
            "bad",
            control=ENCRYPT | {"from_now_on": True},
        )
    assert "exposure_lasts_years" in e.value.message


# --- progress on a plan -----------------------------------------------------------


def test_the_part_of_a_plan_that_is_done_counts_today(company):
    s = company.service
    arrival(company, persistent=True)
    risk_id = unsafe(company)
    year = lambda: s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"]  # noqa: E731
    before = year()
    planned(company, risk_id, on(company, days=int(2.5 * 365)))
    assert year() == before
    (control,) = s.get_risk(agent("pat"), risk_id)["controls"]
    assert control["progress"] == 0
    full = within(s.get_horizon(agent("pat"), company.platform))

    out = s.record_control(
        agent("pat"),
        risk_id,
        "inventory: 40% of systems moved",
        "p40",
        control_id=control["control_id"],
        control={"progress": 0.4},
    )
    # Reporting progress lowers exposure, so the owner decides it.
    assert out["outcome"] == "proposed" and out["control"]["progress"] == 0.4
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:p40")
    part = year()
    assert part < before
    view = s.get_horizon(agent("pat"), company.platform)
    after = within(view)
    # Year one is today's position; the plan still completes when it is due.
    assert after[1] == part and after[5] < full[5]
    assert after[10] == pytest.approx(full[10] - (full[5] - after[5]), abs=0.03)
    assert view["dated_changes"][0]["progress"] == 0.4

    # More done, less exposure; none of it is undone when the date passes.
    more = s.record_control(
        agent("pat"),
        risk_id,
        "80% moved",
        "p80",
        control_id=control["control_id"],
        control={"progress": 0.8},
    )
    s.decide_proposal(agent("pat"), more["proposal_id"], "accept", "ok", "ok:p80")
    assert year() < part
    company.store.clock.now += timedelta(days=3 * 365)
    late = s.get_horizon(agent("pat"), company.platform)
    assert late["dated_changes"][0]["overdue"] is True
    # Overdue: the 80% still counts in every year, the rest never arrives.
    stuck = within(late)
    assert stuck[1] < before and stuck[10] > within(view)[10] - 0.2

    # In place: the whole control counts, and progress has nothing left to say.
    done = s.record_control(
        agent("pat"),
        risk_id,
        "finished",
        "done",
        control_id=control["control_id"],
        control={"planned_for": None},
    )
    s.decide_proposal(agent("pat"), done["proposal_id"], "accept", "ok", "ok:done")
    (control,) = s.get_risk(agent("pat"), risk_id)["controls"]
    assert control["progress"] is None and control["planned_for"] is None
    assert s.verify()["consistent"]


def test_progress_is_a_share_of_a_plan(company):
    s = company.service
    base = {
        "name": "c",
        "factor": "frequency",
        "reduction": {"low": 0.4, "high": 0.6},
    }
    for bad, word in (
        ({"progress": 0.5}, "planned control"),
        ({"progress": 1.5, "planned_for": "2999-01-01"}, "between 0 and 1"),
        ({"progress": "half", "planned_for": "2999-01-01"}, "between 0 and 1"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(agent("pat"), company.risks["outage"], "x", "bad", control=base | bad)
        assert word in e.value.message
    # A plan can be recorded as part done from the start, and it lowers money too.
    eal = int(s.get_scope(agent("pat"), company.platform)["eal"])
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "second region half built",
        "half",
        control=base | {"progress": 0.5, "planned_for": on(company, days=500)},
    )
    assert int(out["effect"]["eal"]["after"]) < eal


# --- plans delivered in steps -----------------------------------------------------

STEPPED = {
    "name": "Second region",
    "factor": "frequency",
    "reduction": {"low": 0.9, "high": 0.99},
    "reliability": {"low": 0.9, "high": 0.99},
}


def stepped(company, key="steps", **extra):
    s = company.service
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "built in two halves",
        key,
        control=STEPPED | extra,
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
    return out


def expected(view, title="Regional outage") -> dict[int, int]:
    (row,) = [r for r in view["priced_risks"] if r["title"] == title]
    return {int(y): int(v) for y, v in row["expected_loss_in_year"].items()}


def test_each_step_of_a_plan_counts_from_its_own_date(company):
    s = company.service
    base = expected(s.get_horizon(agent("pat"), company.platform))
    out = stepped(
        company,
        planned_for=on(company, days=7 * 365),
        milestones=[{"on": on(company, days=int(2.5 * 365)), "share": 0.5}],
    )
    assert out["effect"]["eal"]["after"] == out["effect"]["eal"]["before"]
    assert out["control"]["milestones"] == [
        {"on": on(company, days=int(2.5 * 365)), "share": 0.5, "met": False}
    ]
    assert out["control"]["late_step"] is None
    view = s.get_horizon(agent("pat"), company.platform)
    money = expected(view)
    # Nothing today; half of it from year four; all of it from year eight.
    assert money[1] == base[1]
    assert 0.35 * base[5] < money[5] < 0.7 * base[5]
    assert money[10] < 0.2 * base[10]
    (dated,) = view["dated_changes"]
    assert dated["milestones"][0]["share"] == 0.5 and dated["late_step"] is None
    assert not [a for a in s.list_my_actions(agent("pat"))["actions"] if a["type"] == "update_plan"]

    # The first step's date passes with nothing recorded: it is late, and
    # nothing from it on counts, not even the plan's later completion.
    company.store.clock.now += timedelta(days=3 * 365)
    view = s.get_horizon(agent("pat"), company.platform)
    late = view["dated_changes"][0]["late_step"]
    assert late == {"on": dated["milestones"][0]["on"], "share": 0.5, "done": 0.0}
    assert view["dated_changes"][0]["overdue"] is False
    assert expected(view)[10] == pytest.approx(base[10], rel=0.02)
    (action,) = [
        a for a in s.list_my_actions(agent("pat"))["actions"] if a["type"] == "update_plan"
    ]
    assert action["step_due"] == late["on"] and action["share_due"] == 0.5
    (control,) = s.get_risk(agent("pat"), company.risks["outage"])["controls"]
    assert control["late_step"]["share"] == 0.5

    # Half recorded as done: the step is met, it counts today, and the rest
    # counts again from the plan's date.
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "first half live",
        "half",
        control_id=control["control_id"],
        control={"progress": 0.5},
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:half")
    view = s.get_horizon(agent("pat"), company.platform)
    money = expected(view)
    assert view["dated_changes"][0]["late_step"] is None
    assert view["dated_changes"][0]["milestones"][0]["met"] is True
    assert money[1] < 0.7 * base[1] and money[10] < 0.2 * base[10]
    assert not [a for a in s.list_my_actions(agent("pat"))["actions"] if a["type"] == "update_plan"]

    # In place: the steps have nothing left to say.
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "done",
        "done",
        control_id=control["control_id"],
        control={"planned_for": None},
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:done")
    (control,) = s.get_risk(agent("pat"), company.risks["outage"])["controls"]
    assert "milestones" not in control and control["planned_for"] is None
    assert s.verify()["consistent"]


def test_moving_a_late_plan_s_dates_counts_it_again(company):
    s = company.service
    stepped(
        company,
        planned_for=on(company, days=4 * 365),
        milestones=[{"on": on(company, days=200), "share": 0.3}],
    )
    company.store.clock.now += timedelta(days=300)
    base_after = s.get_horizon(agent("pat"), company.platform)
    assert base_after["dated_changes"][0]["late_step"] is not None
    (control,) = s.get_risk(agent("pat"), company.risks["outage"])["controls"]
    out = s.record_control(
        agent("pat"),
        company.risks["outage"],
        "replanned",
        "replan",
        control_id=control["control_id"],
        control={"milestones": [{"on": on(company, days=400), "share": 0.3}]},
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:replan")
    view = s.get_horizon(agent("pat"), company.platform)
    assert view["dated_changes"][0]["late_step"] is None
    assert expected(view)[10] < 0.2 * expected(base_after)[10]


def test_milestones_must_make_sense(company):
    s = company.service
    due = on(company, days=1000)
    for extra, word in (
        ({"milestones": [{"on": on(company, days=100), "share": 0.5}]}, "planned control"),
        ({"planned_for": due, "milestones": [{"on": due, "share": 0.5}]}, "before planned_for"),
        (
            {"planned_for": due, "milestones": [{"on": on(company, days=100), "share": 1}]},
            "between 0 and 1",
        ),
        (
            {
                "planned_for": due,
                "milestones": [
                    {"on": on(company, days=300), "share": 0.5},
                    {"on": on(company, days=200), "share": 0.7},
                ],
            },
            "date order",
        ),
        (
            {
                "planned_for": due,
                "milestones": [
                    {"on": on(company, days=200), "share": 0.5},
                    {"on": on(company, days=300), "share": 0.4},
                ],
            },
            "more done",
        ),
        ({"planned_for": due, "milestones": [{"on": "soon", "share": 0.5}]}, "a date"),
        ({"planned_for": due, "milestones": [{"date": due}]}, "{on, share}"),
        ({"planned_for": due, "milestones": "quarterly"}, "list"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(
                agent("pat"), company.risks["outage"], "x", "bad", control=STEPPED | extra
            )
        assert e.value.code == "invalid_input" and word in e.value.message, e.value.message


# --- things that cannot be undone ------------------------------------------------


def test_something_irreversible_happens_at_most_once(company):
    s = company.service
    common = {
        "frequency": {"low": 1.5, "high": 2.5},
        "magnitude": {"low": 900_000, "high": 1_100_000},
    }
    again = add_risk(s, "pat", company.platform, "Recurs", **common)
    once = add_risk(s, "pat", company.platform, "Cannot be undone", irreversible=True, **common)
    assert s.get_risk(agent("pat"), once)["irreversible"] is True
    # About two events a year against at most one.
    assert s.get_risk(agent("pat"), again)["events_per_year"] > 1.7
    assert s.get_risk(agent("pat"), once)["events_per_year"] < 1
    view = s.get_horizon(agent("pat"), company.platform)
    by = {r["title"]: r for r in view["priced_risks"]}
    # Having happened in year one, it has nothing left to lose in year ten.
    assert int(by["Cannot be undone"]["expected_loss_in_year"]["10"]) < 0.01 * int(
        by["Cannot be undone"]["expected_loss_in_year"]["1"]
    )
    assert int(by["Recurs"]["expected_loss_in_year"]["10"]) > 0.8 * int(
        by["Recurs"]["expected_loss_in_year"]["1"]
    )


def test_no_event_yet_is_not_evidence_about_something_irreversible(company):
    s = company.service
    final = add_risk(
        s,
        "pat",
        company.platform,
        "Permanent loss of trust",
        harm_class="integrity",
        frequency={"low": 0.01, "high": 0.05},
        irreversible=True,
    )
    other = add_risk(
        s,
        "pat",
        company.platform,
        "Recoverable lapse",
        harm_class="integrity",
        frequency={"low": 0.01, "high": 0.05},
    )
    company.store.clock.now += timedelta(days=400)
    s.tick()
    assert s.get_risk(agent("pat"), final)["evidence_count"] == 0
    assert s.get_risk(agent("pat"), other)["evidence_count"] >= 1
    (row,) = s.get_horizon(agent("pat"), company.platform)["harm_classes"]
    whole, final_part = row["chance_within"], row["of_which_cannot_be_undone"]
    assert 0 < final_part["10"] < whole["10"] and final_part["1"] < final_part["10"]
    flags = {r["title"]: r["irreversible"] for r in s.get_horizon(agent("pat"))["risks"]}
    assert flags == {"Permanent loss of trust": True, "Recoverable lapse": False}


# --- a defence that worsens something else ----------------------------------------


def test_a_control_can_make_another_risk_more_likely(company):
    s = company.service
    outage, leak = company.risks["outage"], company.risks["leak"]
    leak_before = s.get_risk(agent("dee"), leak)
    data_before = int(s.get_scope(agent("dee"), company.data)["eal"])
    out = s.record_control(
        agent("pat"),
        outage,
        "replicate everything to a second region",
        "rep",
        control={
            "name": "Second region",
            "factor": "frequency",
            "reduction": {"low": 0.5, "high": 0.7},
            "also_affects": [{"risk_id": leak, "frequency_multiplier": 1.5}],
        },
    )
    # The proposal says whose risk it raises before anyone accepts; the figures
    # go only to someone who may see that scope.
    (elsewhere,) = out["effect_elsewhere"]
    assert elsewhere["owner"] == "dee" and "title" not in elsewhere and "eal" not in elsewhere
    seen = s.record_control(
        agent("ceo"),
        outage,
        "the same, proposed from above",
        "rep-ceo",
        control={
            "name": "Second region (as the CEO sees it)",
            "factor": "frequency",
            "reduction": {"low": 0.5, "high": 0.7},
            "also_affects": [{"risk_id": leak, "frequency_multiplier": 1.5}],
        },
    )["effect_elsewhere"][0]
    assert seen["title"] == "Data leak"
    assert int(seen["eal"]["after"]) > int(seen["eal"]["before"]) == data_before
    assert int(out["effect"]["eal"]["after"]) < int(out["effect"]["eal"]["before"])
    # It raises Dee's risk, so Pat's acceptance alone does not put it in place.
    assert out["also_awaiting"] == [{"scope": "Data", "owner": "dee"}]
    part = s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:rep")
    assert part["status"] == "pending" and part["accepted_for"] == ["Platform"]
    assert part["still_needs"] == [{"scope": "Data", "owner": "dee"}]
    assert s.get_risk(agent("dee"), leak)["events_per_year"] == leak_before["events_per_year"]
    # Pat has answered; it now waits on Dee, who is shown what it is.
    assert out["proposal_id"] not in [
        a.get("proposal_id") for a in s.list_my_actions(agent("pat"))["actions"]
    ]
    (asked,) = [
        a
        for a in s.list_my_actions(agent("dee"))["actions"]
        if a.get("proposal_id") == out["proposal_id"]
    ]
    assert asked["type"] == "decide_proposal" and asked["accepted_for"] == ["Platform"]
    assert asked["control"]["also_affects"][0]["risk_id"] == leak
    done = s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "worth it", "ok:dee")
    assert done["status"] == "accepted"
    leak_after = s.get_risk(agent("dee"), leak)
    assert leak_after["events_per_year"] == pytest.approx(
        1.5 * leak_before["events_per_year"], rel=0.15
    )
    # What Dee believes about her risk has not changed; what happens to it has,
    # and her view of it says why.
    assert leak_after["estimate"] == leak_before["estimate"]
    assert leak_after["affected_by_controls"] == [
        {
            "control": "Second region",
            "on_risk": "Regional outage",
            "owner": "pat",
            "frequency_multiplier": 1.5,
            "planned_for": None,
        }
    ]
    assert int(s.get_scope(agent("dee"), company.data)["eal"]) > data_before
    assert s.verify()["consistent"]


def test_a_planned_control_carries_its_side_effect_with_it(company):
    s = company.service
    outage, leak = company.risks["outage"], company.risks["leak"]
    before = s.get_horizon(agent("dee"), company.data)["money"]
    out = s.record_control(
        agent("pat"),
        outage,
        "planned replication",
        "rep",
        control={
            "name": "Second region",
            "factor": "frequency",
            "reduction": {"low": 0.5, "high": 0.7},
            "planned_for": on(company, days=500),
            "progress": 0.5,
            "also_affects": [{"risk_id": leak, "frequency_multiplier": 3.0}],
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:rep")
    s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "ok", "ok:rep:dee")
    after = s.get_horizon(agent("dee"), company.data)["money"]
    # Half done: half the side effect today (twice as often); all of it later (three times).
    now = int(after["expected_loss_in_year"]["1"]) / int(before["expected_loss_in_year"]["1"])
    later = int(after["expected_loss_in_year"]["5"]) / int(before["expected_loss_in_year"]["5"])
    assert now == pytest.approx(2.0, rel=0.15) and later == pytest.approx(3.0, rel=0.15)
    assert after["expected_loss_in_year"]["1"] == s.get_scope(agent("dee"), company.data)["eal"]


def test_a_side_effect_names_another_real_risk(company):
    s = company.service
    base = {"name": "c", "factor": "frequency", "reduction": {"low": 0.4, "high": 0.6}}
    for effects in (
        [{"risk_id": company.risks["outage"], "frequency_multiplier": 2}],  # itself
        [{"risk_id": "risk_nope", "frequency_multiplier": 2}],
        [{"risk_id": company.risks["leak"], "frequency_multiplier": 0}],
        [{"risk_id": company.risks["leak"], "frequency_multiplier": 2}] * 2,
        "leak",
    ):
        with pytest.raises(AletheiaError) as e:
            s.record_control(
                agent("pat"),
                company.risks["outage"],
                "x",
                "bad",
                control=base | {"also_affects": effects},
            )
        assert "also_affects" in e.value.message


def side_effect(company, key, multiplier=1.5, who="pat"):
    return company.service.record_control(
        agent(who),
        company.risks["outage"],
        "replicate everything",
        key,
        control={
            "name": f"Second region {key}",
            "factor": "frequency",
            "reduction": {"low": 0.5, "high": 0.7},
            "also_affects": [
                {"risk_id": company.risks["leak"], "frequency_multiplier": multiplier}
            ],
        },
    )


def test_the_owner_whose_risk_it_raises_can_refuse(company):
    s = company.service
    before = s.get_risk(agent("pat"), company.risks["outage"])["events_per_year"]
    out = side_effect(company, "a")
    # Either owner can answer first, and one refusal ends it.
    assert s.decide_proposal(agent("dee"), out["proposal_id"], "reject", "no", "no")["status"] == (
        "rejected"
    )
    with pytest.raises(AletheiaError) as e:
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "late")
    assert e.value.code == "conflict"
    assert s.get_risk(agent("pat"), company.risks["outage"])["events_per_year"] == before
    # Someone with no part in it cannot answer.
    out = side_effect(company, "b")
    with pytest.raises(AletheiaError) as e:
        s.decide_proposal(agent("rita"), out["proposal_id"], "accept", "ok", "rita")
    assert e.value.code == "not_permitted_for_tier"
    # It is taken or left as it stands.
    with pytest.raises(AletheiaError) as e:
        s.decide_proposal(
            agent("dee"), out["proposal_id"], "amend", "ok", "am", amendments={"name": "x"}
        )
    assert "as it stands" in e.value.message


def test_the_owner_above_both_can_settle_it(company):
    s = company.service
    out = side_effect(company, "a")
    (asked,) = [
        a for a in s.list_my_actions(agent("ceo"))["actions"] if a["type"] == "decide_proposal"
    ]
    assert {n["owner"] for n in asked["still_needs"]} == {"pat", "dee"}
    done = s.decide_proposal(agent("ceo"), out["proposal_id"], "accept", "decided", "ceo")
    assert done["status"] == "accepted"
    assert s.get_risk(agent("dee"), company.risks["leak"])["affected_by_controls"]
    assert s.verify()["consistent"]


def test_lowering_someone_elses_risk_needs_only_your_own_owner(company):
    s = company.service
    out = side_effect(company, "a", multiplier=0.5)
    assert out["also_awaiting"] == []
    assert (
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok")["status"]
        == "accepted"
    )


# --- exposure that was not created evenly ----------------------------------------


def test_coverage_follows_when_the_exposure_was_created(company):
    """The clock reads December 2026. Exposure lasts six years, and the control
    has been in place since the start of 2025: two of the six years."""
    s = company.service

    def covers(by_year, key):
        risk_id = add_risk(
            s,
            "pat",
            company.platform,
            f"Recorded traffic {key}",
            origin="exogenous",
            arises_from=None,
            frequency={"low": 0.01, "high": 0.04},
            magnitude={"low": 1_000_000, "high": 50_000_000},
            drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 2}],
            exposure_lasts_years=6,
            exposure_by_year=by_year,
        )
        out = record(company, risk_id, key, from_now_on=True, in_place_since="2025-01-01")
        return out["control"]["covers_share_of_exposure_now"], risk_id

    even, _ = covers(None, "even")
    assert even == pytest.approx(1.94 / 6, abs=0.02)
    # Most of what matters was recorded in 2022, before the control: it covers less.
    early, risk_id = covers({2022: 5}, "early")
    assert early == pytest.approx(1.94 / 10, abs=0.02)
    # Most of it was recorded in 2026, after the control: it covers more.
    late, _ = covers({"2026": 5}, "late")
    assert late == pytest.approx((1 + 0.94 * 5) / (4.06 + 1 + 0.94 * 5), abs=0.03)
    assert early < even < late
    assert s.get_risk(agent("pat"), risk_id)["exposure_by_year"] == {2022: 5.0}
    assert s.verify()["consistent"]
    with pytest.raises(AletheiaError):
        covers({2022: -1}, "bad")


# --- loss to others over the horizon ----------------------------------------------


def test_loss_to_others_is_carried_over_the_horizon(company):
    s = company.service
    assert s.get_horizon(agent("pat"), company.platform)["loss_to_others"] is None
    arrival(company, persistent=True)
    add_risk(
        s,
        "pat",
        company.platform,
        "Recorded traffic is read",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.1, "high": 0.6},
        magnitude={"low": 1_000_000, "high": 5_000_000},
        drivers=[{"driver_id": "drv_arrival", "requires": True}],
        loss_to_others={"low": 20_000_000, "high": 200_000_000},
    )
    add_risk(
        s,
        "pat",
        company.platform,
        "A forged release cannot be recalled",
        harm_class="integrity",
        irreversible=True,
        frequency={"low": 0.01, "high": 0.03},
        loss_to_others={"low": 50_000_000, "high": 500_000_000},
    )
    view = s.get_horizon(agent("pat"), company.platform)
    others = view["loss_to_others"]
    year = {int(y): int(v) for y, v in others["expected_loss_in_year"].items()}
    tail = {int(y): int(v) for y, v in others["tail_loss_in_year"].items()}
    total = {int(y): int(v) for y, v in others["expected_loss_to_date"].items()}
    # The first year is what the scope shows today.
    scope = s.get_scope(agent("pat"), company.platform)["loss_to_others"]
    assert str(year[1]) == scope["eal"] and str(tail[1]) == scope["tail"]
    # It grows as the condition it waits on arrives, and it adds up.
    assert year[10] > 2 * year[1] and tail[10] > tail[1]
    assert total[1] == year[1] and total[10] > total[5] > total[1]
    # It is beside the company's own figures and under no limit.
    own = {int(y): int(v) for y, v in view["money"]["expected_loss_in_year"].items()}
    assert year[10] > own[10]
    assert "over_the_yearly_limit" not in others


def lasting(company, key, **extra):
    company.service.set_driver(
        person("rita"),
        {"id": "drv_arrival", "name": "A downturn", "probability": 0.2} | extra,
        "test",
        key,
    )


def test_a_driver_that_tends_to_stay_is_present_in_more_of_the_later_years(company):
    s = company.service
    lasting(company, "plain")
    plain = present(company)
    assert plain[5] == pytest.approx(0.2, abs=0.03)
    lasting(company, "stays", stays=0.6)
    held = present(company)
    # Nothing about the next 12 months changes.
    assert held[1] == plain[1]
    # Held over with a chance of 0.6, or else drawn afresh: 0.2 + 0.8 x 0.6 x the year before.
    assert held[5] == pytest.approx(0.375, abs=0.04)
    assert held[10] == pytest.approx(0.2 / 0.52, abs=0.04)
    view = s.get_horizon(agent("pat"), company.platform)
    (driver,) = [d for d in view["drivers"] if d["driver_id"] == "drv_arrival"]
    assert driver["tends_to_stay"] is True and driver["persistent"] is False
    assert s.get_driver(agent("pat"), "drv_arrival")["stays"] == 0.6

    # It lasts in runs: present this year is likelier where it was last year.
    from aletheia import exposure as exp

    state = company.store.read()
    first = exp.World(state, 1, None, lambda rid: ())
    second = exp.World(state, 2, first, lambda rid: ())
    was, now = first.driver("drv_arrival"), second.driver("drv_arrival")
    assert now[was].mean() > 0.6 and now[~was].mean() == pytest.approx(0.2, abs=0.04)

    # As a range it is a belief: the same on average, drawn once for a future.
    lasting(company, "range", stays_range={"low": 0.4, "high": 0.8})
    ranged = present(company)
    assert ranged[1] == plain[1] and ranged[5] == pytest.approx(0.375, abs=0.05)
    assert s.get_driver(agent("pat"), "drv_arrival")["stays"] == {
        "low": 0.4, "high": 0.8, "confidence": 0.9,
    }  # fmt: skip
    for bad in (
        {"stays": 0.5, "stays_range": {"low": 0.2, "high": 0.4}},
        {"stays": 0.5, "persistent": True},
        {"stays": 1.0},
        {"stays_range": {"low": 0.5, "high": 1.5}},
    ):
        with pytest.raises(AletheiaError) as e:
            lasting(company, f"bad:{sorted(bad)}", **bad)
        assert e.value.code == "invalid_input"
    assert s.verify()["consistent"]


def test_how_long_a_band_lasts_can_be_held_as_a_belief(company):
    from aletheia import exposure as exp
    from tests.test_conditions import condition

    s = company.service
    condition(company, "fixed")  # stays 0.6

    def second_year():
        state = company.store.read()
        first = exp.World(state, 1, None, lambda rid: ())
        second = exp.World(state, 2, first, lambda rid: ())
        return first.band("cond_staffing"), second.band("cond_staffing")

    was, now = second_year()
    fixed = (was == now).mean()
    condition(company, "ranged", stays_range={"low": 0.3, "high": 0.9})
    was2, now2 = second_year()
    assert (was2 == was).all()  # the first year is what it was
    # About as often the same band as with the middle of the range.
    assert (was2 == now2).mean() == pytest.approx(fixed, abs=0.06)
    assert s.get_condition(agent("rita"), "cond_staffing")["chance_a_band_holds_a_year"] == {
        "low": 0.3, "high": 0.9, "confidence": 0.9,
    }  # fmt: skip
    with pytest.raises(AletheiaError):
        condition(company, "bad", stays_range={"low": 0.3, "high": 1.9})
