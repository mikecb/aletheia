"""Pooling: a new risk's starting frequency is drawn toward what similar risks
in the register have shown (DESIGN 5.2, STACK 6)."""

import pytest

from aletheia import pooling
from aletheia.model import GammaBelief
from tests.conftest import add_risk, agent
from tests.test_service import evidence

CLASS = "Ransomware on a mid-size SaaS company"
LOW = {"low": 0.05, "high": 0.5}  # what an estimator might say, about 0.2 a year


def member(company, n, events, years, scope=None, name=CLASS, **overrides):
    s = company.service
    owner = "pat" if (scope or company.platform) == company.platform else "dee"
    rid = add_risk(
        s,
        owner,
        scope or company.platform,
        f"Member {n}",
        reference_class=name,
        frequency=LOW,
        **overrides,
    )
    evidence(s, owner, rid, "frequency", {"events": events, "years": years}, f"m{n}")
    return rid


def mean(company, rid, who="ceo"):
    return company.service.get_risk(agent(who), rid)["estimate"]["frequency"]["mean"]


def test_the_class_pulls_as_hard_as_its_members_agree():
    alike = pooling.population([(8, 4)] * 20)
    assert alike.shape / alike.rate == pytest.approx(2.0, rel=0.05)
    assert alike.shape > 10  # twenty members who agree are worth a lot
    unalike = pooling.population([(0, 4), (0, 4), (20, 4), (0, 4), (24, 4)])
    assert unalike.shape < 1  # members who disagree are worth little
    few = pooling.population([(8, 4)] * 3)
    assert few.shape < alike.shape


def test_a_new_risk_starts_nearer_what_its_class_has_shown(company):
    for n in range(4):
        member(company, n, events=8, years=4)  # about two a year, each
    s = company.service
    alone = add_risk(s, "pat", company.platform, "No class", frequency=LOW)
    pooled = add_risk(
        s,
        "pat",
        company.platform,
        "Joins the class",
        frequency=LOW,
        reference_class="  ransomware on a MID-SIZE saas company ",  # same class
    )
    assert mean(company, pooled) > mean(company, alone) * 1.5
    view = s.get_risk(agent("pat"), pooled)["pooled_with_class"]["frequency"]
    assert view["members"] == 4 and view["events_seen"] == 32 and view["years_seen"] == 16
    assert view["class_belief"]["events_a_year"] > view["stated_belief"]["events_a_year"]
    assert s.get_risk(agent("pat"), alone)["pooled_with_class"] is None
    (prior, *_) = s.get_estimate_history(agent("pat"), pooled, "frequency")["chain"]
    assert prior["pooled"]["members"] == 4
    assert "pooled" not in s.get_estimate_history(agent("pat"), pooled, "magnitude")["chain"][0]
    assert s.verify()["consistent"]


def test_too_few_members_or_a_different_shape_do_not_pool(company):
    member(company, 1, 8, 4)
    member(company, 2, 8, 4)
    s = company.service
    two = add_risk(s, "pat", company.platform, "Two members", reference_class=CLASS)
    assert s.get_risk(agent("pat"), two)["pooled_with_class"] is None
    # A risk whose frequency counts attempts is not pooled with one that
    # counts losses.
    member(company, 3, 8, 4, vulnerability={"low": 0.1, "high": 0.5})
    three = add_risk(s, "pat", company.platform, "Still two alike", reference_class=CLASS)
    assert s.get_risk(agent("pat"), three)["pooled_with_class"] is None
    # Judgement is not a member's record: only what was observed counts.
    unobserved = add_risk(s, "pat", company.platform, "Never observed", reference_class=CLASS)
    s.submit_evidence(
        agent("pat"),
        unobserved,
        "judged",
        "a feeling",
        [
            {
                "factor": "frequency",
                "equivalent_observations": {"events": 5, "years": 2},
                "reasoning": "a hunch",
            }
        ],
        "judged",
        "j1",
        {"ref": "note"},
        0.5,
    )
    four = add_risk(s, "pat", company.platform, "Still too few", reference_class=CLASS)
    assert s.get_risk(agent("pat"), four)["pooled_with_class"] is None


def test_a_risk_is_never_pooled_with_its_own_record(company):
    ids = [member(company, n, 8, 4) for n in range(3)]
    s = company.service
    challenged = s.challenge_estimate(
        agent("ceo"), ids[0], "too low", "c1", ranges={"frequency": LOW}
    )
    s.decide_proposal(agent("pat"), challenged["proposal_id"], "accept", "ok", "c1a")
    # Two others remain: too few, so its restated frequency stands alone.
    assert s.get_risk(agent("pat"), ids[0])["pooled_with_class"] is None
    member(company, 9, 8, 4)
    again = s.challenge_estimate(agent("ceo"), ids[0], "again", "c2", ranges={"frequency": LOW})
    s.decide_proposal(agent("pat"), again["proposal_id"], "accept", "ok", "c2a")
    view = s.get_risk(agent("pat"), ids[0])["pooled_with_class"]["frequency"]
    assert view["members"] == 3 and view["years_seen"] == 12


def test_a_pooled_prior_is_fixed_when_recorded(company):
    """Replaying an estimate never depends on other risks as they are now."""
    for n in range(3):
        member(company, n, 8, 4)
    s = company.service
    rid = add_risk(s, "pat", company.platform, "Pooled", reference_class=CLASS, frequency=LOW)
    before = s.get_risk(agent("pat"), rid)["estimate"]
    member(company, 7, 0, 40)  # the class's record changes afterwards
    assert s.get_risk(agent("pat"), rid)["estimate"] == before
    assert s.verify()["consistent"]


def test_reference_classes_are_listed_within_your_authority(company):
    for n in range(3):
        member(company, n, 8, 4)
    member(company, 5, 1, 4, scope=company.data, name="Insider misuse")
    s = company.service
    pats = {c["reference_class"]: c for c in s.list_reference_classes(agent("pat"))["classes"]}
    assert set(pats) == {pooling.class_key(CLASS)}
    assert pats[pooling.class_key(CLASS)]["risks_you_can_see"] == 3
    assert pats[pooling.class_key(CLASS)]["pools_now"] == ["frequency"]
    dees = {c["reference_class"]: c for c in s.list_reference_classes(agent("dee"))["classes"]}
    assert set(dees) == {"insider misuse"} and dees["insider misuse"]["pools_now"] == []
    assert len(s.list_reference_classes(agent("ceo"))["classes"]) == 2


def test_stated_and_class_beliefs_add_as_bodies_of_evidence(company):
    for n in range(3):
        member(company, n, 8, 4)
    state = company.store.read()
    spec = next(r.spec for r in state.risks.values() if r.spec.reference_class == CLASS)
    stated = GammaBelief(shape=2.0, rate=10.0)
    combined, record = pooling.pooled_frequency(state, spec, stated)
    cls = GammaBelief(**record["class_prior"])
    assert combined.shape == pytest.approx(stated.shape + cls.shape)
    assert combined.rate == pytest.approx(stated.rate + cls.rate)


def observe(company, rid, factor, obs, key, who="pat"):
    evidence(company.service, who, rid, factor, obs, key)


def test_a_new_risk_starts_nearer_the_losses_its_class_has_seen(company):
    s = company.service
    for n in range(3):
        rid = add_risk(s, "pat", company.platform, f"Costly {n}", reference_class=CLASS)
        observe(company, rid, "magnitude", {"costs": [4e6, 6e6, 5e6]}, f"c{n}")
    alone = add_risk(s, "pat", company.platform, "Alone")
    joined = add_risk(s, "pat", company.platform, "Joined", reference_class=CLASS)

    def typical(rid):
        return s.get_risk(agent("pat"), rid)["estimate"]["magnitude"]["p50"]

    assert typical(joined) > typical(alone) * 3
    view = s.get_risk(agent("pat"), joined)["pooled_with_class"]
    assert set(view) == {"magnitude"}  # nothing observed on their frequency
    assert view["magnitude"]["members"] == 3 and view["magnitude"]["costs_seen"] == 9
    assert int(view["magnitude"]["class_belief"]["typical_loss"]) > 3e6
    (prior, *_) = s.get_estimate_history(agent("pat"), joined, "magnitude")["chain"]
    assert prior["pooled"]["members"] == 3
    assert "pooled" not in s.get_estimate_history(agent("pat"), joined, "frequency")["chain"][0]


def test_a_new_risk_starts_nearer_how_often_its_class_has_been_breached(company):
    s = company.service
    vuln = {"low": 0.01, "high": 0.2}
    for n in range(3):
        rid = add_risk(
            s, "pat", company.platform, f"Phished {n}", reference_class=CLASS, vulnerability=vuln
        )
        observe(company, rid, "vulnerability", {"trials": 20, "losses": 12}, f"v{n}")
    alone = add_risk(s, "pat", company.platform, "Alone", vulnerability=vuln)
    joined = add_risk(
        s, "pat", company.platform, "Joined", reference_class=CLASS, vulnerability=vuln
    )

    def chance(rid):
        return s.get_risk(agent("pat"), rid)["estimate"]["vulnerability"]["mean"]

    assert chance(joined) > chance(alone) * 2
    view = s.get_risk(agent("pat"), joined)["pooled_with_class"]["vulnerability"]
    assert view["attempts_seen"] == 60 and view["losses_seen"] == 36
    classes = {c["reference_class"]: c for c in s.list_reference_classes(agent("pat"))["classes"]}
    assert classes[pooling.class_key(CLASS)]["pools_now"] == ["vulnerability"]


def test_restating_one_factor_keeps_the_others_pooling(company):
    s = company.service
    ids = []
    for n in range(4):
        rid = member(company, n, 8, 4)
        observe(company, rid, "magnitude", {"costs": [4e6, 6e6]}, f"c{n}")
        ids.append(rid)
    view = s.get_risk(agent("pat"), ids[0])["pooled_with_class"]
    assert view is None  # created before the class had members
    out = s.challenge_estimate(
        agent("ceo"), ids[0], "class", "c1", ranges={"magnitude": {"low": 1e5, "high": 1e6}}
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "c1a")
    assert set(s.get_risk(agent("pat"), ids[0])["pooled_with_class"]) == {"magnitude"}
    out = s.challenge_estimate(agent("ceo"), ids[0], "class", "c2", ranges={"frequency": LOW})
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "c2a")
    view = s.get_risk(agent("pat"), ids[0])["pooled_with_class"]
    assert set(view) == {"frequency", "magnitude"} and view["frequency"]["members"] == 3
    assert s.verify()["consistent"]


def test_a_record_of_frequency_alone_is_still_read():
    old = {
        "reference_class": "x",
        "members": 3,
        "events": 1,
        "years": 2,
        "class_prior": {"shape": 1, "rate": 2},
        "stated_prior": {"shape": 1, "rate": 2},
    }
    assert pooling.by_factor(old) == {"frequency": old}
    assert pooling.by_factor(None) == {}
