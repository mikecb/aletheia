"""The dependence bracket: how much of a tail rests on what is said to move
together, and the record of what did (DESIGN 10.12)."""

import pytest

from aletheia.model import AletheiaError
from tests.conftest import add_risk, agent, person

SHARED = [{"driver_id": "drv_recession", "frequency_multiplier": 8.0}]


def linked(company, title, scope=None, owner="pat"):
    return add_risk(
        company.service, owner, scope or company.platform, title,
        origin="exogenous", arises_from=None, drivers=SHARED,
    )  # fmt: skip


def money(view, which, what="tail"):
    return int(view["views"][which][what])


def test_with_no_shared_cause_there_is_nothing_to_rank(company):
    s = company.service
    view = s.get_dependence(agent("pat"), company.platform)
    # One risk has the driver, so nothing is shared through it.
    assert view["causes"] == [] and view["pairs"] == [] and view["incidents"] == []
    assert {r["title"] for r in view["sharing_nothing"]["risks"]} == {
        "Regional outage",
        "Supplier compromise",
    }
    assert view["risks"] == 2 and view["tail_level"] == 0.95 and view["further_level"] == 0.99
    assert view["further_trials"] == 20  # of 2,000 simulated years
    # The same risks, so the same expected loss, whatever they share.
    assert (
        money(view, "nothing_shared", "expected_loss")
        == money(view, "as_specified", "expected_loss")
        == money(view, "all_together", "expected_loss")
    )
    assert money(view, "all_together") >= money(view, "as_specified")
    # As specified is the scope's own figure, before its allowance.
    assert money(view, "as_specified") == int(s.get_scope(agent("pat"), company.platform)["tail"])


def test_a_shared_driver_is_ranked_by_what_it_adds_to_the_tail(company):
    s = company.service
    a, b = linked(company, "Lender pulls a line"), linked(company, "Customers default")
    view = s.get_dependence(agent("pat"), company.platform)
    apart, spec = money(view, "nothing_shared"), money(view, "as_specified")
    assert apart < spec <= money(view, "all_together")
    assert view["tail_from_sharing"] == pytest.approx(1 - apart / spec, abs=1e-5)
    (cause,) = view["causes"]
    assert (cause["kind"], cause["id"], cause["name"]) == ("driver", "drv_recession", "Recession")
    # The fixture's own supplier risk has the driver too.
    assert cause["risks"] == 3 and cause["record"] == {"events_saying": 0, "present_in": 0}
    assert int(cause["adds"]) > 0 and int(cause["tail_without"]) == spec - int(cause["adds"])
    assert int(cause["adds_further"]) > 0
    # The two move together more often than chance would have it.
    pair = next(
        p for p in view["pairs"] if {r["risk_id"] for r in p["risks"]} == {a, b}
    )  # fmt: skip
    assert pair["both_in_a_year"] > pair["by_chance"] > 0
    assert [r["title"] for r in view["sharing_nothing"]["risks"]] == ["Regional outage"]
    # Nothing is drawn afresh: the same question has the same answer.
    assert s.get_dependence(agent("pat"), company.platform) == view
    # And no measure anyone is held to has moved.
    assert int(s.get_scope(agent("pat"), company.platform)["tail"]) == spec


def test_decoupling_a_cause_leaves_each_risk_as_it_was(company):
    from aletheia import exposure as exp

    a = linked(company, "Lender pulls a line")
    linked(company, "Customers default")
    state = company.store.read()
    as_is = exp.Trials(state).risk(a)
    apart = exp.Trials(state, variant=exp.Variant(decouple=("driver", "drv_recession"))).risk(a)
    unnamed = exp.Trials(state, variant=exp.Variant(unnamed=(0.1, 3.0))).risk(a)
    # The driver is present in as many of the risk's years, in other years.
    assert as_is.events.sum() != 0 and (as_is.events != apart.events).any()
    assert apart.events.mean() == pytest.approx(as_is.events.mean(), rel=0.1)
    # The unnamed cause is scaled to leave the risk's frequency where it was.
    assert unnamed.events.mean() == pytest.approx(as_is.events.mean(), rel=0.1)
    assert (unnamed.events != as_is.events).any()


def test_an_unnamed_cause_widens_the_tail_and_can_be_tried_at_other_sizes(company):
    s = company.service
    linked(company, "Lender pulls a line")
    view = s.get_dependence(agent("ceo"), company.root)
    assert view["unnamed_cause"] == {"probability": 0.1, "multiplier": 3.0}
    assert view["risks"] == 4  # the company's, with Data's
    assert money(view, "with_unnamed_cause") > money(view, "as_specified")
    assert money(view, "with_unnamed_cause", "expected_loss") == pytest.approx(
        money(view, "as_specified", "expected_loss"), rel=0.1
    )
    none = s.get_dependence(agent("ceo"), company.root, unnamed_multiplier=1)
    assert none["views"]["with_unnamed_cause"] == none["views"]["as_specified"]
    more = s.get_dependence(agent("ceo"), company.root, 0.05, 10)
    assert more["unnamed_cause"] == {"probability": 0.05, "multiplier": 10.0}
    assert money(more, "with_unnamed_cause", "tail_further") > money(view, "with_unnamed_cause")
    for bad in ({"unnamed_probability": 0}, {"unnamed_probability": 1}, {"unnamed_multiplier": 0.5},
                {"unnamed_multiplier": 101}, {"unnamed_probability": True}):  # fmt: skip
        with pytest.raises(AletheiaError) as e:
            s.get_dependence(agent("ceo"), company.root, **bad)
        assert e.value.code == "invalid_input"


def test_who_may_see_it_is_who_may_see_the_scope(company):
    s = company.service
    assert s.get_dependence(agent("pat"))["scope"]["id"] == company.platform  # your own
    with pytest.raises(AletheiaError) as e:
        s.get_dependence(agent("pat"), company.data)
    assert e.value.code == "not_found"


def report(s, risk, key, **more):
    return s.report_loss_event(
        person("pat"), "loss", "2026-11-20", "it happened", "seen", key, risk_id=risk,
        cost=50_000, **more,
    )["event_id"]  # fmt: skip


def test_a_loss_records_its_incident_and_the_drivers_present(company):
    s = company.service
    a, b = linked(company, "Lender pulls a line"), linked(company, "Customers default")
    before = s.get_risk(agent("pat"), a)["eal"]
    driver = company.store.read().drivers["drv_recession"]
    first = report(s, a, "l1", incident="INC-2041", drivers_present=["drv_recession"])
    second = report(s, b, "l2", incident="INC-2041", drivers_present=[])
    third = report(s, b, "l3")  # says nothing about either
    events = {e["event_id"]: e for e in s.list_losses(person("pat"))["loss_events"]}
    assert events[first]["incident"] == "INC-2041" and events[first]["same_incident"] == [second]
    assert events[first]["drivers_present"] == ["drv_recession"]
    assert events[second]["drivers_present"] == []  # none was, which is not "not said"
    assert events[third]["incident"] is None and events[third]["drivers_present"] is None
    assert events[third]["same_incident"] == []

    view = s.get_dependence(agent("pat"), company.platform)
    (incident,) = view["incidents"]
    assert incident["incident"] == "INC-2041" and incident["events"] == sorted([first, second])
    assert {r["risk_id"] for r in incident["risks"]} == {a, b}
    (cause,) = view["causes"]
    assert cause["record"] == {"events_saying": 2, "present_in": 1}
    # A record, and nothing more: the loss moved the estimate as any loss
    # does, and what it says of drivers moved no driver.
    assert s.get_risk(agent("pat"), a)["eal"] != before
    assert company.store.read().drivers["drv_recession"] == driver

    for bad in ({"incident": "has spaces"}, {"incident": ""}, {"incident": "x" * 65},
                {"drivers_present": ["drv_nobody"]}, {"drivers_present": "drv_recession"}):  # fmt: skip
        with pytest.raises(AletheiaError) as e:
            report(s, a, f"bad:{bad}", **bad)
        assert e.value.code == "invalid_input"


def test_a_condition_two_risks_share_is_a_cause_too(company):
    from tests.test_conditions import condition

    s = company.service
    condition(company)  # unmeasured, so its band differs from one simulated year to another
    for key in ("outage", "supplier"):
        out = s.propose_risk_change(
            agent("pat"), company.risks[key], "staffing drives it", f"link:{key}",
            changes={"conditions": [{"condition_id": "cond_staffing",
                                     "multipliers": {"stretched": 4, "critical": 12}}]},
        )  # fmt: skip
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
    view = s.get_dependence(agent("pat"), company.platform)
    (cause,) = view["causes"]
    assert (cause["kind"], cause["id"]) == ("condition", "cond_staffing")
    assert cause["name"] == "Operations staffing against plan" and cause["risks"] == 2
    assert cause["record"] is None  # the record is of drivers
    assert int(cause["adds"]) > 0 and view["sharing_nothing"]["risks"] == []
    assert money(view, "nothing_shared") < money(view, "as_specified")
