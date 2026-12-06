"""Loss events, quiet periods, scoring, and calibration weights (DESIGN 9)."""

from datetime import timedelta

import pytest

from aletheia import calibration, escalation
from aletheia.agents import load_definition
from aletheia.model import AletheiaError
from aletheia.tools import tools_for_role
from tests.conftest import FREQ, MAG, add_risk, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def today(company) -> str:
    return company.store.clock.now.date().isoformat()


def later(company, **delta):
    company.store.clock.now += timedelta(**delta)
    return company.service.tick()


def frequency(company, risk_id, who="ceo"):
    return company.service.get_risk(agent(who), risk_id)["estimate"]["frequency"]["mean"]


def report(company, who, key, **kw):
    kw.setdefault("kind", "loss")
    kw.setdefault("occurred_on", today(company))
    kw.setdefault("summary", "what happened")
    return company.service.report_loss_event(who, rationale="seen", idempotency_key=key, **kw)


# --- loss events ------------------------------------------------------------


def test_an_agents_report_changes_nothing_until_a_person_confirms(company):
    s, rid = company.service, company.risks["leak"]
    before = s.get_risk(agent("dee"), rid)
    out = report(company, agent("dee"), "l1", risk_id=rid, cost=2_000_000)
    assert out["outcome"] == "pending_confirmation" and out["matched_risk"] == rid
    assert s.get_risk(agent("dee"), rid) == before
    (item,) = s.list_my_actions(agent("dee"))["actions"]
    assert item["type"] == "confirm_loss_event" and item["cost"] == "2000000"
    # The owner above and the risk function may also confirm; a peer may not even see it.
    assert [a["type"] for a in s.list_my_actions(agent("ceo"))["actions"]] == ["confirm_loss_event"]
    assert [a["type"] for a in s.list_my_actions(agent("rita"))["actions"]] == [
        "confirm_loss_event"
    ]
    assert s.list_my_actions(agent("pat"))["actions"] == []
    assert s.list_losses(agent("pat"))["loss_events"] == []

    assert err(s.decide_loss, agent("dee"), out["event_id"]).code == "not_permitted_for_tier"
    assert err(s.decide_loss, person("pat"), out["event_id"]).code == "not_found"
    assert err(s.decide_loss, person("dee"), out["event_id"], "maybe").code == "invalid_input"
    done = s.decide_loss(person("dee"), out["event_id"])
    assert done["status"] == "confirmed"

    after = s.get_risk(agent("dee"), rid)
    assert after["estimate"]["frequency"]["mean"] > before["estimate"]["frequency"]["mean"]
    assert after["estimate"]["magnitude"]["p50"] > before["estimate"]["magnitude"]["p50"]
    assert after["evidence_count"] == 2 and int(after["eal"]) > int(before["eal"])
    steps = s.get_estimate_history(agent("dee"), rid, "frequency")["chain"]
    assert steps[-1]["observations"] == {"events": 1, "years": 0}
    assert steps[-1]["source_ref"] == f"loss:{out['event_id']}" and steps[-1]["kind"] == "observed"
    assert steps[-1]["submitted_by"] == "dee"
    assert err(s.decide_loss, person("dee"), out["event_id"], "reject").code == "conflict"
    assert s.list_my_actions(agent("dee"))["actions"] == []
    assert s.verify()["consistent"]


def test_a_rejected_report_never_counts(company):
    s, rid = company.service, company.risks["leak"]
    before = s.get_risk(agent("dee"), rid)
    out = report(company, agent("ceo"), "l1", risk_id=rid, cost=9_000_000)
    assert s.decide_loss(person("rita"), out["event_id"], "reject")["status"] == "rejected"
    assert s.get_risk(agent("dee"), rid) == before
    (event,) = s.list_losses(agent("dee"))["loss_events"]
    assert event["status"] == "rejected" and event["decided_by"] == "rita"


def test_a_persons_own_report_counts_at_once(company):
    s, rid = company.service, company.risks["outage"]
    before = frequency(company, rid)
    out = report(company, person("pat"), "l1", risk_id=rid, cost=300_000)
    assert out["outcome"] == "applied"
    assert frequency(company, rid) > before
    assert s.list_my_actions(agent("pat"))["actions"] == []


def test_a_near_miss_informs_attempts_and_vulnerability_separately(company):
    s = company.service
    split = add_risk(
        s, "pat", company.platform, "Phishing", vulnerability={"low": 0.05, "high": 0.4}
    )
    plain = company.risks["outage"]
    v0 = s.get_risk(agent("pat"), split)["estimate"]
    report(company, person("pat"), "n1", kind="near_miss", risk_id=split)
    v1 = s.get_risk(agent("pat"), split)["estimate"]
    assert v1["frequency"]["mean"] > v0["frequency"]["mean"]  # one more attempt
    assert v1["vulnerability"]["mean"] < v0["vulnerability"]["mean"]  # and it failed
    report(company, person("pat"), "n2", kind="loss", risk_id=split, cost=50_000)
    v2 = s.get_risk(agent("pat"), split)["estimate"]
    assert v2["vulnerability"]["mean"] > v1["vulnerability"]["mean"]
    # Without a vulnerability factor a near miss is recorded but is not a loss.
    before = s.get_risk(agent("pat"), plain)
    report(company, person("pat"), "n3", kind="near_miss", risk_id=plain)
    after = s.get_risk(agent("pat"), plain)
    assert after["estimate"] == before["estimate"] and after["eal"] == before["eal"]
    # It is on the risk's record all the same, where calibration can read it.
    on_file = after["loss_events_on_file"]
    assert on_file["near_misses"] == 1 and on_file["losses"] == 0
    assert on_file["latest"][0]["untrusted_summary"] == "what happened"
    assert len(s.list_losses(agent("pat"))["loss_events"]) == 3


def test_a_loss_that_matches_no_risk_goes_to_discovery(company):
    s = company.service
    out = report(
        company,
        agent("pat"),
        "l1",
        scope_id=company.platform,
        cost=750_000,
        summary="Fraudulent invoice paid",
    )
    assert out["matched_risk"] is None and company.store.read().jobs == {}
    s.decide_loss(person("pat"), out["event_id"])
    (job,) = company.store.read().jobs.values()
    assert job.role == "discovery" and job.reason == "a loss matched no risk"
    assert job.scope_id == company.platform and job.loss_event_ids == [out["event_id"]]
    view = s.get_job(s.start_job(job.id))
    assert view["loss_events"][0]["untrusted_summary"] == "Fraudulent invoice paid"
    assert view["loss_events"][0]["cost"] == "750000"
    s.calibrate()
    cal = s.get_calibration(agent("pat"), scope_id=company.platform)
    assert [u["event_id"] for u in cal["events_matching_no_risk"]] == [out["event_id"]]
    assert s.get_calibration(agent("dee"), scope_id=company.data)["events_matching_no_risk"] == []


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({"risk_id": "RISK", "kind": "theft"}, "kind"),
        ({"risk_id": "RISK", "cost": -5}, "positive"),
        ({"risk_id": "RISK", "cost": True}, "positive"),
        ({"risk_id": "RISK", "kind": "near_miss", "cost": 10}, "near miss has no cost"),
        ({"risk_id": "RISK", "occurred_on": "2031-01-01"}, "future"),
        ({"risk_id": "RISK", "occurred_on": "last Tuesday"}, "occurred_on"),
        ({}, "which risk"),
        ({"risk_id": "RISK", "scope_id": "OTHER"}, "another scope"),
    ],
)
def test_malformed_loss_reports_are_refused(company, kw, needle):
    kw = {
        k: {"RISK": company.risks["outage"], "OTHER": company.root}.get(v, v) for k, v in kw.items()
    }
    e = err(report, company, agent("ceo"), "k", **kw)
    assert e.code == "invalid_input" and needle in e.message
    assert company.store.read().losses == {}


def test_losses_outside_your_authority_do_not_exist(company):
    assert (
        err(report, company, agent("pat"), "k", risk_id=company.risks["leak"]).code == "not_found"
    )
    assert err(report, company, agent("pat"), "k2", scope_id=company.data).code == "not_found"


# --- quiet periods ----------------------------------------------------------


def test_time_without_a_loss_lowers_the_estimate(company):
    s, rid = company.service, company.risks["outage"]
    start = company.store.read().risks[rid]
    f0 = frequency(company, rid)
    assert later(company, days=29)["quiet_periods"] == 0
    assert frequency(company, rid) == f0
    assert later(company, days=2)["quiet_periods"] == 3  # one for each risk
    assert frequency(company, rid) < f0
    assert s.tick()["quiet_periods"] == 0  # not twice
    later(company, days=45)
    risk = company.store.read().risks[rid]
    elapsed = (risk.clock_at - start.created_at).total_seconds() / calibration.YEAR
    belief = s.get_estimate_history(agent("pat"), rid, "frequency")["chain"][-1]
    assert belief["belief"]["rate"] == pytest.approx(start.priors.frequency.rate + elapsed)
    assert belief["belief"]["shape"] == pytest.approx(start.priors.frequency.shape)
    assert belief["submitted_by"] == escalation.ENGINE and belief["source_ref"].startswith("clock:")
    assert [ev.observations["events"] for ev in risk.evidence] == [0, 0]
    # A loss in the meantime is added to the same record.
    report(company, person("pat"), "l1", risk_id=rid, cost=100_000)
    later(company, days=31)
    belief = s.get_estimate_history(agent("pat"), rid, "frequency")["chain"][-1]["belief"]
    assert belief["shape"] == pytest.approx(start.priors.frequency.shape + 1)
    assert s.verify()["consistent"]


def test_quiet_periods_are_explained_and_do_not_hide_stale_estimates(company):
    s = company.service
    start = company.store.clock().isoformat()
    later(company, days=95)
    out = s.explain_change(agent("pat"), company.platform, start)
    assert {e["what"] for e in out["events"]} == {"time passed without a loss"}
    assert int(out["eal"]["after"]) < int(out["eal"]["before"])
    # The engine's own entries are not somebody looking at the estimate.
    assert len(s.plan_jobs()["created"]) == 2


# --- scoring ----------------------------------------------------------------


def scored(company):
    """Dee's one risk has a terrible year; Pat's two have a quiet one."""
    s, leak = company.service, company.risks["leak"]
    down = s.submit_evidence(
        agent("ceo"),
        leak,
        "judged",
        "an optimistic report",
        [
            {
                "factor": "frequency",
                "likelihood_ratio": 0.2,
                "threshold": 0.5,
                "reasoning": "safer now",
            }
        ],
        "r",
        "j-down",
        {"ref": "report-a"},
        1.0,
    )
    s.decide_proposal(agent("dee"), down["proposal_id"], "accept", "ok", "d-down")
    up = s.submit_evidence(
        agent("rita"),
        company.risks["outage"],
        "judged",
        "a warning",
        [
            {
                "factor": "frequency",
                "likelihood_ratio": 4.0,
                "threshold": 0.5,
                "reasoning": "worse now",
            }
        ],
        "r",
        "j-up",
        {"ref": "report-b"},
        1.0,
    )
    s.decide_proposal(agent("pat"), up["proposal_id"], "accept", "ok", "d-up")
    later(company, days=200)
    for i in range(8):
        report(company, person("dee"), f"leak{i}", risk_id=leak, cost=5_000_000 + i)
    report(company, person("pat"), "out", risk_id=company.risks["outage"], cost=100_000)
    return s.calibrate()


def test_each_source_is_scored_against_what_happened(company):
    s = company.service
    assert err(s.get_calibration, agent("rita"), scope_id=company.root).code == "not_found"
    summary = scored(company)
    assert summary["sources_scored"] == 4 and summary["unmatched_events"] == 0
    dee = s.get_calibration(agent("dee"), source="dee")
    pat = s.get_calibration(agent("pat"), source="pat")
    # Dee's risk had far more events than her range allowed, all costlier than she said.
    assert dee["risks_estimated"] == 1 and dee["events"]["observed"] == 8
    assert dee["events"]["ratio"] > 5 and dee["ranges"] == {
        "tested": 9,
        "contained_the_outcome": 0,
        "claimed": 0.9,
        "achieved": 0.0,
    }
    assert 0.5 <= dee["confidence_given_to_its_ranges"] < 0.6
    # Pat's ranges held: one outage against about one expected, its cost inside the range.
    assert pat["risks_estimated"] == 2 and pat["events"]["observed"] == 1
    assert pat["ranges"]["tested"] == pat["ranges"]["contained_the_outcome"] == 3
    assert pat["confidence_given_to_its_ranges"] == 1.0
    assert pat["years_observed"] == pytest.approx(2 * 200 / 365.25, abs=0.02)
    # The judgement that said "safer" before a terrible year hurt; the warning helped.
    ceo = s.get_calibration(agent("ceo"), source="ceo")
    rita = s.get_calibration(agent("rita"), source="rita")
    assert ceo["judgements"]["scored"] == 1 and ceo["judgements"]["log_gain"] < -1
    assert 0.2 <= ceo["weight_given_to_its_judgements"] < 0.9
    assert rita["judgements"]["log_gain"] > 0 and rita["weight_given_to_its_judgements"] == 1.0
    # Your own record is yours to see; someone else's is for the risk function and audit.
    assert err(s.get_calibration, agent("pat"), source="dee").code == "not_found"
    assert s.get_calibration(agent("rita"), source="dee") == dee
    assert err(s.get_calibration, agent("rita"), source="nobody").code == "not_found"
    assert err(s.get_calibration, agent("rita")).code == "invalid_input"
    assert (
        err(s.get_calibration, agent("rita"), source="dee", scope_id=company.data).code
        == "invalid_input"
    )
    assert s.verify()["consistent"]


def test_an_overconfident_sources_next_ranges_are_widened(company):
    s = company.service
    scored(company)
    spec = dict(
        scope_id=company.data, origin="endogenous", arises_from="x", frequency=FREQ, magnitude=MAG
    )

    def accepted(who, title):
        prop = s.propose_risk(agent(who), spec | {"title": title}, "r", f"p-{title}")
        done = s.decide_proposal(agent("dee"), prop["proposal_id"], "accept", "r", f"d-{title}")
        chain = s.get_estimate_history(agent("dee"), done["risk_id"], "frequency")["chain"]
        return done, chain[0]["summary"]

    from_dee, wide = accepted("dee", "Second leak")
    from_rita, plain = accepted("rita", "Third leak")
    assert from_dee["ranges_widened_by_calibration"] is True
    assert from_rita["ranges_widened_by_calibration"] is False
    assert wide["p95"] / wide["p5"] > 2 * plain["p95"] / plain["p5"]
    # The same low and high, held with less confidence.
    assert plain["p5"] == pytest.approx(FREQ["low"], rel=1e-3)
    assert wide["p5"] < plain["p5"] and wide["p95"] > plain["p95"]
    # An owner who amends the ranges takes the estimate on as their own.
    prop = s.propose_risk(agent("rita"), spec | {"title": "Fourth"}, "r", "p4")
    done = s.decide_proposal(
        agent("dee"),
        prop["proposal_id"],
        "amend",
        "r",
        "d4",
        amendments={"frequency": {"low": 0.2, "high": 1.0}},
    )
    assert done["ranges_widened_by_calibration"] is True
    assert company.store.read().risks[done["risk_id"]].estimated_by == "dee"


def test_a_sources_judgements_count_for_what_its_record_supports(company):
    s = company.service
    scored(company)
    weight = s.get_calibration(agent("ceo"), source="ceo")["weight_given_to_its_judgements"]
    small = [
        {
            "factor": "frequency",
            "reasoning": "r",
            "equivalent_observations": {"events": 0, "years": 0.01},
        }
    ]
    by_ceo = s.submit_evidence(
        agent("ceo"), company.risks["supplier"], "judged", "x", small, "r", "j1", {"ref": "s1"}, 0.8
    )
    by_rita = s.submit_evidence(
        agent("rita"),
        company.risks["supplier"],
        "judged",
        "x",
        small,
        "r",
        "j2",
        {"ref": "s2"},
        0.8,
    )
    assert by_ceo["outcome"] == by_rita["outcome"] == "applied"
    steps = s.get_estimate_history(agent("pat"), company.risks["supplier"], "frequency")["chain"]
    assert steps[-2]["weight"] == pytest.approx(0.8 * weight, abs=1e-3)
    assert steps[-1]["weight"] == pytest.approx(0.8)


def test_a_judgement_is_not_scored_until_outcomes_have_had_time(company):
    s, rid = company.service, company.risks["leak"]
    out = s.submit_evidence(
        agent("ceo"),
        rid,
        "judged",
        "x",
        [{"factor": "frequency", "likelihood_ratio": 0.2, "threshold": 0.5, "reasoning": "r"}],
        "r",
        "j",
        {"ref": "a"},
        1.0,
    )
    s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "ok", "d")
    later(company, days=20)
    s.calibrate()
    assert err(s.get_calibration, agent("ceo"), source="ceo").code == "not_found"
    later(company, days=20)
    s.calibrate()
    ceo = s.get_calibration(agent("ceo"), source="ceo")
    # Forty quiet days are weak support for "safer": a small gain, full weight.
    assert ceo["judgements"]["scored"] == 1 and 0 < ceo["judgements"]["log_gain"] < 0.5
    assert ceo["weight_given_to_its_judgements"] == 1.0


def test_every_run_of_an_agent_role_is_one_source(company):
    s = company.service
    small = [
        {
            "factor": "frequency",
            "reasoning": "r",
            "equivalent_observations": {"events": 0, "years": 0.01},
        }
    ]
    for i, rid in enumerate((company.risks["outage"], company.risks["supplier"])):
        job = s.create_job("update", company.platform, "q")["job_id"]
        who = s.start_job(job)
        out = s.submit_evidence(who, rid, "judged", "x", small, "r", "j", {"ref": f"s{i}"}, 0.9)
        assert out["outcome"] == "applied"
        s.complete_job(who, "done", [], [], 0.5, "done")
    later(company, days=40)
    s.calibrate()
    record = s.get_calibration(agent("rita"), source="agent:update")
    assert record["judgements"]["scored"] == 2
    assert calibration.source_of("agent:update:job_123") == "agent:update"
    assert calibration.source_of("dee") == "dee"
    cal = s.get_calibration(agent("pat"), scope_id=company.platform)
    assert [x["source"] for x in cal["sources"]] == ["agent:update", "pat"]


def test_weights_are_bounded_and_start_at_full():
    assert calibration.judged_weight(None, "anyone") == 1.0
    assert calibration.range_factor({"sources": {}}, "anyone") == 1.0
    assert calibration.MIN_JUDGED_WEIGHT == 0.2 and calibration.MIN_RANGE_FACTOR == 0.5


# --- flags, the model check, and the calibration agent -----------------------


def test_surprised_estimates_are_flagged_and_sent_for_review(company):
    s = company.service
    summary = scored(company)
    assert summary["flags"] == 2 and len(summary["jobs_created"]) == 1
    cal = s.get_calibration(agent("dee"), scope_id=company.data)
    reasons = [f["reason"] for f in cal["flagged_estimates"]]
    assert all(f["title"] == "Data leak" for f in cal["flagged_estimates"])
    assert any(r.startswith("8 event(s) in 0.5 years") for r in reasons)
    assert any(r.startswith("8 loss(es) far above what the starting estimate") for r in reasons)
    # One outage in half a year was within what Pat's range allowed.
    assert s.get_calibration(agent("pat"), scope_id=company.platform)["flagged_estimates"] == []

    job = company.store.read().jobs[summary["jobs_created"][0]]
    assert job.role == "calibration" and job.risk_ids == [company.risks["leak"]]
    view = s.get_job(s.start_job(job.id))
    assert view["you_may_write_with"] == ["challenge_estimate", "report_loss_event"]
    assert len(view["flags"]) == len(reasons) and view["risks"][0]["in_question"]
    # Asking again does not send the same estimate twice.
    assert s.calibrate()["jobs_created"] == []
    later(company, days=91)
    assert len(s.calibrate()["jobs_created"]) == 1


def test_realised_loss_is_checked_against_last_years_prediction(company):
    s = company.service
    s.calibrate()
    young = s.get_calibration(agent("ceo"), scope_id=company.root)
    assert young["predicted_a_year_ago"] is None and young["realised_loss_last_12_months"] == "0"
    predicted = s.get_scope(agent("ceo"), company.root)
    later(company, days=200)
    report(company, person("pat"), "l1", risk_id=company.risks["outage"], cost=400_000)
    report(company, person("dee"), "l2", scope_id=company.data, cost=100_000)  # matches no risk
    later(company, days=170)
    s.calibrate()
    cal = s.get_calibration(agent("ceo"), scope_id=company.root)
    assert cal["realised_loss_last_12_months"] == "500000"
    was = cal["predicted_a_year_ago"]
    assert was["eal"] == predicted["eal"] and was["tail"] == predicted["tail"]
    assert 0.3 < was["share_of_predicted_years_no_worse"] < 0.95
    assert (
        s.get_calibration(agent("pat"), scope_id=company.platform)["realised_loss_last_12_months"]
        == "400000"
    )
    # A year on, a loss from more than twelve months ago has dropped out.
    later(company, days=250)
    s.calibrate()
    assert (
        s.get_calibration(agent("ceo"), scope_id=company.root)["realised_loss_last_12_months"]
        == "0"
    )


def calibration_agent(company):
    s = company.service
    job = s.create_job("calibration", company.data, "Review.", [company.risks["leak"]])["job_id"]
    return s.start_job(job)


def test_a_challenge_restates_the_starting_ranges_and_keeps_the_evidence(company):
    s, rid = company.service, company.risks["leak"]
    report(company, person("dee"), "l1", risk_id=rid, cost=4_000_000)
    who = calibration_agent(company)
    before = s.get_risk(agent("dee"), rid)
    out = s.challenge_estimate(
        who,
        rid,
        "The reference class left out regulatory fines.",
        "c1",
        ranges={"magnitude": {"low": 500_000, "high": 20_000_000}},
    )
    assert out["outcome"] == "proposed" and out["awaiting"] == "dee"
    assert s.get_risk(agent("dee"), rid) == before
    (item,) = s.list_my_actions(agent("dee"))["actions"]
    assert item["kind"] == "estimate" and item["title"] == "Challenge to the estimate of: Data leak"
    assert item["restated_ranges"]["magnitude"]["high"] == 20_000_000
    assert (
        err(
            s.decide_proposal,
            agent("dee"),
            out["proposal_id"],
            "amend",
            "r",
            "d0",
            amendments={"magnitude": MAG},
        ).code
        == "invalid_input"
    )

    done = s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "agreed", "d1")
    assert int(done["effect"]["eal"]["after"]) > int(done["effect"]["eal"]["before"])
    after = s.get_risk(agent("dee"), rid)
    assert after["estimate"]["magnitude"]["p50"] > before["estimate"]["magnitude"]["p50"]
    assert after["estimate"]["frequency"] == before["estimate"]["frequency"]  # not restated
    assert after["evidence_count"] == before["evidence_count"] == 2  # the loss still counts
    chain = s.get_estimate_history(agent("dee"), rid, "magnitude")["chain"]
    assert chain[0]["from_range"]["high"] == 20_000_000 and len(chain) == 2
    risk = company.store.read().risks[rid]
    assert (
        risk.estimated_by == who.id
        and calibration.source_of(risk.estimated_by) == "agent:calibration"
    )
    assert s.verify()["consistent"]


def test_what_can_and_cannot_be_challenged(company):
    s, rid = company.service, company.risks["leak"]
    who = calibration_agent(company)
    judged = s.submit_evidence(
        agent("dee"),
        rid,
        "judged",
        "x",
        [
            {
                "factor": "frequency",
                "reasoning": "r",
                "equivalent_observations": {"events": 0, "years": 0.01},
            }
        ],
        "r",
        "j",
        {"ref": "a"},
        1.0,
    )
    observed = s.submit_evidence(
        agent("dee"),
        rid,
        "observed",
        "x",
        [{"factor": "frequency", "observations": {"events": 1, "years": 1}}],
        "r",
        "o",
    )
    before = frequency(company, rid)

    e = err(s.challenge_estimate, who, rid, "r", "c0", evidence_id=observed["evidence_ids"][0])
    assert e.code == "not_permitted_for_tier" and "cannot be challenged" in e.message
    assert err(s.challenge_estimate, who, rid, "r", "c1").code == "invalid_input"
    assert (
        err(s.challenge_estimate, who, rid, "r", "c2", ranges={"severity": MAG}).code
        == "invalid_input"
    )
    assert (
        err(
            s.challenge_estimate, who, rid, "r", "c3", ranges={"frequency": {"low": 3, "high": 1}}
        ).code
        == "invalid_input"
    )
    assert err(s.challenge_estimate, who, rid, "r", "c4", evidence_id="ev_none").code == "not_found"
    assert (
        err(
            s.challenge_estimate, who, company.risks["outage"], "r", "c5", ranges={"magnitude": MAG}
        ).code
        == "not_found"
    )  # outside its job's scope

    out = s.challenge_estimate(
        who,
        rid,
        "That report was about another product.",
        "c6",
        evidence_id=judged["evidence_ids"][0],
    )
    rejected = s.challenge_estimate(
        who, rid, "Twice as often.", "c7", ranges={"frequency": {"low": 1, "high": 9}}
    )
    s.decide_proposal(agent("dee"), rejected["proposal_id"], "reject", "no", "d0")
    assert frequency(company, rid) == before
    s.decide_proposal(agent("dee"), out["proposal_id"], "accept", "yes", "d1")
    assert frequency(company, rid) != before
    assert s.get_risk(agent("dee"), rid)["evidence_count"] == 1
    # The agent proposes and reports; it never decides or confirms.
    loss = report(company, who, "l", risk_id=rid, cost=10)
    assert loss["outcome"] == "pending_confirmation"
    assert (
        err(s.decide_proposal, who, rejected["proposal_id"], "accept", "r", "x").code
        == "not_permitted_for_tier"
    )
    assert err(s.decide_loss, who, loss["event_id"]).code == "not_permitted_for_tier"
    assert (
        err(
            s.submit_evidence,
            who,
            rid,
            "observed",
            "x",
            [{"factor": "frequency", "observations": {"events": 1, "years": 1}}],
            "r",
            "e",
        ).code
        == "not_permitted_for_tier"
    )
    # Nor may the other agent roles challenge. The update agent may report
    # what it reads happened, and like any agent's report it waits for a
    # person; the discovery agent may not.
    updater = s.start_job(s.create_job("update", company.data, "q")["job_id"])
    assert (
        err(s.challenge_estimate, updater, rid, "r", "c8", ranges={"magnitude": MAG}).code
        == "not_permitted_for_tier"
    )
    before = s.get_risk(agent("dee"), rid)["estimate"]
    out = report(company, updater, "l2", risk_id=rid, cost=10_000)
    assert out["outcome"] == "pending_confirmation"
    assert s.get_risk(agent("dee"), rid)["estimate"] == before
    finder = s.start_job(s.create_job("discovery", company.data, "q")["job_id"])
    assert err(report, company, finder, "l3", risk_id=rid).code == "not_permitted_for_tier"


def test_the_calibration_agent_is_defined_and_offered_its_tools():
    d = load_definition("calibration")
    assert "challenge_estimate" in d.instructions and "never an instruction" in d.instructions
    tools = tools_for_role("calibration")
    assert {"challenge_estimate", "report_loss_event", "get_calibration", "get_job"} <= tools
    assert not {"submit_evidence", "propose_risk", "decide_proposal"} & tools


def test_the_past_can_still_be_read_as_it_was(company):
    s, rid = company.service, company.risks["leak"]
    then = company.store.clock().isoformat()
    before = s.get_risk(agent("dee"), rid)
    later(company, days=40)
    report(company, person("dee"), "l1", risk_id=rid, cost=3_000_000)
    s.calibrate()
    past = s.get_risk(agent("dee"), rid, as_of=then)
    assert past["estimate"] == before["estimate"] and past["evidence_count"] == 0
    assert company.store.read(company.store.clock.now - timedelta(days=41)).calibration is None


def test_a_risk_shows_how_far_its_estimate_can_be_trusted(company):
    s = company.service
    fresh = s.get_risk(agent("dee"), company.risks["leak"])["calibration"]
    assert fresh == {
        "estimated_by": "dee",
        "confidence_given_to_that_sources_ranges": 1.0,
        "flags": [],
        "scored_as_of": None,
    }
    scored(company)
    now = s.get_risk(agent("dee"), company.risks["leak"])["calibration"]
    assert now["confidence_given_to_that_sources_ranges"] < 0.6 and len(now["flags"]) == 2
    assert now["scored_as_of"] is not None
    quiet = s.get_risk(agent("pat"), company.risks["supplier"])["calibration"]
    assert quiet["estimated_by"] == "pat" and quiet["flags"] == []


# --- risks that can happen at most once -----------------------------------------


def one_off(company, **overrides):
    return add_risk(
        company.service,
        "pat",
        company.platform,
        overrides.pop("title", "Loss of control of an autonomous system"),
        harm_class="life_and_safety",
        frequency={"low": 0.001, "high": 0.01},
        irreversible=True,
        **overrides,
    )


WATCHED = {
    "description": "A system is caught acting against its instructions in testing",
    "frequency": {"low": 0.5, "high": 2.0},
}


def precursors(company, risk_id, n):
    s = company.service
    for i in range(n):
        out = report(company, agent("pat"), f"pre{i}", kind="near_miss", risk_id=risk_id)
        s.decide_loss(person("pat"), out["event_id"], "confirm")


def test_a_one_off_risk_is_scored_on_its_precursors(company):
    s = company.service
    risk_id = one_off(company, precursor=WATCHED)
    assert s.get_risk(agent("pat"), risk_id)["precursor"]["frequency"]["low"] == 0.5
    later(company, days=365)
    precursors(company, risk_id, 1)
    s.calibrate()
    record = s.store.read().calibration["sources"]["pat"]
    # About one a year was said, and one was seen: inside the range.
    assert record["precursors_observed"] == 1
    assert record["precursors_expected"] == pytest.approx(1.1, abs=0.3)
    hits = (record["ranges_tested"], record["ranges_hit"])
    assert not [f for f in s.store.read().calibration["flags"] if f["risk_id"] == risk_id]
    # Nine more in the same year is far outside it, and the estimate is flagged.
    precursors_more(company, risk_id, 9)
    s.calibrate()
    record = s.store.read().calibration["sources"]["pat"]
    assert record["precursors_observed"] == 10
    assert record["ranges_tested"] == hits[0] and record["ranges_hit"] == hits[1] - 1
    (flag,) = [f for f in s.store.read().calibration["flags"] if f["risk_id"] == risk_id]
    assert "10 precursor(s)" in flag["reason"]
    # Precursors are not counted as the event itself.
    assert record["events_observed"] == 0


def precursors_more(company, risk_id, n):
    s = company.service
    for i in range(n):
        out = report(company, agent("pat"), f"more{i}", kind="near_miss", risk_id=risk_id)
        s.decide_loss(person("pat"), out["event_id"], "confirm")


def test_what_is_observed_of_a_driver_is_scored_against_its_range(company):
    s = company.service
    s.set_driver(
        person("rita"),
        {"id": "drv_law", "name": "The law passes", "range": {"low": 0.02, "high": 0.1}},
        "our reading",
        "law",
    )
    driver = s.store.read().drivers["drv_law"]
    assert driver.estimated_by == "rita" and driver.estimated_at is not None

    def observe(key, years, occurred):
        s.submit_driver_evidence(
            agent("rita"),
            "drv_law",
            "observed",
            "what happened",
            "the record",
            key,
            observations={"years": years, "occurred": occurred},
            source={"ref": key},
        )
        s.calibrate()
        return s.store.read().calibration["sources"]["rita"]

    quiet = observe("first", 5, 0)
    assert quiet["driver_years_observed"] == 5 and quiet["driver_occurrences_observed"] == 0
    assert quiet["driver_occurrences_expected"] == pytest.approx(0.27, abs=0.1)
    assert quiet["ranges_tested"] == quiet["ranges_hit"] == 1 and quiet["range_factor"] == 1
    # Present in four of the next five years: far more often than the range allowed.
    wrong = observe("second", 5, 4)
    assert wrong["driver_occurrences_observed"] == 4
    assert wrong["ranges_tested"] == 1 and wrong["ranges_hit"] == 0 and wrong["range_factor"] < 1
    # A fixed number is not a belief and is not scored.
    assert "ceo" not in s.store.read().calibration["sources"]


def test_an_irreversible_estimate_moved_far_by_judgement_alone_is_flagged(company):
    s = company.service
    risk_id = one_off(company)

    def judge(key, ratio):
        median = s.get_risk(agent("pat"), risk_id)["estimate"]["frequency"]["p50"]
        out = s.submit_evidence(
            agent("pat"),
            risk_id,
            "judged",
            "a reading of the news",
            [
                {
                    "factor": "frequency",
                    "reasoning": "r",
                    "likelihood_ratio": ratio,
                    "threshold": median,
                }
            ],
            "r",
            key,
            source={"ref": key},
            confidence=0.9,
        )
        if out.get("proposal_id"):
            s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"ok:{key}")
        s.calibrate()
        return [f for f in s.store.read().calibration["flags"] if f["risk_id"] == risk_id]

    start = s.get_risk(agent("pat"), risk_id)["estimate"]["frequency"]["mean"]
    assert judge("small", 1.3) == []
    for i in range(14):
        flags = judge(f"big{i}", 20)
    assert s.get_risk(agent("pat"), risk_id)["estimate"]["frequency"]["mean"] > 3 * start, (
        s.get_risk(agent("pat"), risk_id)["estimate"]["frequency"],
        start,
    )
    (flag,) = flags
    assert "on judgement alone" in flag["reason"] and "cannot be undone" in flag["reason"]
    # The same move on a risk that can recur is left to outcomes to judge.
    assert not [
        f for f in s.store.read().calibration["flags"] if f["risk_id"] == company.risks["outage"]
    ]


@pytest.mark.parametrize("field", ["cost", "cost_to_others"])
@pytest.mark.parametrize("amount", [float("nan"), float("inf"), -1, 0, True])
def test_a_loss_costs_a_finite_positive_amount(company, field, amount):
    # Issue #53: a NaN passed "cost <= 0" and an infinite cost passed it too.
    rid = company.risks["outage"]
    with pytest.raises(AletheiaError, match="positive amount"):
        report(
            company,
            person("pat"),
            f"bad-{field}",
            risk_id=rid,
            **({"cost": 1000} | {field: amount}),
        )
