"""The driver network: drivers held as beliefs, and drivers that move together."""

from datetime import timedelta

import numpy as np
import pytest
from scipy import stats

from aletheia import inference, simulation
from aletheia.model import AletheiaError, Driver, DriverInfluence, Range, Settings
from tests.conftest import add_risk, agent, person

S = Settings(trials=40_000)
RECESSION = {"id": "drv_recession", "name": "Recession", "range": {"low": 0.05, "high": 0.3}}


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def believed(company):
    """Give the fixture's recession driver a range in place of its fixed number."""
    company.service.set_driver(person("rita"), RECESSION, "outlook review", "range")
    return company.service


def eal(company, key):
    return int(company.service.get_risk(agent("ceo"), company.risks[key])["eal"])


def judged(s, who, key, ratio=None, worth=None, ref="auto", confidence=1.0):
    return s.submit_driver_evidence(
        who,
        "drv_recession",
        "judged",
        "a forecast",
        "what it implies",
        key,
        observations=worth,
        likelihood_ratio=ratio,
        threshold=0.2 if ratio else None,
        reasoning="leading indicators",
        source={"ref": key} if ref == "auto" else ref,
        confidence=confidence,
    )


# --- the arithmetic ---------------------------------------------------------


def test_a_driver_with_a_range_is_a_belief_and_a_fixed_one_is_not():
    fixed = Driver(id="d", name="d", probability=0.2)
    assert inference.driver_belief(fixed) is None
    held = Driver(
        id="d",
        name="d",
        range=Range(low=0.05, high=0.3),
        prior=inference.fit_beta(Range(low=0.05, high=0.3)),
    )
    b = inference.driver_belief(held)
    dist = stats.beta(b.a, b.b)
    assert dist.ppf(0.05) == pytest.approx(0.05, abs=1e-4) and dist.ppf(0.95) == pytest.approx(
        0.3, abs=1e-4
    )
    for bad in (
        {"probability": 0.2, "range": {"low": 0.1, "high": 0.2}},
        {},
        {"range": {"low": 0.5, "high": 1.5}},
    ):
        with pytest.raises(ValueError):
            Driver(id="d", name="d", **bad)


def test_a_believed_driver_is_present_as_often_as_its_belief_says():
    prior = inference.fit_beta(Range(low=0.05, high=0.3))
    held = Driver(id="d", name="d", range=Range(low=0.05, high=0.3), prior=prior)
    on = simulation.simulate_driver(held, {}, S)
    assert on.mean() == pytest.approx(prior.a / (prior.a + prior.b), abs=0.01)
    # A fixed driver is simulated exactly as it always was.
    fixed = Driver(id="d", name="d", probability=0.2)
    assert np.array_equal(
        simulation.simulate_driver(fixed, {}, S), simulation._uniform(S, "driver", "d") < 0.2
    )


def test_an_influenced_driver_is_more_likely_when_its_influence_is_present():
    parent = Driver(id="p", name="p", probability=0.2)
    child = Driver(
        id="c",
        name="c",
        probability=0.1,
        influenced_by=[DriverInfluence(driver_id="p", odds_multiplier=6)],
    )
    p_on = simulation.simulate_driver(parent, {}, S)
    c_on = simulation.simulate_driver(child, {"p": p_on}, S)
    alone = simulation.simulate_driver(child.model_copy(update={"influenced_by": []}), {}, S)
    assert c_on[~p_on].mean() == pytest.approx(0.1, abs=0.01)
    assert c_on[p_on].mean() == pytest.approx(0.6 / 1.5, abs=0.02)  # odds 1:9 times 6
    assert c_on.mean() > alone.mean()
    assert (c_on >= alone).all()  # never less likely in any simulated year
    weaker = child.model_copy(
        update={"influenced_by": [DriverInfluence(driver_id="p", odds_multiplier=0.2)]}
    )
    assert simulation.simulate_driver(weaker, {"p": p_on}, S)[p_on].mean() < 0.05
    assert simulation.driver_signature(
        {"p": parent, "c": child}, "c"
    ) != simulation.driver_signature({"p": parent, "c": weaker}, "c")


# --- drivers in the register ------------------------------------------------


def test_giving_a_driver_a_range_makes_it_a_belief(company):
    s = company.service
    fixed = s.list_drivers(agent("pat"))["drivers"][0]
    assert fixed["held_as"] == "a fixed number" and "on_its_own" not in fixed
    assert fixed["probability_in_a_year"] == pytest.approx(0.15, abs=0.03)
    before = eal(company, "supplier")
    believed(company)
    held = s.get_driver(agent("pat"), "drv_recession")
    assert held["held_as"] == "a belief updated by evidence" and held["evidence_count"] == 0
    assert held["on_its_own"]["p5"] == pytest.approx(0.05, abs=1e-3)
    assert held["chain"][0]["from_range"]["high"] == 0.3
    assert [r["title"] for r in held["risks"]] == ["Supplier compromise"]
    assert eal(company, "supplier") != before
    assert s.get_driver(agent("dee"), "drv_recession")["risks"] == []  # none of hers depend on it
    assert err(s.get_driver, agent("pat"), "drv_none").code == "not_found"


def test_what_happened_updates_the_driver_and_every_risk_that_depends_on_it(company):
    s = believed(company)
    start = company.store.clock().isoformat()
    supplier, outage = eal(company, "supplier"), eal(company, "outage")
    out = s.submit_driver_evidence(
        agent("rita"),
        "drv_recession",
        "observed",
        "Three recessions in the last ten years.",
        "national statistics",
        "o1",
        observations={"years": 10, "occurred": 3},
        source={"ref": "stats-office"},
    )
    assert (
        out["outcome"] == "applied" and out["probability"]["after"] > out["probability"]["before"]
    )
    assert int(out["effect_on_the_company"]["eal"]["after"]) > int(
        out["effect_on_the_company"]["eal"]["before"]
    )
    assert eal(company, "supplier") > supplier and eal(company, "outage") == outage
    chain = s.get_driver(agent("pat"), "drv_recession")["chain"]
    assert chain[-1]["observations"] == {"years": 10, "occurred": 3}
    assert chain[-1]["summary"]["mean"] == out["probability"]["after"]
    assert chain[-1]["summary"]["evidence_weight_years"] == pytest.approx(
        chain[0]["summary"]["evidence_weight_years"] + 10, abs=0.01
    )
    why = s.explain_change(agent("ceo"), company.root, start)
    assert [(e["cause"], e["what"]) for e in why["events"]] == [
        ("outside_changes", "the outlook changed: Recession")
    ]
    assert [r["title"] for r in why["by_risk"]] == ["Supplier compromise"]
    # Someone who cannot see the company is not shown its figures.
    quiet = s.submit_driver_evidence(
        agent("pat"),
        "drv_recession",
        "observed",
        "x",
        "r",
        "o2",
        observations={"years": 2, "occurred": 0},
        source={"ref": "another"},
    )
    assert "effect_on_the_company" not in quiet and quiet["outcome"] == "applied"
    assert s.verify()["consistent"]


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({"kind": "observed", "observations": {"years": 0, "occurred": 0}}, "years > 0"),
        ({"kind": "observed", "observations": {"years": 2, "occurred": 3}}, "more years than"),
        ({"kind": "observed", "observations": {"years": 2.5, "occurred": 1}}, "whole numbers"),
        ({"kind": "observed"}, "observations"),
        ({"kind": "guess"}, "kind"),
        ({"kind": "judged", "likelihood_ratio": 2, "threshold": 0.2}, "confidence"),
        (
            {"kind": "judged", "likelihood_ratio": 2, "threshold": 0.2, "confidence": 0.5},
            "reasoning",
        ),
        ({"kind": "judged", "confidence": 0.5, "reasoning": "r"}, "either"),
        (
            {
                "kind": "judged",
                "likelihood_ratio": 2,
                "threshold": 1.4,
                "confidence": 0.5,
                "reasoning": "r",
            },
            "probability between 0 and 1",
        ),
    ],
)
def test_malformed_driver_evidence_is_refused(company, kw, needle):
    s = believed(company)
    kw = dict(kw)
    kind = kw.pop("kind")
    e = err(
        s.submit_driver_evidence,
        agent("rita"),
        "drv_recession",
        kind,
        "x",
        "r",
        "k",
        **kw,
    )
    assert e.code == "invalid_input" and needle in e.message
    assert s.get_driver(agent("rita"), "drv_recession")["evidence_count"] == 0


def test_other_refusals(company):
    s = company.service
    fixed = err(
        s.submit_driver_evidence,
        agent("rita"),
        "drv_recession",
        "observed",
        "x",
        "r",
        "k",
        observations={"years": 10, "occurred": 1},
    )
    assert fixed.code == "invalid_input" and "fixed number" in fixed.message
    believed(company)
    assert (
        err(
            s.submit_driver_evidence,
            agent("rita"),
            "drv_none",
            "observed",
            "x",
            "r",
            "k",
            observations={"years": 1, "occurred": 0},
        ).code
        == "not_found"
    )
    s.submit_driver_evidence(
        agent("rita"),
        "drv_recession",
        "observed",
        "x",
        "r",
        "k1",
        observations={"years": 5, "occurred": 1},
        source={"ref": "a"},
    )
    for source in ({"ref": "a"}, {"ref": "b", "derived_from": "a"}):
        assert (
            err(
                s.submit_driver_evidence,
                agent("rita"),
                "drv_recession",
                "observed",
                "x",
                "r",
                "k2",
                observations={"years": 5, "occurred": 1},
                source=source,
            ).code
            == "conflict"
        )


# --- judgements about the world ---------------------------------------------


def test_a_small_judgement_about_the_world_is_applied_and_a_large_one_waits(company):
    s = believed(company)
    small = judged(s, agent("pat"), "j1", worth={"years": 0.05, "occurred": 0})
    assert small["outcome"] == "applied"
    before = s.get_scope(agent("ceo"), company.root)["eal"]
    large = judged(s, agent("pat"), "j2", ratio=20.0)
    assert large["outcome"] == "proposed" and large["awaiting"] == "the risk function"
    assert "Moves the company's" in large["reason"]
    assert s.get_scope(agent("ceo"), company.root)["eal"] == before
    # It is the risk function's to decide, not any scope owner's.
    (item,) = s.list_my_actions(agent("rita"))["actions"]
    assert (
        item["kind"] == "driver_evidence" and item["title"] == "Evidence on the driver: Recession"
    )
    assert item["evidence"][0]["likelihood_ratio"] == 20.0
    assert (
        s.list_my_actions(agent("ceo"))["actions"]
        == s.list_my_actions(agent("pat"))["actions"]
        == []
    )
    for who in ("ceo", "pat"):
        assert (
            err(s.decide_proposal, agent(who), large["proposal_id"], "accept", "r", f"d{who}").code
            == "not_permitted_for_tier"
        )
    assert (
        err(
            s.decide_proposal,
            agent("rita"),
            large["proposal_id"],
            "amend",
            "r",
            "da",
            amendments={"x": 1},
        ).code
        == "invalid_input"
    )
    done = s.decide_proposal(agent("rita"), large["proposal_id"], "accept", "agreed", "d")
    assert int(done["effect_on_the_company"]["eal"]["after"]) > int(before)
    assert (
        s.get_scope(agent("ceo"), company.root)["eal"]
        == done["effect_on_the_company"]["eal"]["after"]
    )
    chain = s.get_driver(agent("pat"), "drv_recession")["chain"]
    assert [c.get("applied_without_owner") for c in chain[1:]] == [True, False]
    assert s.verify()["consistent"]


def test_what_always_goes_to_the_risk_function(company):
    s = believed(company)
    unsourced = judged(s, agent("pat"), "j1", worth={"years": 0.05, "occurred": 0}, ref=None)
    assert unsourced["outcome"] == "proposed" and "No source" in unsourced["reason"]
    s.decide_proposal(agent("rita"), unsourced["proposal_id"], "reject", "no source", "d")
    assert s.get_driver(agent("pat"), "drv_recession")["evidence_count"] == 0
    # A budget sitting just above its warning line: a small improvement crosses it.
    eal_now = int(s.get_scope(agent("pat"))["eal"])
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e9, "tail": 1e10},
        allocations={company.platform: {"eal": eal_now / 0.8001, "tail": 1e9}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    assert s.get_scope(agent("pat"))["limits"]["eal"]["state"] == "warning"
    out = judged(s, agent("pat"), "j2", worth={"years": 0.3, "occurred": 0})
    assert out["outcome"] == "proposed"
    assert out["reason"] == "Would move Platform from warning to within."


def test_an_update_agent_may_judge_the_world_and_a_discovery_agent_may_not(company):
    s = believed(company)
    updater = s.start_job(s.create_job("update", company.platform, "q")["job_id"])
    finder = s.start_job(s.create_job("discovery", company.platform, "q")["job_id"])
    out = judged(s, updater, "j1", worth={"years": 0.05, "occurred": 0})
    assert out["outcome"] == "applied" and "effect_on_the_company" not in out
    step = s.get_driver(agent("rita"), "drv_recession")["chain"][-1]
    assert step["submitted_by"] == updater.id and step["job_id"] == updater.job_id
    assert (
        err(judged, s, finder, "j2", worth={"years": 0.05, "occurred": 0}).code
        == "not_permitted_for_tier"
    )
    assert err(s.set_driver, updater, RECESSION, "r", "k").code == "not_permitted_for_tier"


# --- maintaining drivers ----------------------------------------------------


def test_drivers_that_move_together_raise_the_company_tail(company):
    s = believed(company)
    s.set_driver(
        person("rita"),
        {"id": "drv_vendor", "name": "Vendor failure", "probability": 0.05},
        "new",
        "v1",
    )
    add_risk(
        s,
        "dee",
        company.data,
        "Processor outage",
        origin="exogenous",
        arises_from=None,
        drivers=[{"driver_id": "drv_vendor", "frequency_multiplier": 8}],
    )
    apart = s.get_scope(agent("ceo"), company.root)
    alone = s.get_driver(agent("ceo"), "drv_vendor")["probability_in_a_year"]
    s.set_driver(
        person("rita"),
        {
            "id": "drv_vendor",
            "name": "Vendor failure",
            "probability": 0.05,
            "influenced_by": [{"driver_id": "drv_recession", "odds_multiplier": 10}],
        },
        "vendors fail in recessions",
        "v2",
    )
    together = s.get_scope(agent("ceo"), company.root)
    vendor = s.get_driver(agent("ceo"), "drv_vendor")
    assert vendor["probability_in_a_year"] > alone
    assert vendor["influenced_by"] == [
        {"driver_id": "drv_recession", "name": "Recession", "odds_multiplier": 10}
    ]
    assert s.get_driver(agent("ceo"), "drv_recession")["influences"] == ["Vendor failure"]
    assert int(together["tail"]) > int(apart["tail"]) and int(together["eal"]) > int(apart["eal"])
    # Evidence about the recession now reaches the vendor risk through the vendor driver.
    before = int(s.get_scope(agent("dee"))["eal"])
    s.submit_driver_evidence(
        agent("rita"),
        "drv_recession",
        "observed",
        "x",
        "r",
        "o",
        observations={"years": 10, "occurred": 6},
    )
    assert int(s.get_scope(agent("dee"))["eal"]) > before


def test_what_the_risk_function_can_and_cannot_set(company):
    s = believed(company)
    s.set_driver(
        person("rita"),
        {
            "id": "a",
            "name": "A",
            "probability": 0.1,
            "influenced_by": [{"driver_id": "drv_recession", "odds_multiplier": 2}],
        },
        "r",
        "a",
    )
    loop = err(
        s.set_driver,
        person("rita"),
        RECESSION | {"influenced_by": [{"driver_id": "a", "odds_multiplier": 2}]},
        "r",
        "loop",
    )
    assert loop.code == "invalid_input" and "influence itself" in loop.message
    for bad in (
        {
            "id": "b",
            "name": "B",
            "probability": 0.1,
            "influenced_by": [{"driver_id": "missing", "odds_multiplier": 2}],
        },
        {
            "id": "b",
            "name": "B",
            "probability": 0.1,
            "influenced_by": [{"driver_id": "b", "odds_multiplier": 2}],
        },
        {"id": "b", "name": "B", "probability": 0.1, "range": {"low": 0.1, "high": 0.2}},
        {"id": "b", "name": "B"},
        {"id": "b", "name": "B", "probability": 0.1, "prior": {"a": 1, "b": 1}},
        {
            "id": "b",
            "name": "B",
            "probability": 0.1,
            "influenced_by": [{"driver_id": "a", "odds_multiplier": 0}],
        },
    ):
        assert err(s.set_driver, person("rita"), bad, "r", f"bad{id(bad)}").code == "invalid_input"
    assert err(s.set_driver, person("ceo"), RECESSION, "r", "x").code == "not_permitted_for_tier"
    assert err(s.set_driver, agent("rita"), RECESSION, "r", "y").code == "not_permitted_for_tier"


def test_restating_a_range_keeps_what_has_been_observed(company):
    s = believed(company)
    s.submit_driver_evidence(
        agent("rita"),
        "drv_recession",
        "observed",
        "x",
        "r",
        "o",
        observations={"years": 10, "occurred": 3},
    )
    s.set_driver(person("rita"), RECESSION | {"range": {"low": 0.01, "high": 0.1}}, "rethink", "r2")
    d = s.get_driver(agent("rita"), "drv_recession")
    assert d["evidence_count"] == 1 and d["chain"][0]["from_range"]["high"] == 0.1
    assert d["chain"][0]["summary"]["mean"] < 0.06 < d["chain"][1]["summary"]["mean"]
    # Going back to a fixed number sets the belief, and its evidence, aside.
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "probability": 0.15},
        "simplify",
        "r3",
    )
    assert s.get_driver(agent("rita"), "drv_recession")["held_as"] == "a fixed number"
    assert s.verify()["consistent"]


# --- a risk that needs its driver ------------------------------------------------


def test_a_risk_that_requires_its_driver_cannot_happen_without_it(company):
    s = company.service
    s.set_driver(
        person("rita"), {"id": "drv_machine", "name": "It exists", "probability": 0.25}, "t", "m"
    )
    spec = {
        "origin": "exogenous",
        "arises_from": None,
        "frequency": {"low": 0.8, "high": 1.2},  # about once a year, when it exists
        "drivers": [{"driver_id": "drv_machine", "requires": True}],
    }
    needs = add_risk(s, "pat", company.platform, "Needs the machine", **spec)
    view = s.get_risk(agent("pat"), needs)
    assert view["drivers"] == [
        {
            "driver_id": "drv_machine",
            "frequency_multiplier": 1.0,
            "requires": True,
            "severity_multiplier": None,
            "strikes": None,
        }
    ]
    # A quarter of years have the driver, and only those have events.
    assert view["events_per_year"] == pytest.approx(0.25, abs=0.04)
    always = add_risk(
        s,
        "pat",
        company.platform,
        "Happens anyway",
        **spec | {"drivers": [{"driver_id": "drv_machine", "frequency_multiplier": 1.0}]},
    )
    assert s.get_risk(agent("pat"), always)["events_per_year"] == pytest.approx(1.0, abs=0.08)
    (driver,) = [d for d in s.list_drivers(agent("pat"))["drivers"] if d["name"] == "It exists"]
    assert {r["title"]: r["requires"] for r in driver["risks"]} == {
        "Needs the machine": True,
        "Happens anyway": False,
    }
    # A link says how the risk depends on the driver, one way or the other.
    with pytest.raises(AletheiaError) as e:
        add_risk(
            s, "pat", company.platform, "x", **spec | {"drivers": [{"driver_id": "drv_machine"}]}
        )
    assert "frequency_multiplier, requires" in e.value.message


def test_quiet_time_says_nothing_about_a_risk_whose_driver_may_be_absent(company):
    s = company.service
    s.set_driver(
        person("rita"), {"id": "drv_machine", "name": "It exists", "probability": 0.05}, "t", "m"
    )
    needs = add_risk(
        s,
        "pat",
        company.platform,
        "Needs the machine",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.5, "high": 2},
        drivers=[{"driver_id": "drv_machine", "requires": True}],
    )
    before = s.get_risk(agent("pat"), needs)["estimate"]["frequency"]["mean"]
    company.store.clock.now += timedelta(days=400)
    s.tick()
    after = s.get_risk(agent("pat"), needs)
    assert after["estimate"]["frequency"]["mean"] == before and after["evidence_count"] == 0
    # An ordinary risk does learn from the same quiet year.
    assert s.get_risk(agent("pat"), company.risks["outage"])["evidence_count"] >= 1


def test_a_judgement_about_the_world_can_be_tried_first(company):
    """As for a risk: the move a judgement makes is shown before it is
    submitted, and the result says the same."""
    s = believed(company)
    change = {
        "type": "driver_evidence",
        "driver_id": "drv_recession",
        "likelihood_ratio": 20.0,
        "threshold": 0.2,
        "confidence": 1.0,
    }
    ledger = len(company.store.entries())
    tried = s.what_if(agent("pat"), company.platform, [change])
    assert len(company.store.entries()) == ledger
    (d,) = tried["drivers"]
    assert d["driver_id"] == "drv_recession" and d["risks_depending_on_it"] >= 1
    assert d["moves"]["mean_times"] > 1 and d["moves"]["to"]["p50"] > d["moves"]["from"]["p50"]
    row = tried["scopes"][0]
    assert int(row["after"]["eal"]) > int(row["before"]["eal"])

    out = judged(s, agent("pat"), "j1", ratio=20.0)
    assert out["probability_moves"] == d["moves"]
    assert out["outcome"] == "proposed"
    # Not again from the same source while it waits.
    again = err(judged, s, agent("pat"), "j2", ratio=40.0, ref={"ref": "j1"})
    assert again.code == "conflict" and out["proposal_id"] in again.message
    # Someone else may still submit from it.
    other = judged(s, agent("ceo"), "j3", worth={"years": 0.05, "occurred": 0}, ref={"ref": "j1"})
    assert other["outcome"] in ("applied", "proposed")

    for bad, needle in (
        ({"confidence": None}, "confidence"),
        ({"driver_id": "nope"}, "driver"),
    ):
        e = err(s.what_if, agent("pat"), company.platform, [change | bad])
        assert needle in e.message


def test_a_what_if_holds_a_driver_present_or_absent_and_changes_a_link(company):
    s, pat = company.service, agent("pat")
    supplier = company.risks["supplier"]
    ledger = len(company.store.entries())

    def tail(changes):
        out = s.what_if(pat, company.platform, changes)
        return out, int(out["scopes"][0]["after"]["eal"]), int(out["scopes"][0]["before"]["eal"])

    # The year the recession happens, and a world without it.
    held = {"type": "set_driver", "driver_id": "drv_recession"}
    there, with_it, now = tail([held | {"probability": 1}])
    gone, without, _ = tail([held | {"probability": 0}])
    assert without < now < with_it
    (d,) = there["drivers"]
    assert d["present_in_a_year"] == {"before": d["present_in_a_year"]["before"], "after": 1.0}
    assert 0.1 < d["present_in_a_year"]["before"] < 0.2 and d["risks_depending_on_it"] >= 1
    assert gone["drivers"][0]["present_in_a_year"]["after"] == 0.0

    # A link made stronger, said as it may be proposed; and dropped.
    link = {"type": "set_link", "risk_id": supplier, "driver_id": "drv_recession"}
    _, stronger, _ = tail([link | {"link": {"frequency_multiplier": 9}}])
    _, as_two, _ = tail([link | {"link": {"frequency_with": 9, "frequency_without": 1}}])
    # A link of 1 is no link: the risk no longer cares whether the driver is present.
    none = link | {"link": {"frequency_multiplier": 1}}
    _, dropped, _ = tail([none])
    assert dropped < now < stronger == as_two
    assert tail([none, held | {"probability": 1}])[1] == dropped
    # A link added where there was none.
    outage = company.risks["outage"]
    added = {"type": "set_link", "risk_id": outage, "driver_id": "drv_recession"}
    assert tail([added | {"link": {"frequency_multiplier": 4}}])[1] > now
    remove = {"type": "remove_link", "risk_id": outage, "driver_id": "drv_recession"}
    assert tail([added | {"link": {"frequency_multiplier": 4}}, remove])[1] == now
    # An exogenous risk keeps at least one driver, in a what-if as anywhere.
    last = {"type": "remove_link", "risk_id": supplier, "driver_id": "drv_recession"}
    assert "at least one driver" in err(s.what_if, pat, company.platform, [last]).message

    assert len(company.store.entries()) == ledger
    assert s.get_risk(pat, supplier)["drivers"][0]["frequency_multiplier"] == 3
    for bad, needle in (
        (held | {"probability": 1.5}, "from 0 (never) to 1"),
        (held | {"probability": True}, "from 0 (never) to 1"),
        ({"type": "set_driver", "driver_id": "nope", "probability": 1}, "driver"),
        (link | {"link": {"frequency_multiplier": -1}}, "frequency_multiplier"),
        (link | {"link": 3}, "as propose_risk takes it"),
        ({"type": "remove_link", "risk_id": outage, "driver_id": "drv_recession"}, "not linked"),
        (link | {"driver_id": "nope", "link": {}}, "driver"),
        ({"type": "set_driver", "driver_id": "drv_recession"}, "probability"),
    ):
        assert needle in err(s.what_if, pat, company.platform, [bad]).message
    # Someone who may not see the risk cannot try a link on it.
    assert err(s.what_if, agent("dee"), company.data, [link | {"link": {}}]).code == "not_found"
