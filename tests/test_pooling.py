"""Pooling: a new risk's starting frequency is drawn toward what similar risks
in the register have shown (DESIGN 5.2, STACK 6)."""

import pytest

from aletheia import pooling
from aletheia.model import AletheiaError, DriverLink, GammaBelief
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


# --- outside data -----------------------------------------------------------------

INDUSTRY = {"counts": "losses", "events": 300, "firm_years": 1000}  # 0.3 a firm-year


def record(company, factor, data, relevance=1.0, who="rita", key="d1", name=CLASS):
    return company.service.record_class_data(
        agent(who),
        name,
        factor,
        data,
        relevance,
        {"ref": "https://example.org/study", "description": "an industry study"},
        "industry data",
        key,
    )


def test_outside_data_says_where_the_centre_is_not_how_far_firms_differ():
    alone = pooling.population([], (300, 1000, 1.0))
    assert alone.shape / alone.rate == pytest.approx(0.3, rel=0.05)
    # Without members to say how alike firms are, the class is worth little.
    assert alone.shape < 3
    members_agree = pooling.population([(1, 4)] * 10, (300, 1000, 1.0))
    assert members_agree.shape > alone.shape
    # Data less like us moves the centre less firmly.
    pulled = pooling.population([(8, 4)] * 3, (300, 1000, 1.0))
    tempered = pooling.population([(8, 4)] * 3, (300, 1000, 0.01))
    plain = pooling.population([(8, 4)] * 3)
    assert pulled.shape / pulled.rate < tempered.shape / tempered.rate < plain.shape / plain.rate


def test_a_class_with_outside_data_pools_from_its_first_risk(company):
    s = company.service
    out = record(company, "frequency", INDUSTRY, relevance=0.8)
    assert out["outcome"] == "recorded" and out["reads_as"]["events_a_firm_year"] == 0.3
    alone = add_risk(s, "pat", company.platform, "Alone", frequency=LOW)
    first = add_risk(s, "pat", company.platform, "First", reference_class=CLASS, frequency=LOW)
    assert mean(company, first) > mean(company, alone)
    view = s.get_risk(agent("pat"), first)["pooled_with_class"]["frequency"]
    assert view["members"] == 0
    assert view["outside_data"]["relevance"] == 0.8
    assert view["outside_data"]["untrusted_source"]["ref"] == "https://example.org/study"
    assert s.verify()["consistent"]


def test_outside_data_applies_only_to_risks_it_describes(company):
    s = company.service
    record(company, "frequency", INDUSTRY)
    # A frequency of attempts is not a frequency of losses.
    attempts = add_risk(
        s,
        "pat",
        company.platform,
        "Counts attempts",
        reference_class=CLASS,
        vulnerability={"low": 0.1, "high": 0.5},
    )
    assert s.get_risk(agent("pat"), attempts)["pooled_with_class"] is None
    # Nor is a count over all years a rate in the years a driver is present.
    state = company.store.read()
    plain = state.risks[attempts].spec.model_copy(update={"vulnerability": None})
    needs = plain.model_copy(
        update={"drivers": [DriverLink(driver_id="drv_recession", requires=True)]}
    )
    assert pooling.outside(state, plain, "frequency") is not None
    assert pooling.outside(state, needs, "frequency") is None


def test_only_the_risk_function_records_it_and_it_is_checked(company):
    s = company.service
    with pytest.raises(AletheiaError) as e:
        record(company, "frequency", INDUSTRY, who="pat")
    assert e.value.code == "not_permitted_for_tier"
    bad = [
        ("frequency", {"events": 3, "firm_years": 10}, 1.0),  # what it counts
        ("frequency", INDUSTRY, 0),
        ("frequency", INDUSTRY, 1.5),
        ("vulnerability", {"attempts": 10, "losses": 11}, 1.0),
        ("magnitude", {"median": 5e6, "p90": 1e6, "losses": 40}, 1.0),
        ("magnitude", {"median": 1e6, "p90": 5e6, "losses": 1}, 1.0),
        ("likelihood", INDUSTRY, 1.0),
    ]
    for n, (factor, data, relevance) in enumerate(bad):
        with pytest.raises(AletheiaError) as e:
            record(company, factor, data, relevance=relevance, key=f"bad{n}")
        assert e.value.code == "invalid_input", (factor, data, relevance)
    with pytest.raises(AletheiaError) as e:
        record(company, "magnitude", None, key="nothing")
    assert e.value.code == "not_found"
    assert s.verify()["consistent"]


def test_withdrawing_it_changes_new_estimates_only(company):
    s = company.service
    record(company, "frequency", INDUSTRY)
    before = add_risk(s, "pat", company.platform, "Before", reference_class=CLASS, frequency=LOW)
    estimate = s.get_risk(agent("pat"), before)["estimate"]
    out = record(company, "frequency", None, key="d2")
    assert out["outcome"] == "withdrawn"
    after = add_risk(s, "pat", company.platform, "After", reference_class=CLASS, frequency=LOW)
    assert s.get_risk(agent("pat"), after)["pooled_with_class"] is None
    assert s.get_risk(agent("pat"), before)["estimate"] == estimate
    assert s.verify()["consistent"]


def test_outside_data_on_breaches_and_losses(company):
    s = company.service
    vuln = {"low": 0.01, "high": 0.2}
    record(company, "vulnerability", {"attempts": 2000, "losses": 1200}, key="v")
    record(company, "magnitude", {"median": 5e6, "p90": 2e7, "losses": 200}, key="m")
    alone = add_risk(s, "pat", company.platform, "Alone", vulnerability=vuln)
    joined = add_risk(
        s, "pat", company.platform, "Joined", reference_class=CLASS, vulnerability=vuln
    )

    def factor(rid, f, field):
        return s.get_risk(agent("pat"), rid)["estimate"][f][field]

    assert factor(joined, "vulnerability", "mean") > factor(alone, "vulnerability", "mean") * 1.5
    assert factor(joined, "magnitude", "p50") > factor(alone, "magnitude", "p50") * 2
    view = s.get_risk(agent("pat"), joined)["pooled_with_class"]
    assert set(view) == {"vulnerability", "magnitude"}
    assert view["magnitude"]["outside_data"]["median_loss"] == "5000000"
    classes = {c["reference_class"]: c for c in s.list_reference_classes(agent("pat"))["classes"]}
    row = classes[pooling.class_key(CLASS)]
    assert row["pools_now"] == ["vulnerability", "magnitude"]
    assert [d["factor"] for d in row["outside_data"]] == ["magnitude", "vulnerability"]


def test_a_class_with_only_outside_data_is_listed(company):
    record(company, "frequency", INDUSTRY, name="Insider misuse")
    classes = {
        c["reference_class"]: c
        for c in company.service.list_reference_classes(agent("dee"))["classes"]
    }
    row = classes["insider misuse"]
    assert row["risks_you_can_see"] == 0 and row["pools_now"] == ["frequency"]
    assert row["outside_data"][0]["events_a_firm_year"] == 0.3


def test_members_and_outside_data_are_weighed_together(company):
    s = company.service
    for n in range(3):
        member(company, n, events=8, years=4)  # two a year, against the industry's 0.3
    with_members = add_risk(s, "pat", company.platform, "M", reference_class=CLASS, frequency=LOW)
    record(company, "frequency", INDUSTRY)
    with_both = add_risk(s, "pat", company.platform, "B", reference_class=CLASS, frequency=LOW)
    assert mean(company, with_both) < mean(company, with_members)
    view = s.get_risk(agent("pat"), with_both)["pooled_with_class"]["frequency"]
    assert view["members"] == 3 and "outside_data" in view


# --- re-pooling ------------------------------------------------------------------


def test_an_owner_can_have_an_estimate_pooled_again_when_its_class_has_moved(company):
    s = company.service
    member(company, 1, 8, 4)
    member(company, 2, 8, 4)
    rid = add_risk(s, "pat", company.platform, "Early", reference_class=CLASS, frequency=LOW)
    evidence(s, "pat", rid, "frequency", {"events": 1, "years": 1}, "own")
    early = s.get_risk(agent("pat"), rid)
    assert early["pooled_with_class"] is None and early["class_has_moved"] is None
    with pytest.raises(AletheiaError) as e:
        s.propose_repool(agent("pat"), rid, "nothing to do", "r0")
    assert e.value.code == "conflict"

    member(company, 3, 8, 4)  # the class now has enough to pool
    moved = s.get_risk(agent("pat"), rid)["class_has_moved"]
    assert moved == {
        "frequency": {
            "then": {"members": 0, "outside_data": False},
            "now": {"members": 3, "outside_data": False},
        }
    }
    out = s.propose_repool(agent("ceo"), rid, "the class has grown", "r1")
    change = out["would_change"]["frequency"]
    assert change["if_repooled"]["mean"] > change["now"]["mean"]
    (pending,) = [
        a for a in s.list_my_actions(agent("pat"))["actions"] if a.get("kind") == "repool"
    ]
    assert pending["factors"] == ["frequency"] and pending["class_since"] == moved

    estimated_by = company.store.read().risks[rid].estimated_by
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "fair", "r1a")
    after = s.get_risk(agent("pat"), rid)
    assert after["estimate"]["frequency"]["mean"] == pytest.approx(change["if_repooled"]["mean"])
    assert after["pooled_with_class"]["frequency"]["members"] == 3
    assert after["class_has_moved"] is None
    state = company.store.read()
    assert state.risks[rid].estimated_by == estimated_by  # still the estimator's estimate
    assert len(state.risks[rid].evidence) == 1  # its own evidence still counts
    # The stated belief is kept: the class's is added to it, not to the old pooled one.
    record = state.risks[rid].pooled["frequency"]
    assert record["stated_prior"] == early_prior(company, rid)
    assert s.verify()["consistent"]


def early_prior(company, rid):
    """The prior the risk was first given, from the ledger."""
    for entry in company.store.entries():
        p = entry.payload
        if entry.type == "proposal_decided" and p.get("risk_id") == rid and "priors" in p:
            return p["priors"]["frequency"]
    raise AssertionError("no prior")


def test_outside_data_and_a_shrinking_class_both_count_as_moving(company):
    s = company.service
    ids = [member(company, n, 8, 4) for n in range(3)]
    rid = add_risk(s, "pat", company.platform, "Pooled", reference_class=CLASS, frequency=LOW)
    assert s.get_risk(agent("pat"), rid)["class_has_moved"] is None
    record(company, "frequency", INDUSTRY)
    moved = s.get_risk(agent("pat"), rid)["class_has_moved"]["frequency"]
    assert moved["now"] == {"members": 3, "outside_data": True}

    # Accepting uses the class as it is then: withdrawn data is not used.
    out = s.propose_repool(agent("pat"), rid, "industry data", "r1")
    record(company, "frequency", None, key="gone")
    with pytest.raises(AletheiaError) as e:
        s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "r1a")
    assert e.value.code == "conflict"
    s.decide_proposal(agent("pat"), out["proposal_id"], "reject", "nothing to do", "r1r")

    # A member's own record changing moves the class too.
    evidence(s, "pat", ids[0], "frequency", {"events": 0, "years": 10}, "quiet")
    assert s.get_risk(agent("pat"), rid)["class_has_moved"]["frequency"]["now"]["members"] == 3
    with pytest.raises(AletheiaError) as e:
        s.propose_repool(agent("pat"), rid, "x", "r2", factors=["likelihood"])
    assert e.value.code == "invalid_input"
    assert s.verify()["consistent"]


def test_the_update_agent_may_propose_it():
    from aletheia.tools import tools_for_role

    assert "propose_repool" in tools_for_role("update")
    assert "propose_repool" not in tools_for_role("discovery")


# --- matching classes beyond their names ---------------------------------------


def test_similar_classes_rank_by_shared_meaningful_words():
    classes = {
        "ransomware": "ransomware ransomware Ransomware encrypts file servers",
        "supplier failure": "supplier failure A sole supplier goes bankrupt",
        "payment fraud": "payment fraud Invoice fraud through a spoofed supplier email",
    }
    scores = pooling.similar("Ransomware encrypting the file servers", classes)
    assert max(scores, key=scores.get) == "ransomware"
    assert scores["ransomware"] > 0.3 > scores["supplier failure"]
    # Common words and endings do not make things alike.
    assert pooling.words("The suppliers were failing") == ["supplier", "fail"]
    assert pooling.similar("the of and", classes) == {k: 0.0 for k in classes}


def test_classes_like_a_draft_risk_are_listed_and_offered(company):
    s = company.service
    for n in range(3):
        member(company, n, 8, 4)
    member(company, 5, 1, 4, name="Insider misuse")
    out = s.list_reference_classes(agent("pat"), similar_to="Ransomware on our SaaS platform")
    assert out["classes"][0]["reference_class"] == pooling.class_key(CLASS)
    assert out["classes"][0]["similarity"] > 0.3
    assert all(c["reference_class"] != "insider misuse" for c in out["classes"])
    with pytest.raises(AletheiaError) as e:
        s.list_reference_classes(agent("pat"), similar_to="the and")
    assert e.value.code == "invalid_input"

    spec = {
        "scope_id": company.platform,
        "title": "Ransomware on the SaaS platform",
        "origin": "endogenous",
        "arises_from": "unpatched servers",
        "reference_class": "SaaS ransomware",
        "frequency": LOW,
        "magnitude": {"low": 1000, "high": 100000},
    }
    proposed = s.propose_risk(agent("pat"), spec, "new", "p1")
    (hint,) = proposed["similar_classes"]
    assert hint["reference_class"] == pooling.class_key(CLASS)
    assert hint["risks_you_can_see"] == 3 and "note" in proposed
    # A risk naming a class already in use is not told of others.
    joined = s.propose_risk(agent("pat"), spec | {"reference_class": CLASS}, "new", "p2")
    assert "similar_classes" not in joined
    # Nor is anyone told of classes they cannot see.
    dees = s.propose_risk(
        agent("dee"), spec | {"scope_id": company.data, "reference_class": "x"}, "new", "p3"
    )
    assert "similar_classes" not in dees


def test_merged_classes_pool_together(company):
    s = company.service
    member(company, 1, 8, 4)
    member(company, 2, 8, 4, name="Ransomware")
    member(company, 3, 8, 4, name="ransomware attacks")
    rid = add_risk(s, "pat", company.platform, "Early", reference_class=CLASS, frequency=LOW)
    assert s.get_risk(agent("pat"), rid)["pooled_with_class"] is None
    with pytest.raises(AletheiaError) as e:
        s.merge_reference_classes(agent("pat"), CLASS, ["Ransomware"], "same", "m0")
    assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError) as e:
        s.merge_reference_classes(agent("rita"), CLASS, ["Never named"], "same", "m0")
    assert e.value.code == "not_found"
    with pytest.raises(AletheiaError) as e:
        s.merge_reference_classes(agent("rita"), CLASS, [CLASS.upper()], "same", "m0")
    assert e.value.code == "invalid_input"

    out = s.merge_reference_classes(
        agent("rita"), CLASS, ["Ransomware", "ransomware attacks"], "one population", "m1"
    )
    assert out["merged"] == ["ransomware", "ransomware attacks"]
    # The early risk's class has grown to three members besides itself.
    assert out["risks_in_class"] == 4
    assert s.get_risk(agent("pat"), rid)["class_has_moved"]["frequency"]["now"]["members"] == 3
    listed = {c["reference_class"]: c for c in s.list_reference_classes(agent("pat"))["classes"]}
    assert set(listed) == {pooling.class_key(CLASS)}
    assert listed[pooling.class_key(CLASS)]["also_named"] == ["ransomware", "ransomware attacks"]
    assert listed[pooling.class_key(CLASS)]["risks_you_can_see"] == 4

    # A new risk naming a merged class joins the class it was merged into.
    later = add_risk(s, "pat", company.platform, "Later", reference_class="RANSOMWARE")
    view = s.get_risk(agent("pat"), later)["pooled_with_class"]["frequency"]
    assert view["members"] == 3  # the three with records of their own
    # Merging a class into one already merged leads straight to the live class.
    member(company, 4, 8, 4, name="Crypto-locking")
    s.merge_reference_classes(agent("rita"), "ransomware", ["Crypto-locking"], "same", "m2")
    assert company.store.read().class_aliases["crypto-locking"] == pooling.class_key(CLASS)
    assert s.verify()["consistent"]


def test_outside_data_moves_with_a_merged_class(company):
    s = company.service
    member(company, 1, 8, 4)
    record(company, "frequency", INDUSTRY, name="Ransomware")
    s.merge_reference_classes(agent("rita"), CLASS, ["Ransomware"], "same", "m1")
    state = company.store.read()
    (rec,) = state.class_data.values()
    assert rec["reference_class"] == pooling.class_key(CLASS)
    assert pooling.data_key(pooling.class_key(CLASS), "frequency") in state.class_data
    # Recording for a merged name records for the class it leads to.
    out = record(
        company,
        "magnitude",
        {"median": 50000, "p90": 400000, "losses": 40},
        key="d2",
        name="ransomware",
    )
    assert out["reference_class"] == pooling.class_key(CLASS)

    # Two bodies of outside data for one factor cannot be merged into one.
    member(company, 2, 8, 4, name="Crypto-locking")
    record(company, "frequency", INDUSTRY, name="Crypto-locking", key="d3")
    with pytest.raises(AletheiaError) as e:
        s.merge_reference_classes(agent("rita"), CLASS, ["Crypto-locking"], "same", "m2")
    assert e.value.code == "conflict"
    assert s.verify()["consistent"]
