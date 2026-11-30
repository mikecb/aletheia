"""Judged evidence and the autonomy tiers (DESIGN 5.2, 8.3)."""

import math
from datetime import timedelta

import pytest
from scipy import integrate, stats

from aletheia import inference
from aletheia.model import AletheiaError, Beliefs, GammaBelief, Range
from tests.conftest import add_risk, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def beliefs():
    return Beliefs(
        frequency=inference.fit_gamma(Range(low=0.1, high=2.0)),
        vulnerability=inference.fit_beta(Range(low=0.05, high=0.4)),
        magnitude=inference.fit_lognormal(Range(low=20_000, high=600_000), 4),
    )


def mean(g: GammaBelief) -> float:
    return g.shape / g.rate


# --- the arithmetic ---------------------------------------------------------


def test_a_judgement_counts_for_as_much_as_its_weight():
    b = beliefs()
    full = inference.update(b, "frequency", {"events": 4, "years": 1})
    half = inference.update(b, "frequency", {"events": 4, "years": 1}, weight=0.5)
    assert mean(b.frequency) < mean(half.frequency) < mean(full.frequency)
    assert half.frequency.shape == pytest.approx(b.frequency.shape + 2)
    # What something is "worth" may be a fraction; a count that was observed may not.
    inference.update(b, "frequency", {"events": 0.5, "years": 0.25}, whole=False)
    with pytest.raises(AletheiaError):
        inference.update(b, "frequency", {"events": 0.5, "years": 0.25})
    for bad in (0, -0.1, 1.5):
        with pytest.raises(AletheiaError):
            inference.update(b, "frequency", {"events": 1, "years": 1}, weight=bad)


def test_a_likelihood_ratio_is_bayes_rule_fitted_back_to_the_family():
    b = beliefs()
    f = b.frequency
    prior = stats.gamma(f.shape, scale=1 / f.rate)
    after = inference.update_ratio(b, "frequency", 3.0, 1.0).frequency

    def weight(x):
        return (3.0 if x >= 1.0 else 1.0) * prior.pdf(x)

    z = integrate.quad(weight, 0, 1)[0] + integrate.quad(weight, 1, 60)[0]
    exact = (
        integrate.quad(lambda x: x * weight(x), 0, 1)[0]
        + integrate.quad(lambda x: x * weight(x), 1, 60)[0]
    ) / z
    assert mean(after) == pytest.approx(exact, rel=1e-6)
    second = (
        integrate.quad(lambda x: x * x * weight(x), 0, 1)[0]
        + integrate.quad(lambda x: x * x * weight(x), 1, 60)[0]
    ) / z
    assert after.shape / after.rate**2 == pytest.approx(second - exact**2, rel=1e-5)
    assert mean(after) > mean(f)


def test_what_a_likelihood_ratio_does_and_does_not_do():
    b = beliefs()
    assert inference.update_ratio(b, "frequency", 1.0, 1.0).frequency.shape == pytest.approx(
        b.frequency.shape, rel=1e-12
    )  # a ratio of 1 is not evidence
    same = inference.update_ratio(b, "magnitude", 1.0, 50_000).magnitude
    assert same.mu == pytest.approx(b.magnitude.mu) and same.tau2 == pytest.approx(b.magnitude.tau2)
    up = inference.update_ratio(b, "frequency", 4.0, 1.0)
    down = inference.update_ratio(b, "frequency", 0.25, 1.0)
    faint = inference.update_ratio(b, "frequency", 4.0, 1.0, weight=0.2)
    assert mean(down.frequency) < mean(b.frequency) < mean(faint.frequency) < mean(up.frequency)
    v = inference.update_ratio(b, "vulnerability", 5.0, 0.3).vulnerability
    assert v.a / (v.a + v.b) > b.vulnerability.a / (b.vulnerability.a + b.vulnerability.b)
    m = inference.update_ratio(b, "magnitude", 5.0, 500_000).magnitude
    assert m.mu > b.magnitude.mu and m.sigma2 == b.magnitude.sigma2
    # Later observed evidence still updates the fitted belief in closed form.
    later = inference.update(up, "frequency", {"events": 0, "years": 3})
    assert later.frequency.rate == pytest.approx(up.frequency.rate + 3)


@pytest.mark.parametrize(
    "factor,ratio,threshold",
    [
        ("frequency", 0, 1.0),
        ("frequency", -2, 1.0),
        ("frequency", math.inf, 1.0),
        ("frequency", 2, None),
        ("frequency", 2, 0),
        ("vulnerability", 2, 1.5),
        ("magnitude", 2, -5),
        ("severity", 2, 1.0),
    ],
)
def test_unusable_likelihood_ratios_are_rejected(factor, ratio, threshold):
    with pytest.raises(AletheiaError) as e:
        inference.update_ratio(beliefs(), factor, ratio, threshold)
    assert e.value.code == "invalid_input"


# --- the tiers --------------------------------------------------------------


def judged(s, who, risk_id, key, effect, ref="auto", confidence=1.0, **kw):
    source = {"ref": key if ref == "auto" else ref} if ref else None
    return s.submit_evidence(
        agent(who),
        risk_id,
        "judged",
        "a report",
        [{"factor": "frequency", "reasoning": "bears on how often", **effect}],
        "what it means for this risk",
        key,
        source,
        confidence,
        **kw,
    )


SMALL = {"equivalent_observations": {"events": 0, "years": 0.016}}
LARGE = {"likelihood_ratio": 3.0, "threshold": 1.0}


def test_a_small_sourced_judgement_is_applied_at_once(company):
    s, rid = company.service, company.risks["leak"]
    out = judged(s, "dee", rid, "j1", SMALL)
    assert out["outcome"] == "applied" and "threshold" in out["reason"]
    assert int(out["effect"]["eal"]["after"]) < int(out["effect"]["eal"]["before"])
    assert out["effect"]["eal"]["after"] == s.get_scope(agent("dee"))["eal"]
    step = s.get_estimate_history(agent("dee"), rid, "frequency")["chain"][-1]
    assert step["kind"] == "judged" and step["applied_without_owner"] is True
    assert step["equivalent_observations"] == {"events": 0, "years": 0.016}
    assert step["untrusted_reasoning"] == "bears on how often" and step["weight"] == 1.0
    assert s.list_my_actions(agent("dee"))["actions"] == []


def test_a_material_judgement_waits_for_the_owner(company):
    s, rid = company.service, company.risks["leak"]
    before = s.get_scope(agent("dee"))["eal"]
    out = judged(s, "ceo", rid, "j1", LARGE, confidence=0.8)
    assert out["outcome"] == "proposed" and out["awaiting"] == "dee"
    assert "Moves Data's expected loss by" in out["reason"] and "2% threshold" in out["reason"]
    assert int(out["effect"]["eal"]["after"]) > int(before)  # the preview
    assert s.get_scope(agent("dee"))["eal"] == before  # the register
    (item,) = s.list_my_actions(agent("dee"))["actions"]
    assert item["kind"] == "evidence" and item["title"] == "Evidence on: Data leak"
    assert item["why_it_needs_you"] == out["reason"]
    assert item["evidence"][0]["likelihood_ratio"] == 3.0 and item["evidence"][0]["weight"] == 0.8
    assert (
        err(s.decide_proposal, agent("ceo"), out["proposal_id"], "accept", "r", "d0").code
        == "not_permitted_for_tier"
    )

    done = s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "agreed", "d1")
    assert (
        done["status"] == "accepted"
        and done["effect"]["eal"]["after"] == out["effect"]["eal"]["after"]
    )
    assert s.get_scope(agent("dee"))["eal"] == out["effect"]["eal"]["after"]
    step = s.get_estimate_history(agent("dee"), rid, "frequency")["chain"][-1]
    assert step["applied_without_owner"] is False and step["submitted_by"] == "ceo"
    assert s.verify()["consistent"]


def test_the_owner_can_reject_or_amend_a_judgement(company):
    s, rid = company.service, company.risks["leak"]
    before = s.get_scope(agent("dee"))["eal"]
    first = judged(s, "ceo", rid, "j1", LARGE)
    s.decide_proposal(agent("dee"), first["proposal_id"], "reject", "not specific to us", "d1")
    assert s.get_scope(agent("dee"))["eal"] == before
    assert s.get_risk(agent("dee"), rid)["evidence_count"] == 0

    second = judged(s, "ceo", rid, "j2", LARGE)
    assert (
        err(
            s.decide_proposal,
            agent("dee"),
            second["proposal_id"],
            "amend",
            "r",
            "d2",
            amendments={"frequency": {"low": 1, "high": 2}},
        ).code
        == "invalid_input"
    )
    done = s.decide_proposal(
        agent("dee"),
        second["proposal_id"],
        "amend",
        "less than that",
        "d3",
        amendments={
            "effects": [
                {
                    "factor": "frequency",
                    "likelihood_ratio": 1.5,
                    "threshold": 1.0,
                    "reasoning": "weaker",
                }
            ]
        },
    )
    assert done["amended"] and int(before) < int(s.get_scope(agent("dee"))["eal"]) < int(
        second["effect"]["eal"]["after"]
    )


def test_what_always_goes_to_the_owner(company):
    s = company.service
    # No source attached.
    out = judged(s, "dee", company.risks["leak"], "j1", SMALL, ref=None)
    assert out["outcome"] == "proposed" and "No source" in out["reason"]
    # Any change to an intangible risk, however small.
    rid = add_risk(
        s,
        "dee",
        company.data,
        "Licence lapse",
        harm_class="licence_to_operate",
        frequency={"low": 0.001, "high": 0.02},
    )
    out = judged(s, "dee", rid, "j2", SMALL)
    assert out["outcome"] == "proposed" and "intangible" in out["reason"]


def test_a_small_judgement_that_would_change_a_budget_state_waits(company):
    s, rid = company.service, company.risks["leak"]
    eal = int(s.get_scope(agent("dee"))["eal"])
    # Data sits a hair above the warning line; a small improvement crosses it.
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e9, "tail": 1e10},
        allocations={company.data: {"eal": eal / 0.8002, "tail": 1e9}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    assert s.get_scope(agent("dee"))["limits"]["eal"]["state"] == "warning"
    out = judged(s, "dee", rid, "j1", SMALL)
    assert (
        out["outcome"] == "proposed" and out["reason"] == "Would move Data from warning to within."
    )


def test_the_threshold_cannot_be_passed_in_slices(company):
    s, rid = company.service, company.risks["leak"]
    outcomes = []
    for i in range(8):
        out = judged(s, "dee", rid, f"j{i}", SMALL)
        outcomes.append(out["outcome"])
        if out["outcome"] == "proposed":
            break
    assert outcomes[0] == "applied" and outcomes[-1] == "proposed" and 3 <= len(outcomes) <= 7
    e = out["effect"]["eal"]
    assert abs(int(e["after"]) / int(e["before"]) - 1) < 0.02  # small on its own
    assert "counting everything applied without the owner in the last 30 days" in out["reason"]
    # Once those have aged out of the window, a small judgement is small again.
    company.store.clock.now += timedelta(days=31)
    assert judged(s, "dee", rid, "later", SMALL)["outcome"] == "applied"


def test_observed_evidence_is_never_held_back(company):
    s, rid = company.service, company.risks["leak"]
    out = s.submit_evidence(
        agent("ceo"),
        rid,
        "observed",
        "incidents",
        [{"factor": "frequency", "observations": {"events": 20, "years": 1}}],
        "review",
        "o1",
    )
    assert (
        out["outcome"] == "applied" and out["reason"] == "Observed evidence is applied at any size."
    )
    assert int(out["effect"]["eal"]["after"]) > 5 * int(out["effect"]["eal"]["before"])


@pytest.mark.parametrize(
    "confidence,effect,needle",
    [
        (None, SMALL, "confidence"),
        (0, SMALL, "confidence"),
        (1.2, SMALL, "confidence"),
        (0.5, {"likelihood_ratio": 2.0, "threshold": 1.0, "equivalent_observations": {}}, "either"),
        (0.5, {}, "either"),
        (0.5, {"likelihood_ratio": 2.0}, "threshold"),
        (0.5, {"equivalent_observations": {"events": 1}}, "frequency observations"),
        (0.5, {"likelihood_ratio": 2.0, "threshold": 1.0, "reasoning": " "}, "reasoning"),
    ],
)
def test_malformed_judgements_are_refused(company, confidence, effect, needle):
    s, rid = company.service, company.risks["leak"]
    before = s.get_risk(agent("dee"), rid)
    e = err(judged, s, "dee", rid, "j", effect, confidence=confidence)
    assert e.code == "invalid_input" and needle in e.message
    assert s.get_risk(agent("dee"), rid) == before


def test_a_source_already_counted_cannot_be_judged_again(company):
    s, rid = company.service, company.risks["leak"]
    judged(s, "dee", rid, "j1", SMALL, ref="advisory-7")
    assert err(judged, s, "dee", rid, "j2", SMALL, ref="advisory-7").code == "conflict"
    # Nor can a proposal built on it be accepted after the fact.
    pending = judged(s, "ceo", rid, "j3", LARGE, ref="advisory-8")
    judged(s, "dee", rid, "j4", SMALL, ref="advisory-8")
    assert (
        err(s.decide_proposal, agent("dee"), pending["proposal_id"], "accept", "r", "d").code
        == "conflict"
    )


# --- withdrawing ------------------------------------------------------------


def test_withdrawing_a_judgement_restores_the_estimate_exactly(company):
    s, rid = company.service, company.risks["leak"]
    s.submit_evidence(
        agent("dee"),
        rid,
        "observed",
        "x",
        [{"factor": "frequency", "observations": {"events": 1, "years": 2}}],
        "r",
        "o1",
    )
    before = s.get_risk(agent("dee"), rid)
    out = judged(s, "dee", rid, "j1", SMALL)
    (judgement,) = out["evidence_ids"]
    s.submit_evidence(
        agent("dee"),
        rid,
        "observed",
        "y",
        [{"factor": "magnitude", "observations": {"costs": [90_000]}}],
        "r",
        "o2",
    )
    with_all = s.get_risk(agent("dee"), rid)

    assert (
        err(s.withdraw_evidence, agent("ceo"), rid, judgement, "r", "w0").code
        == "not_permitted_for_tier"
    )
    assert err(s.withdraw_evidence, agent("pat"), rid, judgement, "r", "w1").code == "not_found"
    assert err(s.withdraw_evidence, agent("dee"), rid, "ev_missing", "r", "w2").code == "not_found"
    observed = s.get_estimate_history(agent("dee"), rid, "frequency")["chain"][1]["evidence_id"]
    e = err(s.withdraw_evidence, agent("dee"), rid, observed, "do not like it", "w3")
    assert e.code == "not_permitted_for_tier" and "cannot be declined" in e.message

    s.withdraw_evidence(agent("dee"), rid, judgement, "the report was retracted", "w4")
    now = s.get_risk(agent("dee"), rid)
    assert now["estimate"]["frequency"] == before["estimate"]["frequency"]
    assert now["estimate"]["magnitude"] == with_all["estimate"]["magnitude"]  # later evidence stays
    assert now["evidence_count"] == 2
    assert s.verify()["consistent"]


def test_judged_updates_are_explained_as_new_information(company):
    s, rid = company.service, company.risks["leak"]
    start = company.store.clock().isoformat()
    applied = judged(
        s, "dee", rid, "j1", {"likelihood_ratio": 1.2, "threshold": 1.0}, confidence=0.3
    )
    pending = judged(s, "ceo", rid, "j2", LARGE)
    s.decide_proposal(agent("dee"), pending["proposal_id"], "accept", "ok", "d")
    s.withdraw_evidence(agent("dee"), rid, applied["evidence_ids"][0], "retracted", "w")
    out = s.explain_change(agent("dee"), company.data, start)
    assert [e["what"] for e in out["events"]] == [
        "evidence recorded",
        "evidence accepted by the owner",
        "evidence withdrawn",
    ]
    assert {e["cause"] for e in out["events"]} == {"new_information"}
    moved = int(out["eal"]["after"]) - int(out["eal"]["before"])
    assert int(out["by_cause"]["new_information"]["eal_change"]) == pytest.approx(moved, abs=3)


def test_the_magnitude_ratio_matches_direct_integration():
    b = beliefs()
    m = b.magnitude
    prior = stats.norm(m.mu, math.sqrt(m.tau2))
    c = math.log(500_000)

    def weight(x):
        return (5.0 if x >= c else 1.0) * prior.pdf(x)

    def moment(n):
        lo, hi = m.mu - 12 * math.sqrt(m.tau2), m.mu + 12 * math.sqrt(m.tau2)
        return (
            integrate.quad(lambda x: x**n * weight(x), lo, c)[0]
            + integrate.quad(lambda x: x**n * weight(x), c, hi)[0]
        )

    m1, m2 = moment(1) / moment(0), moment(2) / moment(0)
    after = inference.update_ratio(b, "magnitude", 5.0, 500_000).magnitude
    assert after.mu == pytest.approx(m1, rel=1e-7)
    assert after.tau2 == pytest.approx(m2 - m1**2, rel=1e-5)


def test_the_vulnerability_ratio_matches_direct_integration():
    b = beliefs()
    v = b.vulnerability
    prior = stats.beta(v.a, v.b)

    def weight(x):
        return (5.0 if x >= 0.3 else 1.0) * prior.pdf(x)

    def moment(n):
        return (
            integrate.quad(lambda x: x**n * weight(x), 0, 0.3)[0]
            + integrate.quad(lambda x: x**n * weight(x), 0.3, 1)[0]
        )

    m1, m2 = moment(1) / moment(0), moment(2) / moment(0)
    after = inference.update_ratio(b, "vulnerability", 5.0, 0.3).vulnerability
    assert after.a / (after.a + after.b) == pytest.approx(m1, rel=1e-7)
    total = after.a + after.b
    assert after.a * after.b / (total**2 * (total + 1)) == pytest.approx(m2 - m1**2, rel=1e-5)
