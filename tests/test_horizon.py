"""The longer view: intangible harms over 1, 5 and 10 years (DESIGN 5.6)."""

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
