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
        (driver,) = view["drivers"]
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


def test_only_what_you_can_see_and_only_intangible_harm(company):
    s = company.service
    view = s.get_horizon(agent("pat"))  # your own scope; nothing intangible in it
    assert view["scope"]["name"] == "Platform" and view["years"] == [1, 5, 10]
    assert view["harm_classes"] == [] and view["risks"] == [] and view["drivers"] == []
    with pytest.raises(AletheiaError) as e:
        s.get_horizon(agent("pat"), company.data)
    assert e.value.code == "not_found"
