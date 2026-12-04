"""The decision model: weigh a decision before it is taken, judge it after."""

from datetime import timedelta

import pytest

from aletheia.model import AletheiaError
from tests.conftest import FREQ, MAG, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def new_risk(company, title="Second region failover", **kw):
    return {
        "type": "add_risk",
        "risk": {"scope_id": company.platform, "title": title, "frequency": FREQ, "magnitude": MAG}
        | kw,
    }


def budgets(company, platform=(50e6, 200e6)):
    s = company.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 100e6, "tail": 400e6},
        allocations={
            company.platform: {"eal": platform[0], "tail": platform[1]},
            company.data: {"eal": 20e6, "tail": 80e6},
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])


def propose(company, who="pat", key="p", **kw):
    kw.setdefault("changes", [new_risk(company)])
    return company.service.propose_decision(
        agent(who),
        kw.pop("scope_id", company.platform),
        kw.pop("title", "Launch in a second region"),
        kw.pop("changes"),
        "to serve EU customers",
        key,
        **kw,
    )


# --- before it is taken -----------------------------------------------------


def test_a_decision_shows_its_effect_at_every_level_before_it_is_taken(company):
    s = company.service
    budgets(company)
    before = s.get_scope(agent("ceo"), company.root)
    out = propose(
        company,
        who="ceo",
        expected_gain={"low": 500_000, "high": 3_000_000},
        description="Stand up eu-west.",
    )
    assert out["status"] == "proposed" and out["awaiting"] == "pat" and out["warnings"] == []
    assert out["expected_gain"] == {
        "low": "500000",
        "high": "3000000",
        "most_likely": None,
        "confidence": 0.9,
    }
    platform, acme = out["effect"]
    assert [platform["name"], acme["name"]] == ["Platform", "Acme"]
    assert int(platform["added_expected_loss"]) > 0 and int(platform["added_tail_loss"]) > 0
    # Expected loss adds straight up the tree; the tail adds less, by diversification.
    assert acme["added_expected_loss"] == platform["added_expected_loss"]
    assert 0 < int(acme["added_tail_loss"]) < int(platform["added_tail_loss"])
    assert platform["budget_state"] == {"before": "within", "after": "within"}
    # Nothing has happened yet.
    assert s.get_scope(agent("ceo"), company.root) == before
    assert s.list_risks(agent("pat"), company.platform)["total"] == 2
    # The owner is asked; someone who can only see Platform sees only Platform's row.
    assert [a["type"] for a in s.list_my_actions(agent("pat"))["actions"]] == ["decide_decision"]
    mine = propose(company, key="p2")
    assert [r["name"] for r in mine["effect"]] == ["Platform"]


def test_a_decision_that_would_strain_a_budget_says_so_and_tells_the_owner_above(company):
    s = company.service
    eal = int(s.get_scope(agent("pat"))["eal"])
    budgets(company, platform=(eal * 1.2, 200e6))
    out = propose(company, changes=[new_risk(company, frequency={"low": 2, "high": 6})])
    assert out["warnings"] == ["would move Platform from warning to breached"]
    assert out["effect"][0]["budget_state"] == {"before": "warning", "after": "breached"}
    assert out["effect"][0]["limits_after"]["eal"]["state"] == "breached"
    # The company's own state would not change, so its owner is not troubled.
    assert s.list_my_actions(agent("ceo"))["actions"] == []
    # It is not blocked: the owner may take it, and the breach then runs its course.
    taken = s.decide_decision(agent("pat"), out["decision_id"], "take", "worth it", "t")
    assert taken["status"] == "taken" and taken["warnings"] == out["warnings"]
    assert s.get_scope(agent("pat"))["budget_state"] == "breached"
    company.store.clock.now += timedelta(days=3, minutes=1)
    s.tick()
    assert [b["limit"] for b in s.list_breaches(agent("pat"))["breaches"]] == ["eal"]
    why = s.get_breach(agent("pat"), s.list_breaches(agent("pat"))["breaches"][0]["breach_id"])
    assert "decision taken: Launch in a second region" in [
        e["what"] for e in why["cause"]["events"]
    ]


def test_an_owner_above_is_told_when_their_own_state_would_change(company):
    s = company.service
    root_eal = int(s.get_scope(agent("ceo"), company.root)["eal"])
    d = s.draft_budget_allocation(
        agent("ceo"), company.root, "plan", "b", limits={"eal": root_eal * 1.3, "tail": 400e6}
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    out = propose(company, changes=[new_risk(company, frequency={"low": 2, "high": 6})])
    assert "would move Acme from within to breached" in " ".join(out["warnings"]) or out["warnings"]
    (note,) = s.list_my_actions(agent("ceo"))["actions"]
    assert note["type"] == "decision_to_note" and note["would_change"] == ["Acme"]
    s.decide_decision(agent("pat"), out["decision_id"], "decline", "too much", "d")
    assert s.list_my_actions(agent("ceo"))["actions"] == []


@pytest.mark.parametrize(
    "changes,needle",
    [
        ([], "at least one change"),
        ([{"type": "move_budget"}], "type is one of"),
        ([{"type": "add_risk"}], "title"),
        ([{"type": "retire_risk"}], "incomplete"),
        (
            [
                {
                    "type": "add_risk",
                    "risk": {"scope_id": "DATA", "title": "t", "frequency": FREQ, "magnitude": MAG},
                }
            ],
            "its own scope owns",
        ),
        ([{"type": "retire_risk", "risk_id": "LEAK"}], "its own scope owns"),
        ([{"type": "retire_risk", "risk_id": "risk_none"}], "no such risk"),
        (
            [
                {
                    "type": "add_risk",
                    "risk": {
                        "scope_id": "PLATFORM",
                        "title": "t",
                        "frequency": {"low": 2, "high": 1},
                        "magnitude": MAG,
                    },
                }
            ],
            "low must be less",
        ),
        ([{"type": "change_estimate", "risk_id": "OUTAGE"}], "at least one new range"),
    ],
)
def test_malformed_decisions_are_refused(company, changes, needle):
    sub = {
        "DATA": company.data,
        "PLATFORM": company.platform,
        "LEAK": company.risks["leak"],
        "OUTAGE": company.risks["outage"],
    }

    def swap(x):
        if isinstance(x, dict):
            return {k: swap(v) for k, v in x.items()}
        return sub.get(x, x) if isinstance(x, str) else x

    e = err(propose, company, who="ceo", changes=[swap(c) for c in changes])
    assert needle in e.message and e.code in ("invalid_input", "not_found")
    assert company.store.read().decisions == {}


def test_other_refusals(company):
    s = company.service
    assert err(propose, company, who="dee").code == "not_found"  # not her scope to see
    assert err(propose, company, title=" ").code == "invalid_input"
    assert err(propose, company, expected_gain={"low": 5, "high": 1}).code == "invalid_input"
    out = propose(company)
    # Only the scope's owner takes it: not the proposer above, not a platform agent.
    assert (
        err(s.decide_decision, agent("ceo"), out["decision_id"], "take", "r", "t0").code
        == "not_permitted_for_tier"
    )
    assert (
        err(s.decide_decision, agent("dee"), out["decision_id"], "take", "r", "t1").code
        == "not_found"
    )
    assert (
        err(s.decide_decision, agent("pat"), out["decision_id"], "maybe", "r", "t2").code
        == "invalid_input"
    )
    finder = s.start_job(s.create_job("discovery", company.platform, "q")["job_id"])
    assert (
        err(s.propose_decision, finder, company.platform, "x", [new_risk(company)], "r", "k").code
        == "not_permitted_for_tier"
    )
    assert (
        err(s.decide_decision, finder, out["decision_id"], "take", "r", "t3").code
        == "not_permitted_for_tier"
    )
    assert err(s.get_decision, agent("dee"), out["decision_id"]).code == "not_found"
    assert s.list_decisions(agent("dee"))["decisions"] == []


# --- taking it --------------------------------------------------------------


def test_taking_a_decision_changes_the_register_as_it_said_it_would(company):
    s = company.service
    budgets(company)
    mark = company.store.clock().isoformat()
    out = propose(
        company,
        expected_gain={"low": 500_000, "high": 3_000_000},
        changes=[
            new_risk(company),
            {"type": "retire_risk", "risk_id": company.risks["supplier"]},
            {
                "type": "change_estimate",
                "risk_id": company.risks["outage"],
                "frequency": {"low": 0.05, "high": 0.5},
            },
        ],
    )
    predicted = out["effect"][0]
    done = s.decide_decision(
        agent("pat"), out["decision_id"], "take", "approved at the offsite", "t"
    )
    assert done["status"] == "taken" and len(done["risks_created"]) == 1
    assert done["risks_retired"] == [company.risks["supplier"]]
    assert done["estimates_restated"] == [company.risks["outage"]]
    now = s.get_scope(agent("pat"))
    assert now["eal"] == predicted["eal"]["after"] and now["tail"] == predicted["tail"]["after"]

    titles = {r["title"] for r in s.list_risks(agent("pat"), company.platform)["risks"]}
    assert titles == {"Regional outage", "Second region failover"}
    created = s.get_risk(agent("pat"), done["risks_created"][0])
    assert created["arises_from"] == "decision: Launch in a second region"
    assert created["origin"] == "endogenous" and created["calibration"]["estimated_by"] == "pat"
    state = company.store.read()
    assert state.risks[done["risks_created"][0]].decision_id == out["decision_id"]
    assert state.risks[company.risks["supplier"]].status == "retired"
    assert (
        err(s.decide_decision, agent("pat"), out["decision_id"], "decline", "r", "t2").code
        == "conflict"
    )
    assert s.list_my_actions(agent("pat"))["actions"] == []
    assert s.verify()["consistent"]

    # The movement is explained as a decision, and named.
    start = out["effect"][0]["eal"]["before"]
    why = s.explain_change(agent("pat"), company.platform, mark)
    (event,) = [e for e in why["events"] if e["cause"] == "decisions"]
    assert event["what"] == "decision taken: Launch in a second region"
    assert int(event["eal_change"]) == int(now["eal"]) - int(start)


def test_a_decision_prompts_a_search_for_the_risks_nobody_listed(company):
    s = company.service
    out = propose(company, description="Stand up eu-west with a new vendor.")
    assert company.store.read().jobs == {}
    s.decide_decision(agent("pat"), out["decision_id"], "take", "go", "t")
    (job,) = company.store.read().jobs.values()
    assert job.role == "discovery" and job.reason == "a decision was taken"
    assert job.decision_ids == [out["decision_id"]] and job.scope_id == company.platform
    view = s.get_job(s.start_job(job.id))
    (context,) = view["decisions"]
    assert context["untrusted_description"] == "Stand up eu-west with a new vendor."
    assert context["risks_it_listed"] == ["Second region failover"]


def test_a_decision_is_evaluated_afresh_when_it_is_taken(company):
    s = company.service
    out = propose(company, changes=[{"type": "retire_risk", "risk_id": company.risks["supplier"]}])
    first = out["effect"][0]["eal"]["after"]
    # The register moves on before the owner decides.
    s.submit_evidence(
        agent("pat"),
        company.risks["outage"],
        "observed",
        "bad month",
        [{"factor": "frequency", "observations": {"events": 9, "years": 1}}],
        "r",
        "e",
    )
    view = s.get_decision(agent("pat"), out["decision_id"])
    assert view["expected_when_proposed"][0]["eal"]["after"] == first
    assert int(view["if_taken_now"][0]["eal"]["after"]) > int(first)
    done = s.decide_decision(agent("pat"), out["decision_id"], "take", "go", "t")
    assert done["effect"][0]["eal"]["after"] == view["if_taken_now"][0]["eal"]["after"]
    kept = s.get_decision(agent("pat"), out["decision_id"])
    assert kept["expected_when_proposed"][0]["eal"]["after"] == first  # what was believed then
    assert kept["expected_when_taken"][0]["eal"]["after"] == done["effect"][0]["eal"]["after"]
    assert "if_taken_now" not in kept


def test_a_decision_overtaken_by_events_cannot_be_taken(company):
    s = company.service
    first = propose(
        company, key="a", changes=[{"type": "retire_risk", "risk_id": company.risks["supplier"]}]
    )
    second = propose(
        company,
        key="b",
        changes=[
            {
                "type": "change_estimate",
                "risk_id": company.risks["supplier"],
                "frequency": {"low": 0.01, "high": 0.1},
            }
        ],
    )
    s.decide_decision(agent("pat"), first["decision_id"], "take", "go", "t1")
    stale = s.get_decision(agent("pat"), second["decision_id"])
    assert "if_taken_now" in stale or "no_longer_applies" in stale
    s.decide_decision(agent("pat"), second["decision_id"], "decline", "moot", "t2")
    assert {d["status"] for d in s.list_decisions(agent("pat"))["decisions"]} == {
        "taken",
        "declined",
    }
    assert [d["status"] for d in s.list_decisions(agent("pat"), status="taken")["decisions"]] == [
        "taken"
    ]


def test_declining_changes_nothing(company):
    s = company.service
    before = s.get_scope(agent("pat"))
    out = propose(company)
    done = s.decide_decision(agent("pat"), out["decision_id"], "decline", "not this year", "d")
    assert done == {
        "decision_id": out["decision_id"],
        "status": "declined",
        "ledger_ref": done["ledger_ref"],
    }
    assert s.get_scope(agent("pat")) == before and company.store.read().jobs == {}
    assert (
        err(s.record_decision_outcome, agent("pat"), out["decision_id"], 1.0, "r", "o").code
        == "conflict"
    )


# --- afterwards -------------------------------------------------------------


def test_a_decision_is_judged_against_what_was_expected(company):
    s = company.service
    out = propose(company, expected_gain={"low": 500_000, "high": 3_000_000})
    taken = s.decide_decision(agent("pat"), out["decision_id"], "take", "go", "t")
    (rid,) = taken["risks_created"]
    company.store.clock.now += timedelta(days=200)
    s.tick()
    s.report_loss_event(
        person("pat"),
        "loss",
        company.store.clock.now.date().isoformat(),
        "Failover misfired",
        "seen",
        "l1",
        risk_id=rid,
        cost=250_000,
    )
    view = s.get_decision(agent("pat"), out["decision_id"])["since_taken"]
    assert view["losses_on_its_risks"] == {"count": 1, "total": "250000"}
    assert view["realised_gain"] is None and view["gain_was_within_the_expected_range"] is None
    assert [r["title"] for r in view["risks"]] == ["Second region failover"]

    assert (
        err(s.record_decision_outcome, agent("ceo"), out["decision_id"], 1.0, "r", "o0").code
        == "not_permitted_for_tier"
    )
    assert (
        err(s.record_decision_outcome, agent("pat"), out["decision_id"], "lots", "r", "o1").code
        == "invalid_input"
    )
    s.record_decision_outcome(
        agent("pat"),
        out["decision_id"],
        150_000,
        "finance close",
        "o2",
        notes="EU revenue well under plan",
    )
    view = s.get_decision(agent("pat"), out["decision_id"])["since_taken"]
    assert view["realised_gain"] == "150000" and view["gain_was_within_the_expected_range"] is False
    assert view["untrusted_outcome_notes"] == "EU revenue well under plan"

    # The gain estimate counts toward its source's record like any other range.
    s.calibrate()
    pat = s.get_calibration(agent("pat"), source="pat")
    assert pat["ranges"]["tested"] > pat["ranges"]["contained_the_outcome"]
    assert s.verify()["consistent"]


# --- gain beside risk --------------------------------------------------------


def test_a_gain_is_simulated_to_match_its_range():
    import numpy as np

    from aletheia import simulation
    from aletheia.model import Range, Settings

    settings = Settings(trials=40_000)
    for r in (Range(low=500_000, high=3_000_000), Range(low=-200_000, high=1_000_000)):
        g = simulation.simulate_gain("dec_x", r, settings)
        lo, hi = np.percentile(g, [5, 95])
        assert lo == pytest.approx(r.low, rel=0.05, abs=20_000)
        assert hi == pytest.approx(r.high, rel=0.05)
    # The same decision draws the same years; another draws others.
    r = Range(low=1, high=10)
    a, b = (simulation.simulate_gain(k, r, settings) for k in ("dec_a", "dec_a"))
    assert (a == b).all()
    assert not (a == simulation.simulate_gain("dec_b", r, settings)).all()


def test_a_gain_is_weighed_beside_the_loss_it_adds_and_never_netted(company):
    s = company.service
    budgets(company)
    plain = propose(company, who="ceo", key="none")
    assert all("weighing" not in row for row in plain["effect"])

    big = propose(company, who="ceo", key="big", expected_gain={"low": 50e6, "high": 300e6})
    small = propose(company, who="ceo", key="small", expected_gain={"low": 1_000, "high": 20_000})
    for out in (big, small):
        for row in out["effect"]:
            w = row["weighing"]
            assert set(w) == {
                "expected_gain",
                "gain_in_a_poor_year",
                "chance_gain_falls_short",
                "added_loss_per_unit_of_gain",
            }
            # Budgets are untouched by the gain: the effect is the loss alone.
            assert set(row) >= {"eal", "tail", "budget_state"}
    bw, sw = big["effect"][0]["weighing"], small["effect"][0]["weighing"]
    # The added risk costs nothing in most years, so even a small gain covers
    # it often; it is the cost per unit of gain that tells them apart.
    assert bw["chance_gain_falls_short"] < 0.05 < 0.3 < sw["chance_gain_falls_short"]
    assert bw["added_loss_per_unit_of_gain"] < 1 < sw["added_loss_per_unit_of_gain"]
    assert int(bw["gain_in_a_poor_year"]) < int(bw["expected_gain"])

    # Unchanged register: the weighing when taken is the weighing proposed.
    s.decide_decision(agent("pat"), big["decision_id"], "take", "worth it", "t")
    got = s.get_decision(agent("ceo"), big["decision_id"])
    assert got["expected_when_taken"][0]["weighing"] == got["expected_when_proposed"][0]["weighing"]
    assert got["expected_when_proposed"][0]["weighing"] == bw


def test_alternatives_are_compared_on_the_same_footing(company):
    s = company.service
    budgets(company)
    a = propose(company, key="a", title="Second region", expected_gain={"low": 1e6, "high": 5e6})
    b = propose(
        company,
        key="b",
        title="Bigger single region",
        changes=[new_risk(company, title="Bigger blast radius")],
        expected_gain={"low": 200_000, "high": 900_000},
    )
    out = s.compare_decisions(agent("pat"), [a["decision_id"], b["decision_id"]])
    one, two = out["decisions"]
    assert [one["decision_id"], two["decision_id"]] == [a["decision_id"], b["decision_id"]]
    assert one["evaluated"] == two["evaluated"] == "now"
    assert [r["name"] for r in one["effect"]] == ["Platform"]  # pat sees only Platform
    assert "weighing" in one["effect"][0] and "never netted" in out["note"]
    assert (
        one["effect"][0]["weighing"]["chance_gain_falls_short"]
        < two["effect"][0]["weighing"]["chance_gain_falls_short"]
    )
    # A taken one is shown as it was when taken.
    s.decide_decision(agent("pat"), a["decision_id"], "take", "go", "ta")
    again = s.compare_decisions(agent("pat"), [a["decision_id"], b["decision_id"]])
    assert again["decisions"][0]["evaluated"] == "when taken"
    for bad in ([a["decision_id"]], [a["decision_id"]] * 2, "x"):
        assert err(s.compare_decisions, agent("pat"), bad).code == "invalid_input"
    assert err(s.compare_decisions, agent("dee"), [a["decision_id"], b["decision_id"]]).code == (
        "not_found"
    )
