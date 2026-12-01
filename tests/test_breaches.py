"""Breaches, responses, escalation and acceptance (DESIGN 7)."""

from datetime import UTC, datetime, timedelta

import pytest

from aletheia import escalation
from aletheia.model import AletheiaError
from tests.conftest import add_risk, add_scope, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def later(company, **delta):
    """Let time pass, then let the engine notice."""
    company.store.clock.now += timedelta(**delta)
    return company.service.tick()


def budgets(company, platform=None, data=None, key="b", root=(100e6, 400e6), single=None):
    """Give the company a roomy budget and its children the given (eal, tail)."""
    s = company.service
    allocations = {}
    for scope_id, limits in ((company.platform, platform), (company.data, data)):
        if limits:
            allocations[scope_id] = {"eal": limits[0], "tail": limits[1]}
            if single and scope_id == company.platform:
                allocations[scope_id]["single_risk_limit"] = single
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        key,
        limits={"eal": root[0], "tail": root[1]},
        allocations=allocations or None,
    )
    s.commit_draft(person("ceo"), d["draft_id"])


def tight(company):
    """Platform far over both money limits; breaches confirmed and open."""
    budgets(company, platform=(1_000, 2_000), data=(50e6, 200e6))
    later(company, days=3, minutes=1)
    found = company.service.list_breaches(agent("pat"))["breaches"]
    return {b["limit"]: b["breach_id"] for b in found}


def actions(company, who):
    return [
        (a["type"], a.get("limit")) for a in company.service.list_my_actions(agent(who))["actions"]
    ]


# --- opening ----------------------------------------------------------------


def test_a_money_breach_opens_only_after_it_has_lasted_three_days(company):
    s = company.service
    budgets(company, platform=(1_000, 2_000), data=(50e6, 200e6))
    assert s.get_scope(agent("pat"))["budget_state"] == "breached"  # the measure, at once
    assert s.list_breaches(agent("pat"))["breaches"] == []  # the record, not yet
    assert later(company, days=2)["changes"] == 0
    assert s.list_breaches(agent("pat"))["breaches"] == []
    assert later(company, days=1, minutes=1)["changes"] == 2
    found = s.list_breaches(agent("pat"))["breaches"]
    assert {b["limit"] for b in found} == {"eal", "tail"}
    assert all(b["status"] == "open" and b["holder"] == "pat" for b in found)
    assert actions(company, "pat") == [("respond_to_breach", "eal"), ("respond_to_breach", "tail")]
    assert actions(company, "ceo") == []
    assert {b["limit"] for b in s.get_scope(agent("pat"))["breaches"]} == {"eal", "tail"}
    # Data is comfortably within budget and has nothing.
    assert s.list_breaches(agent("dee"))["breaches"] == []
    # Running the engine again changes nothing.
    assert s.tick()["changes"] == 0


def test_an_excess_that_goes_away_within_three_days_never_becomes_a_breach(company):
    s = company.service
    budgets(company, platform=(1_000, 2_000), data=(50e6, 200e6))
    later(company, days=2)
    budgets(company, platform=(50e6, 200e6), key="b2")  # the parent relents
    later(company, days=5)
    assert s.list_breaches(agent("ceo"), include_closed=True)["breaches"] == []
    assert company.store.read().watches == {}


def test_the_response_deadline_is_ten_working_days(company):
    ids = tight(company)
    b = company.service.get_breach(agent("pat"), ids["eal"])
    opened, deadline = (datetime.fromisoformat(b[k]) for k in ("opened_at", "deadline"))
    assert deadline == escalation.add_business_days(opened, 10)
    assert (deadline - opened).days == 14  # two weekends
    assert int(b["now"]["excess"]) > 0 and b["at_opening"]["limit"] == "1000"
    assert b["history"][0]["event"] == "opened" and b["owner"] == "pat"


def test_working_days_skip_weekends():
    friday = datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
    assert escalation.add_business_days(friday, 1) == datetime(2026, 12, 7, 17, 0, tzinfo=UTC)
    assert escalation.add_business_days(friday, 2).weekday() == 1
    assert escalation.add_business_days(friday, 0) == friday


def test_an_intangible_breach_opens_at_once_and_the_parent_is_told(company):
    s = company.service
    budgets(company, platform=(50e6, 200e6), data=(50e6, 200e6))
    add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        frequency={"low": 0.001, "high": 0.05},
    )
    found = {b["limit"]: b for b in s.list_breaches(agent("ceo"))["breaches"]}
    # Both Platform and the company hold a zero limit for this class.
    scopes = {b["scope"] for b in s.list_breaches(agent("ceo"))["breaches"]}
    assert scopes == {"Platform", "Acme"} and set(found) == {"intangible:life_and_safety"}
    mine = s.list_breaches(agent("pat"))["breaches"][0]
    b = s.get_breach(agent("pat"), mine["breach_id"])
    assert b["informed"] == ["ceo"] and 0 < b["now"]["measure"] < 0.1 and b["now"]["limit"] == 0.0
    opened, deadline = (datetime.fromisoformat(b[k]) for k in ("opened_at", "deadline"))
    assert deadline == escalation.add_business_days(opened, 2)
    assert ("breach_to_note", "intangible:life_and_safety") in actions(company, "ceo")
    assert "cause" not in b


def test_one_risk_over_the_single_risk_limit_goes_straight_up(company):
    s = company.service
    budgets(company, platform=(50e6, 200e6), data=(50e6, 200e6), single=500)
    later(company, days=3, minutes=1)
    found = s.list_breaches(agent("pat"))["breaches"]
    assert {b["limit"] for b in found} == {
        f"single_risk:{company.risks['outage']}",
        f"single_risk:{company.risks['supplier']}",
    }
    assert all(b["holder"] == "ceo" and b["escalated_levels"] == 1 for b in found)
    assert {t for t, _ in actions(company, "ceo")} == {"act_on_escalated_breach"}
    assert {t for t, _ in actions(company, "pat")} == {"respond_to_breach"}
    # Raising the limit closes them at once: a decision, not noise.
    budgets(company, platform=(50e6, 200e6), key="b2", single=10**9)
    assert s.list_breaches(agent("pat"))["breaches"] == []
    closed = s.list_breaches(agent("pat"), include_closed=True)["breaches"]
    assert len(closed) == 2 and all(b["status"] == "closed" for b in closed)


# --- escalation -------------------------------------------------------------


def test_silence_escalates_level_by_level_to_the_top(company):
    s = company.service
    sre = add_scope(s, "pat", company.platform, "SRE", "sam")
    add_risk(s, "sam", sre, "Pager fatigue")
    budgets(company, platform=(50e6, 200e6), data=(50e6, 200e6))
    d = s.draft_budget_allocation(
        agent("pat"),
        company.platform,
        "team budget",
        "sre",
        allocations={sre: {"eal": 100, "tail": 100_000_000}},
    )
    s.commit_draft(person("pat"), d["draft_id"])
    later(company, days=3, minutes=1)
    (b,) = s.list_breaches(agent("sam"))["breaches"]
    assert b["limit"] == "eal" and b["holder"] == "sam"

    later(company, days=13)  # inside the ten working days
    assert s.get_breach(agent("sam"), b["breach_id"])["holder"] == "sam"
    later(company, days=2)
    got = s.get_breach(agent("sam"), b["breach_id"])
    assert got["holder"] == "pat" and got["escalated_levels"] == 1 and got["status"] == "open"
    assert got["history"][-1]["reason"] == "no response by the deadline"
    assert actions(company, "pat") == [("act_on_escalated_breach", "eal")]
    assert actions(company, "sam") == [("respond_to_breach", "eal")]  # still theirs to answer

    later(company, days=15)
    assert s.get_breach(agent("sam"), b["breach_id"])["holder"] == "ceo"
    later(company, days=15)
    got = s.get_breach(agent("sam"), b["breach_id"])
    assert got["history"][-1]["event"] == "unanswered_at_the_top" and got["deadline"] is None
    assert [h["event"] for h in got["history"]] == [
        "opened",
        "escalated",
        "escalated",
        "unanswered_at_the_top",
    ]
    assert later(company, days=60)["changes"] == 0  # and it is said only once


def test_a_plan_holds_the_breach_until_its_date_then_escalates(company):
    s = company.service
    ids = tight(company)
    e = err(s.respond_to_breach, agent("pat"), ids["eal"], "treat", "r", "k0")
    assert e.code == "invalid_input" and "actions" in e.message
    assert (
        err(
            s.respond_to_breach,
            agent("pat"),
            ids["eal"],
            "treat",
            "r",
            "k1",
            plan={"actions": ["x"], "complete_by": "2020-01-01"},
        ).code
        == "invalid_input"
    )
    assert (
        err(s.respond_to_breach, agent("pat"), ids["eal"], "ignore", "r", "k2").code
        == "invalid_input"
    )
    # Only the owner answers for their scope: not the owner above, not a peer.
    assert (
        err(
            s.respond_to_breach,
            agent("ceo"),
            ids["eal"],
            "avoid",
            "r",
            "k3",
            plan={"actions": ["x"], "complete_by": "2027-06-01"},
        ).code
        == "not_permitted_for_tier"
    )
    assert (
        err(s.respond_to_breach, agent("dee"), ids["eal"], "avoid", "r", "k4").code == "not_found"
    )

    out = s.respond_to_breach(
        agent("pat"),
        ids["eal"],
        "treat",
        "largest contributor",
        "k5",
        plan={
            "actions": ["Add a second region"],
            "complete_by": "2027-02-15",
            "expected_effect": {"eal": "-500000"},
        },
    )
    assert out["status"] == "remediating"
    assert out["escalates_if_still_over_after"].startswith("2027-02-15T23:59:59")
    assert ("complete_remediation", "eal") in actions(company, "pat")
    later(company, days=40)  # long past the response deadline, but there is a plan
    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "remediating" and b["holder"] == "pat" and b["escalated_levels"] == 0
    assert b["response"]["actions"] == ["Add a second region"]
    later(company, days=40)  # past 15 Feb
    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "open" and b["holder"] == "ceo"
    assert b["history"][-1]["reason"] == "the remediation plan missed its date"
    # The other breach had no response and escalated on its own clock.
    assert s.get_breach(agent("pat"), ids["tail"])["holder"] == "ceo"


def test_a_breach_closes_when_exposure_has_stayed_within_the_limit(company):
    s = company.service
    budgets(company, platform=(1_000, 2_000), data=(50e6, 200e6))
    later(company, days=3, minutes=1)
    # Platform's limits are far below any plausible exposure, so cure it by
    # retiring nothing and instead giving it a budget only just too small...
    eal = int(s.get_scope(agent("pat"))["eal"])
    tail = int(s.get_scope(agent("pat"))["tail"])
    budgets(company, platform=(eal * 0.9, tail * 2), key="b2")
    ids = {b["limit"]: b["breach_id"] for b in s.list_breaches(agent("pat"))["breaches"]}
    assert set(ids) == {"eal"}  # the tail breach closed when its limit was raised
    # ...then let quiet years of evidence bring the estimate down.
    for i, rid in enumerate((company.risks["outage"], company.risks["supplier"])):
        s.submit_evidence(
            agent("pat"),
            rid,
            "observed",
            "quiet",
            [{"factor": "frequency", "observations": {"events": 0, "years": 10}}],
            "logs",
            f"q{i}",
        )
    b = s.get_breach(agent("pat"), ids["eal"])
    assert int(b["now"]["excess"]) == 0 and b["status"] == "open"
    assert b["history"][-1]["event"] == "back_within_limit"
    later(company, days=2)
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "open"
    later(company, days=1, minutes=1)
    b = s.get_breach(agent("pat"), ids["eal"])
    assert (
        b["status"] == "closed"
        and b["history"][-1]["reason"] == "exposure is back within the limit"
    )
    assert actions(company, "pat") == []
    assert (
        err(
            s.respond_to_breach,
            agent("pat"),
            ids["eal"],
            "avoid",
            "r",
            "k",
            plan={"actions": ["x"], "complete_by": "2028-01-01"},
        ).code
        == "conflict"
    )


def test_a_relapse_before_the_breach_closes_restarts_the_clock(company):
    s = company.service
    ids = tight(company)
    eal = int(s.get_scope(agent("pat"))["eal"])
    budgets(company, platform=(eal * 0.9, 200e6), key="b2")
    rid = company.risks["outage"]
    for i, r in enumerate((rid, company.risks["supplier"])):
        s.submit_evidence(
            agent("pat"),
            r,
            "observed",
            "quiet",
            [{"factor": "frequency", "observations": {"events": 0, "years": 10}}],
            "logs",
            f"q{i}",
        )
    later(company, days=2)
    s.submit_evidence(
        agent("pat"),
        rid,
        "observed",
        "bad month",
        [{"factor": "frequency", "observations": {"events": 30, "years": 1}}],
        "incidents",
        "bad",
    )
    later(company, days=2)
    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "open" and int(b["now"]["excess"]) > 0


# --- requests and acceptance ------------------------------------------------


def test_a_budget_request_goes_up_and_a_grant_closes_the_breach(company):
    s = company.service
    ids = tight(company)
    out = s.respond_to_breach(
        agent("pat"), ids["tail"], "request_budget", "growth", "k1", plan={"tail": 150_000_000}
    )
    assert out == {
        "breach_id": ids["tail"],
        "status": "requested",
        "sent_to": "ceo",
        "ledger_ref": out["ledger_ref"],
    }
    assert ("decide_request_budget", "tail") in actions(company, "ceo")
    assert ("respond_to_breach", "tail") not in actions(company, "pat")
    budgets(company, platform=(1_000, 150_000_000), key="grant")
    b = s.get_breach(agent("pat"), ids["tail"])
    assert b["status"] == "closed" and b["history"][-1]["reason"] == "the limit was raised"
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "open"


def test_an_undecided_request_escalates_past_the_approver(company):
    s = company.service
    sre = add_scope(s, "pat", company.platform, "SRE", "sam")
    add_risk(s, "sam", sre, "Pager fatigue")
    budgets(company, platform=(50e6, 200e6), data=(50e6, 200e6))
    d = s.draft_budget_allocation(
        agent("pat"),
        company.platform,
        "team",
        "sre",
        allocations={sre: {"eal": 100, "tail": 100_000_000}},
    )
    s.commit_draft(person("pat"), d["draft_id"])
    later(company, days=3, minutes=1)
    (b,) = s.list_breaches(agent("sam"))["breaches"]
    s.respond_to_breach(agent("sam"), b["breach_id"], "request_acceptance", "one quarter", "k")
    assert s.get_breach(agent("sam"), b["breach_id"])["holder"] == "pat"
    later(company, days=15)
    got = s.get_breach(agent("sam"), b["breach_id"])
    assert got["holder"] == "ceo" and got["status"] == "requested"
    assert got["history"][-1]["reason"] == "the request was not decided by the deadline"


def test_acceptance_comes_from_above_in_person_and_for_a_term(company):
    s = company.service
    ids = tight(company)
    s.respond_to_breach(agent("pat"), ids["eal"], "request_acceptance", "until Q2", "k1")
    # An owner cannot accept their own breach; a peer cannot even see it.
    e = err(s.draft_acceptance, agent("pat"), ids["eal"], "2027-03-31", "mine", "a0")
    assert e.code == "not_permitted_for_tier" and "cannot accept their own" in e.message
    assert (
        err(s.draft_acceptance, agent("dee"), ids["eal"], "2027-03-31", "r", "a1").code
        == "not_found"
    )
    assert (
        err(s.draft_acceptance, agent("ceo"), ids["eal"], "2020-01-01", "r", "a2").code
        == "invalid_input"
    )
    assert (
        err(s.draft_acceptance, agent("ceo"), ids["eal"], "soon", "r", "a3").code == "invalid_input"
    )
    assert (
        err(s.draft_acceptance, agent("ceo"), ids["eal"], "2027-03-31", "r", "a4", level=500).code
        == "invalid_input"
    )  # below the limit it exceeds

    d = s.draft_acceptance(
        agent("ceo"),
        ids["eal"],
        "2027-03-31",
        "bridging to the new region",
        "a5",
        conditions="Monthly review",
    )
    assert d["approver"] == "ceo" and d["would_accept"]["scope"] == "Platform"
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "requested"  # nothing yet
    assert err(s.commit_draft, agent("ceo"), d["draft_id"]).code == "not_permitted_for_tier"
    s.commit_draft(person("ceo"), d["draft_id"])

    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "accepted" and b["holder"] == "pat" and b["deadline"] is None
    assert b["acceptance"]["accepted_by"] == "ceo"
    assert b["acceptance"]["untrusted_conditions"] == "Monthly review"
    assert b["acceptance"]["expires_at"].startswith("2027-03-31")
    assert ("respond_to_breach", "eal") not in actions(company, "pat")
    assert (
        err(s.respond_to_breach, agent("pat"), ids["eal"], "request_budget", "r", "k2").code
        == "conflict"
    )
    assert (
        err(s.draft_acceptance, agent("ceo"), ids["eal"], "2028-01-01", "again", "a6").code
        == "conflict"
    )
    later(company, days=60)  # no deadlines run while it is accepted
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "accepted"
    assert s.get_scope(agent("pat"))["budget_state"] == "breached"  # the measure is unchanged

    later(company, days=70)  # past 31 March
    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "open" and b["acceptance"] is None and b["holder"] == "pat"
    assert b["history"][-1]["event"] == "acceptance_expired" and b["deadline"] is not None
    assert ("respond_to_breach", "eal") in actions(company, "pat")


def test_exceeding_the_accepted_level_reopens_the_breach(company):
    s = company.service
    ids = tight(company)
    now = int(s.get_scope(agent("pat"))["eal"])
    d = s.draft_acceptance(
        agent("ceo"), ids["eal"], "2028-01-01", "tolerable for now", "a", level=now * 1.1
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "accepted"
    s.submit_evidence(
        agent("pat"),
        company.risks["outage"],
        "observed",
        "bad year",
        [{"factor": "frequency", "observations": {"events": 12, "years": 1}}],
        "incidents",
        "e",
    )
    b = s.get_breach(agent("pat"), ids["eal"])
    assert b["status"] == "open" and b["history"][-1]["event"] == "acceptance_exceeded"


def test_a_draft_acceptance_goes_stale_if_the_breach_closes_first(company):
    s = company.service
    ids = tight(company)
    d = s.draft_acceptance(agent("ceo"), ids["eal"], "2028-01-01", "r", "a")
    budgets(company, platform=(50e6, 200e6), key="b2")
    assert s.get_breach(agent("pat"), ids["eal"])["status"] == "closed"
    assert err(s.commit_draft, person("ceo"), d["draft_id"]).code == "stale_draft"


def test_above_an_intangible_limit_only_the_company_owner_accepts(company):
    s = company.service
    sre = add_scope(s, "pat", company.platform, "SRE", "sam")
    budgets(company, platform=(50e6, 200e6), data=(50e6, 200e6))
    d = s.draft_budget_allocation(
        agent("pat"), company.platform, "team", "sre", allocations={sre: {"eal": 1e6, "tail": 1e7}}
    )
    s.commit_draft(person("pat"), d["draft_id"])
    add_risk(
        s,
        "sam",
        sre,
        "Bypassed interlock",
        harm_class="life_and_safety",
        frequency={"low": 0.001, "high": 0.02},
    )
    (b,) = s.list_breaches(agent("sam"))["breaches"]
    out = s.respond_to_breach(
        agent("sam"), b["breach_id"], "request_acceptance", "retrofit due", "k"
    )
    assert out["sent_to"] == "ceo"  # past pat, the direct parent
    e = err(s.draft_acceptance, agent("pat"), b["breach_id"], "2027-06-30", "r", "a0")
    assert e.code == "not_permitted_for_tier" and "only ceo" in e.message
    d = s.draft_acceptance(agent("ceo"), b["breach_id"], "2027-06-30", "retrofit scheduled", "a1")
    s.commit_draft(person("ceo"), d["draft_id"])
    got = s.get_breach(agent("sam"), b["breach_id"])
    assert got["status"] == "accepted" and 0 < got["acceptance"]["level"] < 0.1
    # Accepting the team's excess does not excuse the levels above it.
    others = {x["scope"]: x["status"] for x in s.list_breaches(agent("ceo"))["breaches"]}
    assert others == {"SRE": "accepted", "Platform": "open", "Acme": "open"}


def test_nobody_can_accept_or_be_asked_at_the_company_level(company):
    s = company.service
    budgets(company, root=(1_000, 2_000))
    later(company, days=3, minutes=1)
    ids = {b["limit"]: b["breach_id"] for b in s.list_breaches(agent("ceo"))["breaches"]}
    for kind in ("request_budget", "request_acceptance"):
        e = err(s.respond_to_breach, agent("ceo"), ids["eal"], kind, "r", kind)
        assert e.code == "invalid_input" and "no level above" in e.message
    e = err(s.draft_acceptance, agent("ceo"), ids["eal"], "2028-01-01", "r", "a")
    assert e.code == "invalid_input" and "cannot be accepted" in e.message
    out = s.respond_to_breach(
        agent("ceo"),
        ids["eal"],
        "transfer",
        "insure it",
        "t",
        plan={"actions": ["Buy cover"], "complete_by": "2027-04-01"},
    )
    assert out["status"] == "remediating"
    later(company, days=200)
    b = s.get_breach(agent("ceo"), ids["eal"])
    assert b["status"] == "open" and b["history"][-1]["event"] == "unanswered_at_the_top"


# --- attribution ------------------------------------------------------------


def test_every_movement_is_credited_to_its_cause_and_the_parts_sum(company):
    s = company.service
    start = company.store.clock().isoformat()
    before = s.get_scope(agent("ceo"), company.root)
    s.submit_evidence(
        agent("pat"),
        company.risks["outage"],
        "observed",
        "incidents",
        [{"factor": "frequency", "observations": {"events": 6, "years": 1}}],
        "review",
        "e1",
    )
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "probability": 0.5},
        "outlook worsened",
        "d1",
    )
    add_risk(s, "dee", company.data, "New data product", arises_from="launch decision")
    add_risk(
        s,
        "dee",
        company.data,
        "New privacy law",
        origin="exogenous",
        arises_from=None,
        drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 1.5}],
    )
    after = s.get_scope(agent("ceo"), company.root)

    out = s.explain_change(agent("ceo"), company.root, start)
    assert out["eal"] == {"before": before["eal"], "after": after["eal"]}
    assert out["tail"] == {"before": before["tail"], "after": after["tail"]}
    causes = out["by_cause"]
    for measure in ("eal", "tail"):
        total = sum(int(c[f"{measure}_change"]) for c in causes.values())
        moved = int(out[measure]["after"]) - int(out[measure]["before"])
        assert total == pytest.approx(moved, abs=4)  # rounding of the parts
    assert all(int(c["eal_change"]) > 0 for c in causes.values())
    assert [e["cause"] for e in out["events"]] == [
        "new_information",
        "outside_changes",
        "decisions",
        "outside_changes",
    ]
    assert [e["what"] for e in out["events"]] == [
        "evidence recorded",
        "driver revised: Recession",
        "new risk recognised",
        "new risk recognised",
    ]
    by_risk = {r["title"]: r for r in out["by_risk"]}
    assert by_risk["Regional outage"]["causes"] == ["new_information"]
    assert by_risk["Supplier compromise"]["causes"] == ["outside_changes"]
    assert by_risk["New data product"]["causes"] == ["decisions"]
    assert "Data leak" not in by_risk  # nothing happened to it

    # Platform's owner sees only what touched Platform.
    mine = s.explain_change(agent("pat"), company.platform, start)
    assert [e["cause"] for e in mine["events"]] == ["new_information", "outside_changes"]
    assert mine["by_cause"]["decisions"] == {"eal_change": "0", "tail_change": "0"}
    assert err(s.explain_change, agent("pat"), company.data, start).code == "not_found"
    assert (
        err(s.explain_change, agent("pat"), company.platform, "last week").code == "invalid_input"
    )
    assert (
        err(s.explain_change, agent("pat"), company.platform, start, until=start).code
        == "invalid_input"
    )


def test_a_window_with_no_changes_explains_nothing(company):
    s = company.service
    start = company.store.clock().isoformat()
    later(company, days=10)
    out = s.explain_change(agent("ceo"), company.root, start)
    assert out["events"] == [] and out["eal"]["before"] == out["eal"]["after"]
    assert out["budget"] == {"before": None, "after": None}


def test_a_breach_says_what_moved_the_scope_before_it_opened(company):
    s = company.service
    eal = int(s.get_scope(agent("pat"))["eal"])
    budgets(company, platform=(eal * 1.2, 200e6), data=(50e6, 200e6))
    later(company, days=40)  # well clear of the month the breach looks back over
    assert s.list_breaches(agent("pat"))["breaches"] == []
    s.submit_evidence(
        agent("pat"),
        company.risks["supplier"],
        "observed",
        "three incidents",
        [{"factor": "frequency", "observations": {"events": 9, "years": 1}}],
        "review",
        "e1",
    )
    later(company, days=3, minutes=1)
    (b,) = s.list_breaches(agent("pat"))["breaches"]
    cause = s.get_breach(agent("pat"), b["breach_id"])["cause"]
    # A quiet month lowered the estimate a little; then the incidents raised it.
    assert [e["what"] for e in cause["events"]][-1] == "evidence recorded"
    assert {e["what"] for e in cause["events"]} == {
        "evidence recorded",
        "time passed without a loss",
    }
    assert {e["cause"] for e in cause["events"]} == {"new_information"}
    assert cause["by_risk"][0]["title"] == "Supplier compromise"
    assert int(cause["by_cause"]["new_information"]["eal_change"]) > 0


# --- the record -------------------------------------------------------------


def test_the_whole_breach_history_replays_from_the_ledger(company):
    s = company.service
    ids = tight(company)
    then = company.store.clock().isoformat()
    s.respond_to_breach(agent("pat"), ids["eal"], "request_acceptance", "r", "k")
    d = s.draft_acceptance(agent("ceo"), ids["eal"], "2027-03-31", "r", "a")
    s.commit_draft(person("ceo"), d["draft_id"])
    later(company, days=120)  # the term ends: back to the owner
    later(company, days=20)  # no answer: up to the company's owner
    later(company, days=20)  # still none, and nobody is above
    assert s.verify()["consistent"]
    # Looking back, the breach is as it was then.
    past = company.store.read(datetime.fromisoformat(then))
    assert (
        past.breaches[ids["eal"]].status == "open"
        and past.breaches[ids["eal"]].history[-1]["event"] == "opened"
    )
    now = company.store.read()
    assert [h["event"] for h in now.breaches[ids["eal"]].history] == [
        "opened",
        "responded",
        "accepted",
        "acceptance_expired",
        "escalated",
        "unanswered_at_the_top",
    ]
    engine = [e for e in company.store.entries() if e.principal == escalation.ENGINE]
    assert {e.type for e in engine} == {
        "breach_observed",
        "breach_opened",
        "breach_changed",
        "quiet_period_applied",
        "limit_warning",
        "notification_queued",
    }


# --- the ten-year limit on what cannot be undone ---------------------------------


def final_risk(company):
    return add_risk(
        company.service,
        "pat",
        company.platform,
        "Permanent loss of the operating licence",
        harm_class="licence_to_operate",
        frequency={"low": 0.004, "high": 0.012},
        irreversible=True,
    )


def with_limits(company, key, **platform):
    s = company.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        key,
        limits={
            "eal": 100e6,
            "tail": 400e6,
            "intangible": {"licence_to_operate": 0.05},
            "irreversible": {"licence_to_operate": 0.5},
        },
        allocations={
            company.platform: {
                "eal": 50e6,
                "tail": 200e6,
                "intangible": {"licence_to_operate": 0.05},
            }
            | platform
        },
    )
    return s.commit_draft(person("ceo"), d["draft_id"])


def test_inside_the_yearly_limit_and_over_the_ten_year_one_is_a_breach(company):
    s = company.service
    final_risk(company)
    with_limits(company, "a")
    # About 0.8% a year against a yearly limit of 5%: well inside, and no
    # ten-year limit on Platform yet.
    view = s.get_scope(agent("pat"), company.platform)
    assert (
        view["budget_state"] == "within" and "irreversible:licence_to_operate" not in view["limits"]
    )
    assert s.list_breaches(agent("pat"))["breaches"] == []

    # No more than 2% over ten years. Ten years of 0.8% is about 8%.
    with_limits(company, "b", irreversible={"licence_to_operate": 0.02})
    view = s.get_scope(agent("pat"), company.platform)
    limit = view["limits"]["irreversible:licence_to_operate"]
    assert limit["state"] == "breached" and limit["limit"] == 0.02
    assert 0.04 < limit["measure"] < 0.12
    assert view["limits"]["intangible:licence_to_operate"]["state"] == "within"
    assert view["budget"]["limits"]["irreversible"] == {"licence_to_operate": 0.02}
    # Like any intangible breach it opens at once and the owner above is told.
    (breach,) = s.list_breaches(agent("pat"))["breaches"]
    assert breach["limit"] == "irreversible:licence_to_operate" and breach["status"] == "open"
    assert ("respond_to_breach", "irreversible:licence_to_operate") in actions(company, "pat")
    (row,) = s.get_horizon(agent("pat"), company.platform)["harm_classes"]
    assert row["ten_year_limit_on_what_cannot_be_undone"] == 0.02
    assert row["of_which_cannot_be_undone"]["10"] == limit["measure"]
    # The company's own, looser ten-year limit is not breached.
    root = s.get_scope(agent("ceo"), company.root)
    assert root["limits"]["irreversible:licence_to_operate"]["state"] == "within"
    assert s.verify()["consistent"]


def test_a_defence_brings_it_back_inside_and_the_breach_closes(company):
    s = company.service
    risk_id = final_risk(company)
    with_limits(company, "b", irreversible={"licence_to_operate": 0.02})
    (breach,) = s.list_breaches(agent("pat"))["breaches"]
    out = s.record_control(
        agent("pat"),
        risk_id,
        "independent sign-off before every release",
        "ctl",
        control={
            "name": "Independent sign-off",
            "factor": "frequency",
            "reduction": {"low": 0.95, "high": 0.99},
            "reliability": {"low": 0.97, "high": 0.999},
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok")
    limit = s.get_scope(agent("pat"), company.platform)["limits"]["irreversible:licence_to_operate"]
    assert limit["state"] == "within" and limit["measure"] < 0.02
    later(company, days=40)
    assert s.get_breach(agent("pat"), breach["breach_id"])["status"] == "closed"


def test_only_what_cannot_be_undone_counts_toward_it(company):
    s = company.service
    add_risk(
        s,
        "pat",
        company.platform,
        "A suspension that can be lifted",
        harm_class="licence_to_operate",
        frequency={"low": 0.004, "high": 0.012},
    )
    with_limits(company, "b", irreversible={"licence_to_operate": 0.02})
    limit = s.get_scope(agent("pat"), company.platform)["limits"]["irreversible:licence_to_operate"]
    assert limit["measure"] == 0 and limit["state"] == "within"
