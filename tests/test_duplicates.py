"""Risks that may be one risk counted twice."""

import pytest

from aletheia.model import AletheiaError
from tests.conftest import agent, person

OUTAGE = {
    "description": "The primary cloud region goes down and the service is unavailable.",
}


def twin(company, key="twin", scope=None, owner="pat", **extra):
    spec = {
        "scope_id": scope or company.platform,
        "title": "Cloud region outage",
        "description": "Our main cloud region fails and the service goes down.",
        "origin": "endogenous",
        "arises_from": "a test condition",
        "frequency": {"low": 0.1, "high": 2.0},
        "magnitude": {"low": 20_000, "high": 600_000},
    } | extra
    return company.service.propose_risk(agent(owner), spec, "test", key)


def describe_outage(company):
    s = company.service
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "describe it", "describe", changes=OUTAGE
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:describe")


def test_a_new_risk_like_one_already_held_says_so(company):
    s = company.service
    describe_outage(company)
    out = twin(company)
    (dup,) = out["possible_duplicates"]
    assert dup["risk_id"] == company.risks["outage"] and dup["title"] == "Regional outage"
    assert dup["similarity"] >= 0.45 and "scope" in dup["shares"] and "priced" in dup["shares"]
    assert "counted twice" in out["duplicate_note"]
    # The owner sees the same when deciding.
    (item,) = [
        a
        for a in s.list_my_actions(agent("pat"))["actions"]
        if a.get("proposal_id") == out["proposal_id"]
    ]
    assert item["possible_duplicates"][0]["risk_id"] == company.risks["outage"]
    # Something unlike anything held is not flagged.
    other = twin(company, "flood", title="Office flood", description="Water damages the office.")
    assert "possible_duplicates" not in other
    # A second draft is flagged against the first, still pending.
    again = twin(company, "again")
    pending = [d for d in again["possible_duplicates"] if d.get("pending")]
    assert pending and pending[0]["proposal_id"] == out["proposal_id"]


def test_what_you_cannot_see_is_not_offered(company):
    describe_outage(company)
    # Dee owns Data and cannot see Platform's risks.
    out = twin(company, "dee", scope=company.data, owner="dee")
    assert "possible_duplicates" not in out


def test_alike_risks_already_held_are_shown_until_marked_distinct(company):
    s = company.service
    describe_outage(company)
    prop = twin(company)
    s.decide_proposal(agent("pat"), prop["proposal_id"], "accept", "ok", "ok:twin")
    pair = [company.risks["outage"], prop["proposal_id"]]
    (dup,) = s.get_scope(agent("pat"), company.platform)["possible_duplicates"]
    assert company.risks["outage"] in dup["risk_ids"] and "Regional outage" in dup["titles"]
    # The CEO sees it from above; Dee does not.
    assert s.get_scope(agent("ceo"), company.root)["possible_duplicates"]
    assert s.get_scope(agent("dee"), company.data)["possible_duplicates"] == []
    (action,) = [
        a
        for a in s.list_my_actions(agent("pat"))["actions"]
        if a["type"] == "check_possible_duplicate"
    ]
    assert action["risk_ids"] == dup["risk_ids"]

    for bad, code in (
        ([pair[0]], "invalid_input"),
        ([pair[0], pair[0]], "invalid_input"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.mark_risks_distinct(agent("pat"), bad, "different", "bad")
        assert e.value.code == code
    with pytest.raises(AletheiaError) as e:
        s.mark_risks_distinct(agent("pat"), dup["risk_ids"], "", "no-why")
    assert e.value.code == "invalid_input"
    with pytest.raises(AletheiaError) as e:
        s.mark_risks_distinct(agent("dee"), dup["risk_ids"], "different", "dee")
    assert e.value.code in ("not_found", "not_permitted_for_tier")

    out = s.mark_risks_distinct(
        person("pat"), dup["risk_ids"], "one is the region, one is the provider", "distinct"
    )
    assert out["risk_ids"] == dup["risk_ids"] and out["marked_distinct"] is True
    assert s.get_scope(agent("pat"), company.platform)["possible_duplicates"] == []
    assert not [
        a
        for a in s.list_my_actions(agent("pat"))["actions"]
        if a["type"] == "check_possible_duplicate"
    ]
    # Saying it again changes nothing, and the ledger replays.
    s.mark_risks_distinct(person("pat"), dup["risk_ids"][::-1], "again", "distinct-again")
    assert s.verify()["consistent"]


def test_a_duplicate_is_retired_into_the_risk_that_stays(company):
    s = company.service
    describe_outage(company)
    prop = twin(company)
    done = s.decide_proposal(agent("pat"), prop["proposal_id"], "accept", "ok", "ok:twin")
    copy, kept = done["risk_id"], company.risks["outage"]
    s.submit_evidence(
        agent("pat"),
        copy,
        "observed",
        "One outage last year",
        [{"factor": "frequency", "observations": {"events": 1, "years": 1}}],
        "the record",
        "ev",
        source={"ref": "incident-log"},
    )
    eal = int(s.get_scope(agent("pat"), company.platform)["eal"])

    with pytest.raises(AletheiaError) as e:
        s.propose_risk_change(
            agent("pat"), copy, "x", "bad", changes={"title": "t"}, duplicate_of=kept
        )
    assert e.value.code == "invalid_input"
    with pytest.raises(AletheiaError) as e:
        s.propose_risk_change(agent("pat"), copy, "x", "self", retire=True, duplicate_of=copy)
    assert e.value.code == "invalid_input"

    out = s.propose_risk_change(
        agent("pat"),
        copy,
        "the same outage, counted twice",
        "retire",
        retire=True,
        duplicate_of=kept,
    )
    left = out["stays_with_the_retired_risk"]
    assert [x["untrusted_summary"] for x in left["evidence"]] == ["One outage last year"]
    assert left["controls"] == [] and left["losses"] == []
    assert int(out["effect"]["eal"]["after"]) < eal
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:retire")
    retired = s.get_risk(agent("pat"), copy)
    assert retired["status"] == "retired" and retired["duplicate_of"] == kept
    assert s.get_scope(agent("pat"), company.platform)["possible_duplicates"] == []
    assert s.verify()["consistent"]
