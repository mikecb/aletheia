"""Outages priced by tier (DESIGN 10.10, step 1): the price of an hour down
for each tier, a loss that names what was down and for how long, and the
cost offered to whoever confirms it."""

import pytest

from aletheia import connectors
from aletheia.state import fold
from tests.conftest import agent, person
from tests.test_calibration import err, report
from tests.test_horae_feeds import line
from tests.test_nomos_catalog import catalog  # noqa: F401
from tests.test_nomos_feeds import publisher  # noqa: F401
from tests.test_web import Browser, idp  # noqa: F401

PRICE = {"low": 10_000, "high": 40_000}  # the geometric middle is 20,000


@pytest.fixture
def priced(company, catalog):  # noqa: F811
    """sys_A (Payments) is tier 1, priced; sys_B (Ledger) is tier 2, not."""
    out = company.service.set_tier_price(person("rita"), "tier_1", PRICE, "BIA 2026", "p1")
    assert out["per_hour"]["low"] == "10000" and out["was"] is None
    return company


def test_the_risk_function_prices_a_tier_in_person(company, catalog):  # noqa: F811
    s = company.service
    assert err(s.set_tier_price, agent("rita"), "tier_1", PRICE, "r", "k").code == (
        "not_permitted_for_tier"
    )
    assert err(s.set_tier_price, person("pat"), "tier_1", PRICE, "r", "k").code == (
        "not_permitted_for_tier"
    )
    assert err(s.set_tier_price, person("rita"), "tier_9", PRICE, "r", "k").code == "invalid_input"
    for bad in ({"low": 0, "high": 5}, {"low": 9, "high": 3}, {"low": 1, "high": float("inf")}):
        assert err(s.set_tier_price, person("rita"), "tier_1", bad, "r", "k").code == (
            "invalid_input"
        )
    view = s.list_systems(agent("pat"))
    assert view["tier_prices"] == {} and view["tiers_not_priced"] == ["tier_1", "tier_2", "tier_3"]

    s.set_tier_price(person("rita"), "tier_1", PRICE, "BIA 2026", "p1")
    again = s.set_tier_price(person("rita"), "tier_1", PRICE | {"high": 50_000}, "Revised", "p2")
    assert again["was"]["high"] == "40000" and again["per_hour"]["high"] == "50000"
    view = s.list_systems(agent("pat"))
    systems = {x["system_id"]: x for x in view["systems"]}
    assert systems["sys_A"]["hour_down_costs"]["high"] == "50000"
    assert systems["sys_A"]["hour_down_costs"]["set_by"] == "rita"
    assert systems["sys_B"]["hour_down_costs"] is None  # tier 2 has no price
    assert view["tiers_not_priced"] == ["tier_2", "tier_3"]
    assert s.verify()["consistent"]
    assert fold(company.store.entries()).tier_prices["tier_1"].per_hour.high == 50_000


def test_a_loss_with_hours_and_no_cost_is_offered_one_and_counts_as_confirmed(priced):
    s, rid = priced.service, priced.risks["outage"]
    before = s.get_risk(agent("pat"), rid)
    out = report(priced, agent("pat"), "o1", risk_id=rid, system="sys_A", hours=3)
    assert out["outcome"] == "pending_confirmation"
    assert out["offered_cost"] | {"how": ""} == {
        "low": "30000", "middle": "60000", "high": "120000", "tier": "tier_1",
        "per_hour": {"low": "10000", "high": "40000"}, "hours": 3.0, "how": "",
    }  # fmt: skip
    # An offer moves nothing.
    assert s.get_risk(agent("pat"), rid) == before
    (item,) = s.list_my_actions(agent("pat"))["actions"]
    assert item["cost"] is None and item["offered_cost"]["middle"] == "60000"
    assert item["system"]["name"] == "Payments" and item["hours"] == 3

    done = s.decide_loss(person("pat"), out["event_id"], cost_from_tier=True)
    assert done["cost"] == "60000" and done["cost_from"]["tier"] == "tier_1"
    (event,) = s.list_losses(agent("pat"))["loss_events"]
    assert event["cost"] == "60000" and event["offered_cost"] is None
    assert event["cost_from"]["per_hour"] == {"low": 10_000, "high": 40_000}
    after = s.get_risk(agent("pat"), rid)
    assert after["evidence_count"] == before["evidence_count"] + 2  # frequency and magnitude
    # A later change of price does not move a cost already confirmed.
    s.set_tier_price(person("rita"), "tier_1", {"low": 1, "high": 2}, "Wrong", "p2")
    assert s.list_losses(agent("pat"))["loss_events"][0]["cost"] == "60000"
    assert s.verify()["consistent"]


def test_the_cost_that_counts_is_the_one_confirmed(priced):
    s, rid = priced.service, priced.risks["outage"]
    offered = report(priced, agent("pat"), "o1", risk_id=rid, system="sys_A", hours=3)
    done = s.decide_loss(person("pat"), offered["event_id"], cost=75_000)
    assert done["cost"] == "75000" and done["cost_from"] is None

    # A loss with its own cost is offered nothing, and keeps it unless the
    # person confirming knows better.
    own = report(priced, agent("pat"), "o2", risk_id=rid, system="sys_A", hours=3, cost=5_000)
    assert "offered_cost" not in own
    assert err(s.decide_loss, person("pat"), own["event_id"], cost_from_tier=True).code == (
        "invalid_input"
    )
    assert s.decide_loss(person("pat"), own["event_id"])["status"] == "confirmed"
    third = report(priced, agent("pat"), "o3", risk_id=rid, cost=5_000)
    assert s.decide_loss(person("pat"), third["event_id"], cost=9_000)["cost"] == "9000"
    costs = {e["cost"] for e in s.list_losses(agent("pat"))["loss_events"]}
    assert costs == {"75000", "5000", "9000"}

    e = report(priced, agent("pat"), "o4", risk_id=rid, system="sys_A", hours=1)["event_id"]
    assert err(s.decide_loss, person("pat"), e, "reject", cost=5).code == "invalid_input"
    assert err(s.decide_loss, person("pat"), e, cost=-1).code == "invalid_input"
    assert err(s.decide_loss, person("pat"), e, cost=5, cost_from_tier=True).code == (
        "invalid_input"
    )
    assert s.verify()["consistent"]


def test_nothing_is_offered_without_a_price_hours_or_a_loss(priced):
    s, rid = priced.service, priced.risks["outage"]
    no_price = report(priced, agent("pat"), "n1", risk_id=rid, system="sys_B", hours=3)
    no_hours = report(priced, agent("pat"), "n2", risk_id=rid, system="sys_A")
    near = report(priced, agent("pat"), "n3", risk_id=rid, system="sys_A", hours=3,
                  kind="near_miss")  # fmt: skip
    for out in (no_price, no_hours, near):
        assert "offered_cost" not in out
        assert err(s.decide_loss, person("pat"), out["event_id"], cost_from_tier=True).code == (
            "invalid_input"
        )
    assert err(s.decide_loss, person("pat"), near["event_id"], cost=5).code == "invalid_input"
    assert err(report, priced, agent("pat"), "n4", risk_id=rid, hours=3).code == "invalid_input"
    assert err(report, priced, agent("pat"), "n5", risk_id=rid, system="sys_Z").code == (
        "invalid_input"
    )
    for hours in (0, -1, 9000, float("nan")):
        assert err(report, priced, agent("pat"), "n6", risk_id=rid, system="sys_A",
                   hours=hours).code == "invalid_input"  # fmt: skip


def test_a_person_reporting_may_take_the_offer_at_once(priced):
    s, rid = priced.service, priced.risks["outage"]
    assert err(report, priced, agent("pat"), "a1", risk_id=rid, system="sys_A", hours=2,
               cost_from_tier=True).code == "invalid_input"  # fmt: skip
    out = report(priced, person("pat"), "a2", risk_id=rid, system="sys_A", hours=2,
                 cost_from_tier=True)  # fmt: skip
    assert out["outcome"] == "applied" and out["cost"] == "40000"
    assert "offered_cost" not in out
    # Without it the report counts as before, with no cost, and says what was offered.
    plain = report(priced, person("pat"), "a3", risk_id=rid, system="sys_A", hours=2)
    assert plain["outcome"] == "applied" and plain["offered_cost"]["how"].startswith("Not taken")
    events = {e["event_id"]: e for e in s.list_losses(agent("pat"))["loss_events"]}
    assert events[plain["event_id"]]["cost"] is None
    assert events[plain["event_id"]]["offered_cost"] is None
    assert s.verify()["consistent"]


def test_an_anomaly_says_how_long_it_lasted_and_its_systems_tier(priced):
    s = priced.service
    lines = [line(1, "upsert", "open", system="sys_A"), line(2, "retire", "closed", system="sys_A"),
             line(3, "upsert", "open", n=9, system="sys_B"),
             line(4, "upsert", "open", n=10, system=None)]  # fmt: skip
    signals, _ = connectors.horae_anomalies(lines)
    assert "Lasted: 0.75 hours" in signals[1]["body"] and "Lasted" not in signals[0]["body"]
    s.ingest("horae", priced.platform, signals)
    bodies = {k.split(":", 1)[1]: v.body for k, v in priced.store.read().signals.items()}
    assert (
        "System sys_A (Payments) is tier_1; a loss that names it and its hours down is "
        in (bodies["horae:default:anomaly:412:closed"])
    )
    assert (
        "System sys_B (Ledger) is tier_2; its tier has no price."
        in (bodies["horae:default:anomaly:9:open"])
    )
    assert "is tier" not in bodies["horae:default:anomaly:10:open"]


def test_the_approvals_page_offers_the_cost_and_takes_one(priced, idp):  # noqa: F811
    s, rid = priced.service, priced.risks["outage"]
    browser = Browser(priced, idp)
    first = report(priced, agent("pat"), "w1", risk_id=rid, system="sys_A", hours=3)
    second = report(priced, agent("pat"), "w2", risk_id=rid, system="sys_A", hours=3,
                    summary="another")  # fmt: skip
    browser.sign_in("pat")
    page = browser.client.get("/approvals").text
    assert "Payments (tier 1)" in page and "was down for 3 hour(s)" in page
    assert "30,000 to 120,000" in page and "Confirm at 60,000</button>" in page

    def post(event, **data):
        return browser.client.post(
            f"/losses/{event['event_id']}", data={"csrf": browser.csrf(), **data}
        ).headers["location"]

    assert "at%20a%20cost%20of%2060%2C000" in post(first, decision="confirm_offered")
    assert "not%20a%20number" in post(second, decision="confirm", cost="lots")
    assert "at%20a%20cost%20of%2081%2C500" in post(second, decision="confirm", cost="81,500")
    costs = {e["cost"] for e in s.list_losses(agent("pat"))["loss_events"]}
    assert costs == {"60000", "81500"}


def test_the_tool_takes_the_system_and_hours(priced):
    from aletheia.model import Principal
    from aletheia.tools import build_server
    from tests.test_tools import tool

    out = tool(build_server(priced.service, Principal(id="pat")), "report_loss_event", kind="loss",
               occurred_on=priced.store.clock.now.date().isoformat(), summary="down",
               rationale="seen", idempotency_key="t1", risk_id=priced.risks["outage"],
               system="sys_A", hours=1.5)  # fmt: skip
    assert out["offered_cost"]["middle"] == "30000"


# --- step 2: the tier where nothing else orders --------------------------------


def test_a_tier_1_system_no_risk_names_is_an_action_for_the_risk_function(company, catalog):  # noqa: F811
    s = company.service

    def unnamed(who):
        return [
            a["system_id"]
            for a in s.list_my_actions(agent(who))["actions"]
            if a["type"] == "name_risks_for_system"
        ]

    # sys_A is tier 1; sys_B is tier 2; sys_C is retired.
    assert unnamed("rita") == ["sys_A"]
    assert unnamed("pat") == [] and unnamed("ceo") == []
    (item,) = [
        a for a in s.list_my_actions(agent("rita"))["actions"]
        if a["type"] == "name_risks_for_system"
    ]  # fmt: skip
    assert item["title"] == "Payments" and item["tier"] == "tier_1"
    assert item["owner_email"] == "olu@example.test"

    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "runs there", "sys", changes={"systems": ["sys_A"]}
    )
    assert unnamed("rita") == ["sys_A"]  # proposed is not named
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "sys-ok")
    assert unnamed("rita") == []


def test_unmet_obligations_are_listed_most_critical_first(company, catalog):  # noqa: F811
    s = company.service
    rows = [
        {
            "system": system,
            "sub_control": "sc_x",
            "statement": "Do it",
            "type": None,
            "owner": None,
            "common_control": None,
            "basis": None,
            "effective_from": None,
            "provisional": False,
            "exception": None,
            "frameworks": [],
            "status": "active",
            "retired_at": None,
        }  # fmt: skip
        for system in ("sys_B", "sys_Z", "sys_A")  # tier 2, not in the catalog, tier 1
    ]
    s.record_obligations("pallas", "expected-controls", rows)
    listed = [
        (a["system"], a["tier"])
        for a in s.list_my_actions(agent("rita"))["actions"]
        if a["type"] == "meet_obligations"
    ]
    assert listed == [("sys_A", "tier_1"), ("sys_B", "tier_2"), ("sys_Z", None)]


# --- step 3: outages check the tier --------------------------------------------

LOW = {"low": 100, "high": 400}  # tier 3: a hundredth of tier 1


@pytest.fixture
def two_prices(priced):
    priced.service.set_tier_price(person("rita"), "tier_3", LOW, "BIA 2026", "p3")
    return priced


def outage(company, key, cost, hours=2, system="sys_A", **kw):
    """A confirmed outage of a system at a cost somebody knew."""
    return report(company, person("pat"), key, risk_id=company.risks["outage"], system=system,
                  hours=hours, cost=cost, **kw)  # fmt: skip


def flagged(company, who="rita"):
    return {
        a["system_id"]: a["tier_evidence"]
        for a in company.service.list_my_actions(agent(who))["actions"]
        if a["type"] == "review_system_tier"
    }


def notes(company, kind="tier"):
    return [n for n in company.store.read().notifications.values() if n.kind == kind]


def test_outages_that_cost_what_another_tier_does_flag_the_system(two_prices):
    s = two_prices.service
    # Payments is tier 1 (10,000 to 40,000 an hour); these cost 150 and 250 an hour.
    outage(two_prices, "x1", 300)
    assert flagged(two_prices) == {} and notes(two_prices) == []  # one outage is not enough
    second = outage(two_prices, "x2", 500)
    (found,) = flagged(two_prices).values()
    assert found["asserted"] == "tier_1" and found["suggests"] == "tier_3"
    assert found["outages"] == 2 and found["since"] is None and len(found["events"]) == 2
    assert second["outcome"] == "applied"
    assert flagged(two_prices, "pat") == {}  # the risk function's to review

    # The owner and the risk function are told, once.
    told = {n.to: n for n in notes(two_prices)}
    assert set(told) == {"olu@example.test", "rita"}
    assert told["rita"].subject == "Payments's outages point to tier 3, not tier 1"
    assert "You assert the tier in Nomos" in told["olu@example.test"].body
    outage(two_prices, "x3", 400)
    assert len(notes(two_prices)) == 2 and flagged(two_prices)["sys_A"]["outages"] == 3

    systems = {x["system_id"]: x for x in s.list_systems(agent("pat"))["systems"]}
    assert systems["sys_A"]["tier_evidence"] == {
        "asserted": "tier_1", "suggests": "tier_3", "outages": 3, "since": None,
    }  # fmt: skip
    assert systems["sys_B"]["tier_evidence"] is None
    assert s.verify()["consistent"]
    assert fold(two_prices.store.entries()).tier_flags == two_prices.store.read().tier_flags


def test_outages_in_keeping_with_the_tier_flag_nothing(two_prices):
    outage(two_prices, "k1", 30_000)
    outage(two_prices, "k2", 50_000)
    outage(two_prices, "k3", 18_000, hours=1)
    assert flagged(two_prices) == {} and notes(two_prices) == []


def test_a_cost_taken_from_the_tiers_price_is_no_evidence(two_prices):
    s, rid = two_prices.service, two_prices.risks["outage"]
    for key in ("t1", "t2", "t3"):
        report(two_prices, person("pat"), key, risk_id=rid, system="sys_A", hours=2,
               cost_from_tier=True)  # fmt: skip
    outage(two_prices, "t4", 300)  # the only one with a cost somebody knew
    assert flagged(two_prices) == {}
    assert s.verify()["consistent"]


def test_a_tier_with_no_price_is_not_checked_or_suggested(priced):
    # Only tier 1 has a price: nothing else could account for the outages better.
    outage(priced, "u1", 300)
    outage(priced, "u2", 500)
    assert flagged(priced) == {}
    # sys_B is tier 2, which has none: it is not checked against the others.
    outage(priced, "u3", 50_000, system="sys_B")
    outage(priced, "u4", 60_000, system="sys_B")
    assert flagged(priced) == {}
    # Pricing tier 3 afterwards flags what it now explains.
    priced.service.set_tier_price(person("rita"), "tier_3", LOW, "BIA 2026", "p3")
    assert set(flagged(priced)) == {"sys_A"}
    assert {n.to for n in notes(priced)} == {"olu@example.test", "rita"}


def test_asserting_the_tier_again_clears_the_flag(two_prices, catalog, capsys):  # noqa: F811
    from tests.test_nomos_catalog import FEED, read, system, trailer

    outage(two_prices, "c1", 300)
    outage(two_prices, "c2", 500)
    assert set(flagged(two_prices)) == {"sys_A"} and two_prices.store.read().tier_flags

    # The owner asserts tier 1 again, after both outages.
    now = two_prices.store.clock.now.isoformat()
    catalog.changes[FEED] = [system(4, "sys_A", "Payments", since=now), trailer(FEED, 4, 1)]
    assert read(catalog, capsys)["changed"] == ["sys_A"]
    state = two_prices.store.read()
    assert state.systems["sys_A"].tier_since is not None and state.tier_flags == {}
    assert flagged(two_prices) == {}

    # Only later outages count, and they are told of again when they add up.
    said = len(notes(two_prices))
    outage(two_prices, "c3", 300)
    assert flagged(two_prices) == {}
    outage(two_prices, "c4", 500)
    found = flagged(two_prices)["sys_A"]
    assert found["outages"] == 2 and found["since"] is not None
    assert len(notes(two_prices)) == said + 2
    assert two_prices.service.verify()["consistent"]


def test_the_risk_feed_carries_the_evidence_without_money(two_prices):
    from aletheia import riskfeed

    outage(two_prices, "f1", 300)
    outage(two_prices, "f2", 500)
    records = {k["system_id"]: r for k, r in riskfeed.records(two_prices.store.read()).values()
               if r["kind"] == "system"}  # fmt: skip
    assert records["sys_A"]["tier_evidence"] == {
        "asserted": "tier_1", "suggests": "tier_3", "outages": 2, "since": None,
    }  # fmt: skip
    assert records["sys_B"]["tier_evidence"] is None
    # It is not a money figure: a reader without risk-figures still sees it.
    line = riskfeed.for_reader({"record": records["sys_A"]}, ["risk"])
    assert "figures" not in line["record"] and line["record"]["tier_evidence"]["outages"] == 2


# --- step 4: the price is scored ------------------------------------------------


def price_actions(company, who="rita"):
    return [
        a for a in company.service.list_my_actions(agent(who))["actions"]
        if a["type"] == "review_tier_price"
    ]  # fmt: skip


def test_calibration_scores_each_price_and_flags_one_that_has_not_held(priced):
    s = priced.service
    # Tier 1 is priced at 10,000 to 40,000 an hour. Three outages cost more.
    outage(priced, "s1", 200_000)  # 100,000 an hour
    outage(priced, "s2", 90_000, hours=1)
    outage(priced, "s3", 30_000, hours=1)  # inside
    outage(priced, "s4", 500_000, hours=4)
    assert price_actions(priced) == []  # not scored until calibration
    s.calibrate()
    record = priced.store.read().calibration["tier_prices"]["tier_1"]
    assert (record["outages"], record["inside"], record["below"], record["above"]) == (4, 1, 0, 3)
    assert record["claimed"] == 0.9 and record["chance"] < 0.05 and record["flagged"]
    (item,) = price_actions(priced)
    assert item["tier"] == "tier_1" and item["record"]["above"] == 3
    assert "1 cost an hour what the price says (0 less, 3 more)" in item["how"]
    assert price_actions(priced, "pat") == []
    view = s.list_systems(agent("pat"))["tier_prices"]["tier_1"]
    assert view["record"]["flagged"] is True

    # Setting the price again clears it until the next calibration scores the new one.
    s.set_tier_price(person("rita"), "tier_1", {"low": 20_000, "high": 150_000}, "Revised", "p2")
    assert price_actions(priced) == []
    assert s.list_systems(agent("pat"))["tier_prices"]["tier_1"]["record"] is None
    s.calibrate()
    record = priced.store.read().calibration["tier_prices"]["tier_1"]
    assert record["inside"] == 4 and not record["flagged"] and price_actions(priced) == []
    assert s.verify()["consistent"]


def test_a_price_is_not_flagged_on_too_few_outages_or_on_its_own_offers(priced):
    s, rid = priced.service, priced.risks["outage"]
    outage(priced, "w1", 900_000, hours=1)
    outage(priced, "w2", 900_000, hours=1)
    for key in ("w3", "w4", "w5"):
        report(priced, person("pat"), key, risk_id=rid, system="sys_A", hours=2,
               cost_from_tier=True)  # fmt: skip
    s.calibrate()
    record = priced.store.read().calibration["tier_prices"]["tier_1"]
    assert record["outages"] == 2 and record["inside"] == 0 and not record["flagged"]
    assert price_actions(priced) == []
    # A tier with a price and no outages is scored as having none.
    s.set_tier_price(person("rita"), "tier_3", LOW, "BIA 2026", "p3")
    s.calibrate()
    assert priced.store.read().calibration["tier_prices"]["tier_3"] == {
        "outages": 0, "inside": 0, "below": 0, "above": 0, "claimed": 0.9, "chance": None,
        "flagged": False,
        "price_set_at": priced.store.read().tier_prices["tier_3"].set_at.isoformat(),
    }  # fmt: skip


def test_a_tiers_price_is_offered_for_an_hour_of_an_incident(company, priced):
    s = company.service
    s.set_driver(
        person("rita"),
        {"id": "drv_cloud", "name": "Cloud region down", "probability": 0.1,
         "lasts_hours": {"low": 2, "high": 24}},
        "t", "cloud",
    )  # fmt: skip
    changes = {
        "systems": ["sys_A", "sys_B"],
        "drivers": [{"driver_id": "drv_cloud", "strikes": 1.0}],
    }
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "it is", "hr", changes=changes
    )
    assert out["outcome"] in ("applied", "proposed")
    if out["outcome"] == "proposed":
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:hr")
    (link,) = s.get_risk(agent("pat"), company.risks["outage"])["drivers"]
    # The priced tier's system only: an offer, and nothing in the simulation.
    assert link["cost_per_hour_by_tier"] == [
        {"system": "Payments", "tier": "tier_1", "per_hour": PRICE | {"confidence": 0.9}}
    ]
    before = s.get_risk(agent("pat"), company.risks["outage"])["eal"]
    changes["drivers"][0]["cost_per_hour"] = PRICE
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "it is", "hr2", changes=changes
    )
    if out["outcome"] == "proposed":
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:hr2")
    (link,) = s.get_risk(agent("pat"), company.risks["outage"])["drivers"]
    assert "cost_per_hour_by_tier" not in link and link["cost_per_hour"]["low"] == 10_000
    assert s.get_risk(agent("pat"), company.risks["outage"])["eal"] != before
