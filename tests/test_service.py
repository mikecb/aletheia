import pytest

from aletheia.model import AletheiaError
from tests.conftest import FREQ, MAG, add_risk, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def money(view, key="eal"):
    return int(view[key])


# --- reading ----------------------------------------------------------------


def test_exposure_rolls_up_the_tree(company):
    s = company.service
    root = s.get_scope(agent("ceo"), company.root)
    kids = {c["name"]: c for c in root["children"]}
    assert set(kids) == {"Platform", "Data"}
    assert money(root) == pytest.approx(money(kids["Platform"]) + money(kids["Data"]), abs=2)
    assert money(root, "tail") <= money(kids["Platform"], "tail") + money(kids["Data"], "tail")
    assert root["budget_state"] == "unbudgeted"
    shares = sum(c["tail_share"] for c in root["top_contributors"])
    assert shares == pytest.approx(1.0, abs=0.01)


def test_an_owner_sees_their_own_scope_by_default(company):
    assert company.service.get_scope(agent("pat"))["scope"]["id"] == company.platform
    who = company.service.whoami(agent("pat"))
    assert who["owns"] == [{"scope_id": company.platform, "name": "Platform"}]
    assert who["company_scope_id"] is None and who["sees_everything"] is False


def test_what_lies_outside_your_authority_does_not_exist(company):
    s = company.service
    assert err(s.get_scope, agent("pat"), company.data).code == "not_found"
    assert err(s.get_scope, agent("pat"), company.root).code == "not_found"
    assert err(s.get_risk, agent("pat"), company.risks["leak"]).code == "not_found"
    assert (
        err(s.get_risk, agent("pat"), "risk_nonexistent").message
        == err(s.get_risk, agent("pat"), company.risks["leak"]).message
    )
    assert err(s.list_risks, agent("stranger"), company.root).code == "not_found"
    assert err(s.get_scope, agent("stranger")).code == "not_found"
    assert (
        err(s.what_if, agent("pat"), company.data, [{"type": "retire_risk", "risk_id": "x"}]).code
        == "not_found"
    )
    assert (
        err(
            s.submit_evidence,
            agent("pat"),
            company.risks["leak"],
            "observed",
            "x",
            [{"factor": "frequency", "observations": {"events": 9, "years": 1}}],
            "r",
            "k",
        ).code
        == "not_found"
    )
    found = s.search_register(agent("pat"), "leak outage")["results"]
    assert [r["title"] for r in found if r["type"] == "risk"] == ["Regional outage"]
    # The risk function and audit see everything; an ancestor's owner sees below.
    assert s.get_scope(agent("rita"), company.data)["scope"]["name"] == "Data"
    assert s.get_risk(agent("ceo"), company.risks["leak"])["title"] == "Data leak"


def test_list_risks_orders_by_contribution_and_pages(company):
    s = company.service
    page = s.list_risks(agent("ceo"), company.root, limit=2)
    assert page["total"] == 3 and len(page["risks"]) == 2 and page["next_cursor"] == "2"
    tails = [int(r["tail_contribution"]) for r in page["risks"]]
    assert tails == sorted(tails, reverse=True)
    rest = s.list_risks(agent("ceo"), company.root, limit=2, cursor="2")
    assert len(rest["risks"]) == 1 and rest["next_cursor"] is None
    exo = s.list_risks(agent("ceo"), company.root, origin="exogenous")["risks"]
    assert [r["title"] for r in exo] == ["Supplier compromise"]
    assert s.list_risks(agent("ceo"), company.root, include_descendants=False)["total"] == 0


# --- proposals --------------------------------------------------------------


def test_a_new_risk_waits_for_the_scope_owner(company):
    s = company.service
    spec = {
        "scope_id": company.platform,
        "title": "Key person leaves",
        "origin": "endogenous",
        "arises_from": "single maintainer",
        "frequency": FREQ,
        "magnitude": MAG,
    }
    before = s.get_scope(agent("pat"))["eal"]
    prop = s.propose_risk(agent("ceo"), spec, "noticed in review", "p1")
    assert prop["outcome"] == "proposed" and prop["awaiting"] == "pat"
    assert s.get_scope(agent("pat"))["eal"] == before
    actions = s.list_my_actions(agent("pat"))["actions"]
    assert [a["proposal_id"] for a in actions] == [prop["proposal_id"]]
    # Only the owner of that scope decides, not even the owner above.
    assert (
        err(s.decide_proposal, agent("ceo"), prop["proposal_id"], "accept", "r", "d0").code
        == "not_permitted_for_tier"
    )
    done = s.decide_proposal(
        agent("pat"),
        prop["proposal_id"],
        "amend",
        "narrower",
        "d1",
        amendments={"frequency": {"low": 0.05, "high": 0.5}},
    )
    assert done["status"] == "accepted" and done["amended"]
    assert int(s.get_scope(agent("pat"))["eal"]) > int(before)
    assert s.list_my_actions(agent("pat"))["actions"] == []
    assert (
        err(s.decide_proposal, agent("pat"), prop["proposal_id"], "reject", "r", "d2").code
        == "conflict"
    )
    hist = s.get_estimate_history(agent("pat"), done["risk_id"], "frequency")
    assert hist["chain"][0]["from_range"]["high"] == 0.5


def test_a_rejected_proposal_changes_nothing(company):
    s = company.service
    spec = {
        "scope_id": company.data,
        "title": "Nope",
        "origin": "endogenous",
        "arises_from": "x",
        "frequency": FREQ,
        "magnitude": MAG,
    }
    before = s.get_scope(agent("dee"))["eal"]
    prop = s.propose_risk(agent("dee"), spec, "r", "p")
    s.decide_proposal(agent("dee"), prop["proposal_id"], "reject", "duplicate", "d")
    assert s.get_scope(agent("dee"))["eal"] == before
    assert s.list_risks(agent("dee"), company.data)["total"] == 1


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"magnitude": None}, "magnitude"),
        ({"harm_class": "integrity"}, "no magnitude"),
        ({"origin": "exogenous", "arises_from": None}, "driver"),
        ({"arises_from": None}, "arises_from"),
        ({"frequency": {"low": 2, "high": 1}}, "low must be less"),
        ({"drivers": [{"driver_id": "drv_none", "frequency_multiplier": 2}]}, "unknown driver"),
        ({"apportionment": {"a": 0.5, "b": 0.4}}, "sum to 1"),
        ({"vulnerability": {"low": 0.1, "high": 1.5}}, "probability"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_malformed_risks_are_refused_with_a_reason(company, change, needle):
    spec = {
        "scope_id": company.platform,
        "title": "t",
        "origin": "endogenous",
        "arises_from": "x",
        "frequency": FREQ,
        "magnitude": MAG,
    } | change
    e = err(company.service.propose_risk, agent("pat"), spec, "r", "k")
    assert e.code == "invalid_input" and needle in e.message


# --- evidence ---------------------------------------------------------------


def evidence(s, who, risk_id, factor, obs, key, **source):
    return s.submit_evidence(
        agent(who),
        risk_id,
        "observed",
        "seen",
        [{"factor": factor, "observations": obs}],
        "bears on it",
        key,
        source or None,
    )


def test_observed_evidence_updates_the_estimate_at_once(company):
    s, rid = company.service, company.risks["outage"]
    out = evidence(s, "pat", rid, "frequency", {"events": 6, "years": 1}, "e1")
    assert out["outcome"] == "applied"
    assert int(out["effect"]["eal"]["after"]) > int(out["effect"]["eal"]["before"])
    assert out["effect"]["eal"]["after"] == s.get_scope(agent("pat"))["eal"]
    quiet = evidence(s, "pat", rid, "frequency", {"events": 0, "years": 4}, "e2")
    assert int(quiet["effect"]["eal"]["after"]) < int(quiet["effect"]["eal"]["before"])
    chain = s.get_estimate_history(agent("pat"), rid, "frequency")["chain"]
    assert [c["step"] for c in chain] == ["prior", "evidence", "evidence"]
    assert chain[1]["summary"]["mean"] > chain[0]["summary"]["mean"] > 0
    assert chain[2]["summary"]["mean"] < chain[1]["summary"]["mean"]


def test_a_source_is_counted_once(company):
    s, rid = company.service, company.risks["outage"]
    evidence(s, "pat", rid, "frequency", {"events": 1, "years": 1}, "e1", ref="INC-1")
    assert (
        err(evidence, s, "pat", rid, "frequency", {"events": 1, "years": 1}, "e2", ref="INC-1").code
        == "conflict"
    )
    assert (
        err(
            evidence,
            s,
            "pat",
            rid,
            "frequency",
            {"events": 1, "years": 1},
            "e3",
            ref="blog-about-INC-1",
            derived_from="INC-1",
        ).code
        == "conflict"
    )
    evidence(s, "pat", rid, "frequency", {"events": 1, "years": 1}, "e4", ref="INC-2")
    assert s.get_risk(agent("pat"), rid)["evidence_count"] == 2


def test_bad_evidence_leaves_the_register_untouched(company):
    s, rid = company.service, company.risks["outage"]
    before = s.get_risk(agent("pat"), rid)
    assert (
        err(evidence, s, "pat", rid, "frequency", {"events": -3, "years": 1}, "e1").code
        == "invalid_input"
    )
    assert (
        err(s.submit_evidence, agent("pat"), rid, "judged", "x", [{}], "r", "e2").code
        == "invalid_input"
    )
    # One bad effect rejects the whole submission.
    assert (
        err(
            s.submit_evidence,
            agent("pat"),
            rid,
            "observed",
            "x",
            [
                {"factor": "frequency", "observations": {"events": 1, "years": 1}},
                {"factor": "magnitude", "observations": {"costs": [0]}},
            ],
            "r",
            "e3",
        ).code
        == "invalid_input"
    )
    assert s.get_risk(agent("pat"), rid) == before


def test_repeating_a_call_with_the_same_key_does_nothing_new(company):
    s, rid = company.service, company.risks["outage"]
    first = evidence(s, "pat", rid, "frequency", {"events": 3, "years": 1}, "same")
    again = evidence(s, "pat", rid, "frequency", {"events": 3, "years": 1}, "same")
    assert again == first
    assert s.get_risk(agent("pat"), rid)["evidence_count"] == 1
    # The key belongs to the caller: someone else's identical key is a new call.
    other = evidence(s, "ceo", rid, "frequency", {"events": 0, "years": 1}, "same")
    assert other["ledger_ref"] != first["ledger_ref"]
    assert err(s.propose_risk, agent("pat"), {}, "r", "").code == "invalid_input"
    assert (
        err(evidence, s, "pat", rid, "frequency", {"events": 1, "years": 1}, None).code
        == "invalid_input"
    )


# --- budgets and human-only actions -----------------------------------------


def set_budgets(company, root_eal=10_000_000, root_tail=40_000_000):
    s = company.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "annual plan",
        "b-root",
        limits={"eal": root_eal, "tail": root_tail},
        allocations={
            company.platform: {"eal": root_eal * 0.5, "tail": root_tail * 0.5},
            company.data: {"eal": root_eal * 0.3, "tail": root_tail * 0.3},
        },
        reserve={"eal": root_eal * 0.2, "tail": root_tail * 0.2},
    )
    return s.commit_draft(person("ceo"), d["draft_id"])


def test_budgets_take_effect_only_when_a_person_commits(company):
    s = company.service
    d = s.draft_budget_allocation(
        agent("ceo"), company.root, "plan", "b1", limits={"eal": 5_000_000, "tail": 20_000_000}
    )
    assert d["status"] == "waiting" and d["approver"] == "ceo"
    assert s.get_scope(agent("ceo"), company.root)["budget"] is None
    assert [a["draft_id"] for a in s.list_my_actions(agent("ceo"))["actions"]] == [d["draft_id"]]
    # An agent cannot commit, whoever it acts for; nor can another person.
    assert err(s.commit_draft, agent("ceo"), d["draft_id"]).code == "not_permitted_for_tier"
    assert err(s.commit_draft, person("pat"), d["draft_id"]).code == "not_found"
    assert s.get_approval(agent("ceo"), d["draft_id"])["status"] == "waiting"
    assert err(s.get_approval, agent("pat"), d["draft_id"]).code == "not_found"
    s.commit_draft(person("ceo"), d["draft_id"])
    view = s.get_scope(agent("ceo"), company.root)
    assert view["budget"]["limits"]["eal"] == "5000000"
    assert view["budget_state"] in ("within", "warning", "breached")
    assert s.get_approval(agent("ceo"), d["draft_id"])["status"] == "committed"
    assert err(s.commit_draft, person("ceo"), d["draft_id"], "decline").code == "conflict"


def test_children_plus_reserve_cannot_exceed_the_parent(company):
    s = company.service
    set_budgets(company)
    e = err(
        s.draft_budget_allocation,
        agent("ceo"),
        company.root,
        "more",
        "b2",
        allocations={company.platform: {"eal": 9_000_000, "tail": 1}},
    )
    assert e.code == "invalid_input" and "exceeds" in e.message and "Acme" in e.message
    # An intangible limit must also be held by the parent before it is handed down.
    e = err(
        s.draft_budget_allocation,
        agent("ceo"),
        company.root,
        "safety",
        "b3",
        allocations={
            company.platform: {"eal": 1, "tail": 1, "intangible": {"life_and_safety": 0.01}}
        },
    )
    assert "intangible:life_and_safety" in e.message
    # A scope's own limits come from above.
    assert (
        err(
            s.draft_budget_allocation,
            agent("pat"),
            company.platform,
            "more",
            "b4",
            limits={"eal": 1, "tail": 1},
        ).code
        == "invalid_input"
    )
    assert (
        err(
            s.draft_budget_allocation,
            agent("pat"),
            company.root,
            "x",
            "b5",
            reserve={"eal": 0, "tail": 0},
        ).code
        == "not_found"
    )
    assert (
        err(
            s.draft_budget_allocation,
            agent("ceo"),
            company.platform,
            "x",
            "b6",
            reserve={"eal": 0, "tail": 0},
        ).code
        == "not_permitted_for_tier"
    )
    # Shrinking the root below what is already allocated is refused too.
    assert (
        err(
            s.draft_budget_allocation,
            agent("ceo"),
            company.root,
            "cut",
            "b7",
            limits={"eal": 1_000_000, "tail": 40_000_000},
        ).code
        == "invalid_input"
    )


def test_a_breach_shows_at_every_level_it_reaches(company):
    s = company.service
    set_budgets(company, root_eal=100_000_000, root_tail=400_000_000)
    assert s.get_scope(agent("ceo"), company.root)["budget_state"] == "within"
    tight = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "tighten",
        "b9",
        allocations={company.platform: {"eal": 1_000, "tail": 2_000, "single_risk_limit": 500}},
    )
    s.commit_draft(person("ceo"), tight["draft_id"])
    view = s.get_scope(agent("pat"))
    assert view["budget_state"] == "breached"
    assert view["limits"]["eal"]["state"] == "breached" and view["limits"]["eal"]["used"] > 1
    assert {r["title"] for r in view["over_single_risk_limit"]} == {
        "Regional outage",
        "Supplier compromise",
    }
    root = s.get_scope(agent("ceo"), company.root)
    assert root["budget_state"] == "within"
    assert {c["name"]: c["budget_state"] for c in root["children"]} == {
        "Platform": "breached",
        "Data": "within",
    }


def test_an_intangible_risk_breaches_a_zero_limit(company):
    s = company.service
    set_budgets(company)
    add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        frequency={"low": 0.001, "high": 0.05},
    )
    view = s.get_scope(agent("pat"))
    limit = view["limits"]["intangible:life_and_safety"]
    assert limit["state"] == "breached" and limit["limit"] == 0.0 and limit["used"] is None
    assert 0 < limit["measure"] < 0.1
    assert view["budget_state"] == "breached"
    assert view["intangible_risks"][0]["title"] == "Unsafe rollout"
    # Money measures are untouched by it, and the parent sees the same probability.
    root = s.get_scope(agent("ceo"), company.root)
    assert root["intangible"] == view["intangible"]
    assert root["limits"]["intangible:life_and_safety"]["state"] == "breached"


def test_a_stale_draft_cannot_be_committed(company):
    s = company.service
    set_budgets(company)  # 10M held: Platform 5M, Data 3M, reserve 2M
    to_data = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "grow data",
        "g1",
        reserve={"eal": 0, "tail": 0},
        allocations={company.data: {"eal": 5_000_000, "tail": 20_000_000}},
    )
    to_platform = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "grow platform",
        "g2",
        reserve={"eal": 0, "tail": 0},
        allocations={company.platform: {"eal": 7_000_000, "tail": 28_000_000}},
    )
    s.commit_draft(person("ceo"), to_data["draft_id"])
    # Each was valid when drafted; together they would hand out 12M of 10M.
    e = err(s.commit_draft, person("ceo"), to_platform["draft_id"])
    assert e.code == "stale_draft" and "12,000,000" in e.message
    assert s.get_approval(agent("ceo"), to_platform["draft_id"])["status"] == "waiting"
    assert s.get_scope(agent("ceo"), company.platform)["budget"]["limits"]["eal"] == "5000000"
    s.commit_draft(person("ceo"), to_platform["draft_id"], "decline")
    assert s.list_my_actions(agent("ceo"))["actions"] == []


def test_scopes_are_added_by_the_owner_above_in_person(company):
    s = company.service
    assert (
        err(
            s.draft_scope_change,
            agent("dee"),
            "add",
            "r",
            "s1",
            parent_id=company.platform,
            name="SRE",
            owner="sam",
        ).code
        == "not_found"
    )
    d = s.draft_scope_change(
        agent("pat"), "add", "new team", "s2", parent_id=company.platform, name="SRE", owner="sam"
    )
    assert err(s.get_scope, agent("sam")).code == "not_found"
    s.commit_draft(person("pat"), d["draft_id"])
    sre = s.get_scope(agent("sam"))
    assert sre["scope"]["name"] == "SRE" and sre["scope"]["parent_id"] == company.platform
    assert (
        err(
            s.draft_scope_change,
            agent("pat"),
            "add",
            "again",
            "s3",
            parent_id=company.platform,
            name="sre",
            owner="x",
        ).code
        == "conflict"
    )
    # An owner is appointed from above, not by themselves.
    assert (
        err(
            s.draft_scope_change,
            agent("sam"),
            "change_owner",
            "r",
            "s4",
            scope_id=sre["scope"]["id"],
            owner="sam2",
        ).code
        == "not_permitted_for_tier"
    )
    d = s.draft_scope_change(
        agent("pat"), "change_owner", "sam moved on", "s5", scope_id=sre["scope"]["id"], owner="sue"
    )
    s.commit_draft(person("pat"), d["draft_id"])
    assert s.get_scope(agent("sue"))["scope"]["owner"] == "sue"
    assert err(s.get_scope, agent("sam")).code == "not_found"


def test_only_people_with_the_right_standing_administer(company):
    s = company.service
    assert s.bootstrap(person("ceo"), "Acme", "ceo")["scope_id"] == company.root  # a repeat
    assert err(s.bootstrap, person("ceo"), "Acme Two", "ceo").code == "conflict"
    assert err(s.bootstrap, person("pat"), "Acme", "pat").code == "conflict"
    assert err(s.bootstrap, agent("x"), "Other", "x").code == "not_permitted_for_tier"
    assert err(s.grant_role, person("pat"), "pat", "audit").code == "not_permitted_for_tier"
    assert err(s.grant_role, agent("ceo"), "pat", "audit").code == "not_permitted_for_tier"
    assert err(s.grant_role, person("ceo"), "pat", "god").code == "invalid_input"
    drv = {"id": "d2", "name": "Flood", "probability": 0.02}
    assert err(s.set_driver, person("ceo"), drv, "r", "k").code == "not_permitted_for_tier"
    assert err(s.set_driver, agent("rita"), drv, "r", "k").code == "not_permitted_for_tier"
    s.set_driver(person("rita"), drv, "new signal", "k")
    names = [d["name"] for d in s.list_drivers(agent("pat"))["drivers"]]
    assert names == ["Flood", "Recession"]
    linked = s.list_drivers(agent("pat"))["drivers"][1]["risks"]
    assert [r["title"] for r in linked] == ["Supplier compromise"]
    assert s.list_drivers(agent("dee"))["drivers"][1]["risks"] == []


def test_a_driver_revision_moves_every_risk_that_depends_on_it(company):
    s = company.service
    before = s.get_risk(agent("pat"), company.risks["supplier"])
    other = s.get_risk(agent("pat"), company.risks["outage"])
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "probability": 0.6},
        "outlook",
        "k2",
    )
    after = s.get_risk(agent("pat"), company.risks["supplier"])
    assert int(after["eal"]) > int(before["eal"])
    assert s.get_risk(agent("pat"), company.risks["outage"]) == other


# --- what-if ----------------------------------------------------------------


def test_what_if_shows_the_effect_and_records_nothing(company):
    s = company.service
    set_budgets(company)
    ledger = len(company.store.entries())
    register = company.store.read()
    out = s.what_if(
        agent("pat"),
        company.platform,
        [
            {"type": "retire_risk", "risk_id": company.risks["supplier"]},
            {
                "type": "add_evidence",
                "risk_id": company.risks["outage"],
                "factor": "frequency",
                "observations": {"events": 0, "years": 5},
            },
        ],
    )
    assert out["hypothetical"] is True and "ledger_ref" not in out
    # pat cannot see the company scope, so only Platform is reported.
    assert [r["name"] for r in out["scopes"]] == ["Platform"]
    row = out["scopes"][0]
    assert int(row["after"]["eal"]) < int(row["before"]["eal"])
    assert int(row["after"]["tail"]) < int(row["before"]["tail"])
    assert {c["title"] for c in out["largest_contribution_changes"]} == {
        "Regional outage",
        "Supplier compromise",
    }
    assert len(company.store.entries()) == ledger
    assert company.store.read() == register
    assert s.get_scope(agent("pat"))["eal"] == row["before"]["eal"]
    # The owner above sees the effect at both levels.
    up = s.what_if(
        agent("ceo"),
        company.platform,
        [{"type": "retire_risk", "risk_id": company.risks["outage"]}],
    )
    assert [r["name"] for r in up["scopes"]] == ["Platform", "Acme"]


def test_a_judgement_can_be_tried_first_and_says_how_far_it_moves_the_risk(company):
    """A ratio does not translate into a move by intuition, so the agent can
    see the move before it submits, and the result says the same."""
    s, rid = company.service, company.risks["outage"]
    p50 = s.get_risk(agent("pat"), rid)["estimate"]["frequency"]["p50"]
    judged = {"factor": "frequency", "likelihood_ratio": 3.0, "threshold": p50}
    ledger = len(company.store.entries())
    tried = s.what_if(
        agent("pat"),
        company.platform,
        [{"type": "add_evidence", "risk_id": rid, "confidence": 0.7} | judged],
    )
    assert len(company.store.entries()) == ledger
    (est,) = tried["estimates"]
    move = est["moves"]["frequency"]
    assert est["risk_id"] == rid and 1.05 < move["mean_times"] < 1.5
    assert move["to"]["p50"] > move["from"]["p50"]

    out = s.submit_evidence(
        agent("pat"),
        rid,
        "judged",
        "an advisory",
        [judged | {"reasoning": "specific to us"}],
        "bears on it",
        "j1",
        {"ref": "https://example.com/a"},
        0.7,
    )
    assert out["estimate_moves"] == est["moves"]
    # It went to the owner; the same source cannot be proposed again meanwhile.
    assert out["outcome"] == "proposed"
    with pytest.raises(AletheiaError) as e:
        s.submit_evidence(
            agent("pat"),
            rid,
            "judged",
            "an advisory",
            [judged | {"likelihood_ratio": 10.0, "reasoning": "on reflection"}],
            "stronger",
            "j2",
            {"ref": "https://example.com/a"},
            0.7,
        )
    assert e.value.code == "conflict" and out["proposal_id"] in e.value.message
    with pytest.raises(AletheiaError) as e:
        s.what_if(
            agent("pat"),
            company.platform,
            [{"type": "add_evidence", "risk_id": rid} | judged],  # no confidence
        )
    assert e.value.code == "invalid_input"
    seen = evidence(s, "pat", rid, "frequency", {"events": 0, "years": 5}, "o1")
    assert seen["estimate_moves"]["frequency"]["mean_times"] < 1


def test_what_if_adding_a_risk_and_moving_budget(company):
    s = company.service
    set_budgets(company)
    out = s.what_if(
        agent("ceo"),
        company.data,
        [
            {
                "type": "add_risk",
                "risk": {
                    "scope_id": company.data,
                    "title": "New regulator fine",
                    "origin": "exogenous",
                    "drivers": [{"driver_id": "drv_recession", "frequency_multiplier": 2}],
                    "frequency": {"low": 0.5, "high": 3},
                    "magnitude": {"low": 100_000, "high": 5_000_000},
                },
            },
            {"type": "move_budget", "from": company.platform, "to": company.data, "eal": 1_000_000},
            {
                "type": "change_estimate",
                "risk_id": company.risks["leak"],
                "magnitude": {"low": 1_000, "high": 2_000},
            },
        ],
    )
    data = out["scopes"][0]
    assert int(data["after"]["eal"]) > int(data["before"]["eal"])
    assert data["after"]["limits"]["eal"]["limit"] == "4000000"
    assert data["before"]["limits"]["eal"]["limit"] == "3000000"
    titles = {c["title"] for c in out["largest_contribution_changes"]}
    assert titles == {"New regulator fine", "Data leak"}
    assert s.list_risks(agent("dee"), company.data)["total"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        [],
        [{"type": "teleport"}],
        [{"type": "retire_risk"}],
        [{"type": "change_estimate", "risk_id": "RISK"}],
        [
            {
                "type": "add_evidence",
                "risk_id": "RISK",
                "factor": "frequency",
                "observations": {"events": -1, "years": 1},
            }
        ],
        [{"type": "move_budget", "from": "PLATFORM", "to": "ROOT", "eal": 1}],
        [{"type": "move_budget", "from": "PLATFORM", "to": "DATA", "eal": 10**12}],
    ],
)
def test_malformed_what_ifs_are_refused(company, changes):
    s = company.service
    set_budgets(company)
    sub = {
        "RISK": company.risks["outage"],
        "PLATFORM": company.platform,
        "DATA": company.data,
        "ROOT": company.root,
    }
    changes = [
        {k: sub.get(v, v) if isinstance(v, str) else v for k, v in c.items()} for c in changes
    ]
    assert err(s.what_if, agent("ceo"), company.platform, changes).code == "invalid_input"


# --- the record -------------------------------------------------------------


def test_the_register_is_a_replay_of_the_ledger(company):
    s = company.service
    set_budgets(company)
    evidence(s, "pat", company.risks["outage"], "magnitude", {"costs": [900_000]}, "e1")
    add_risk(
        s,
        "dee",
        company.data,
        "Licence lapse",
        harm_class="licence_to_operate",
        frequency={"low": 0.001, "high": 0.02},
    )
    check = s.verify()
    assert check["consistent"] and check["entries"] == len(company.store.entries()) > 15
    # Each evidence entry records the posterior; replaying the chain reproduces it.
    from aletheia import inference

    state = company.store.read()
    for entry in company.store.entries():
        if entry.type == "evidence_applied":
            risk = state.risks[entry.payload["risk_id"]]
            assert inference.current_beliefs(risk).model_dump() == entry.payload["posterior"]


def test_as_of_returns_what_was_believed_then(company):
    s, rid = company.service, company.risks["outage"]
    then_view = s.get_scope(agent("pat"))
    then = company.store.clock().isoformat()
    evidence(s, "pat", rid, "frequency", {"events": 9, "years": 1}, "e1")
    now_view = s.get_scope(agent("pat"))
    assert int(now_view["eal"]) > int(then_view["eal"])
    past = s.get_scope(agent("pat"), as_of=then)
    assert past["eal"] == then_view["eal"] and past["tail"] == then_view["tail"]
    assert s.get_risk(agent("pat"), rid, as_of=then)["evidence_count"] == 0
    assert s.list_risks(agent("pat"), company.platform, as_of=then)["total"] == 2
    # Before the company existed there was nothing to see.
    assert (
        err(s.get_scope, agent("pat"), company.platform, "2020-01-01T00:00:00+00:00").code
        == "not_found"
    )
    assert err(s.get_scope, agent("pat"), None, "yesterday").code == "invalid_input"
    assert err(s.get_scope, agent("pat"), None, "2026-12-01T09:00:00").code == "invalid_input"


def test_apportioned_loss_counts_where_it_lands(company):
    s = company.service
    before_data = int(s.get_scope(agent("dee"))["eal"])
    before_root = int(s.get_scope(agent("ceo"), company.root)["eal"])
    rid = add_risk(
        s,
        "pat",
        company.platform,
        "Shared platform failure",
        apportionment={company.platform: 0.25, company.data: 0.75},
        frequency={"low": 1, "high": 3},
    )
    full = int(s.get_risk(agent("pat"), rid)["eal"])
    gained = int(s.get_scope(agent("dee"))["eal"]) - before_data
    assert gained == pytest.approx(0.75 * full, rel=0.01)
    assert int(s.get_scope(agent("ceo"), company.root)["eal"]) - before_root == pytest.approx(
        full, abs=3
    )
    # Data's owner is exposed to it and sees it listed, but it is Platform's to treat.
    listed = s.list_risks(agent("dee"), company.data)["risks"]
    assert "Shared platform failure" in [r["title"] for r in listed]
    assert s.get_risk(agent("pat"), rid)["owner"] == "pat"


# --- what the register does not contain -----------------------------------------


def test_an_allowance_for_what_is_not_modelled_is_added_and_shown_apart(company):
    s = company.service
    root_before = s.get_scope(agent("ceo"), company.root)
    platform_before = s.get_scope(agent("pat"), company.platform)
    assert root_before["unmodelled"]["share"] == 0 and root_before["unmodelled"]["set_on"] is None
    out = s.set_unmodelled(person("rita"), company.root, 0.25, "surprises happen")
    assert int(out["effect"]["eal"]["after"]) == pytest.approx(
        1.25 * int(out["effect"]["eal"]["before"]), rel=0.001
    )
    root = s.get_scope(agent("ceo"), company.root)
    assert int(root["eal"]) == pytest.approx(1.25 * int(root_before["eal"]), rel=0.001)
    assert int(root["tail"]) == pytest.approx(1.25 * int(root_before["tail"]), rel=0.001)
    assert root["unmodelled"]["share"] == 0.25 and root["unmodelled"]["set_on"] == "Acme"
    assert int(root["unmodelled"]["eal"]) == pytest.approx(0.25 * int(root_before["eal"]), rel=0.01)
    # It belongs to no risk: what the risks contribute falls short by the allowance.
    assert sum(r["tail_share"] for r in root["top_contributors"]) == pytest.approx(0.8, abs=0.01)
    # Scopes beneath use it too, unless they are given their own.
    platform = s.get_scope(agent("pat"), company.platform)
    assert int(platform["eal"]) == pytest.approx(1.25 * int(platform_before["eal"]), rel=0.001)
    assert platform["unmodelled"]["set_on"] == "Acme"
    s.set_unmodelled(person("rita"), company.platform, 0.5, "new and poorly understood")
    platform = s.get_scope(agent("pat"), company.platform)
    assert int(platform["eal"]) == pytest.approx(1.5 * int(platform_before["eal"]), rel=0.001)
    # The horizon and the loss curve agree with it.
    assert (
        s.get_horizon(agent("pat"), company.platform)["money"]["expected_loss_in_year"]["1"]
        == platform["eal"]
    )
    assert s.get_loss_distribution(agent("pat"), company.platform)["eal"] == platform["eal"]
    s.set_unmodelled(person("rita"), company.platform, None, "back to the company's")
    assert s.get_scope(agent("pat"), company.platform)["unmodelled"]["set_on"] == "Acme"
    assert s.verify()["consistent"]


def test_an_allowance_counts_against_the_budget_and_intangible_limits(company):
    s = company.service
    eal = int(s.get_scope(agent("pat"), company.platform)["eal"])
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e9, "tail": 1e10},
        allocations={company.platform: {"eal": eal * 1.2, "tail": 1e9}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    assert s.get_scope(agent("pat"), company.platform)["limits"]["eal"]["state"] != "breached"
    s.set_unmodelled(person("rita"), company.root, 0.3, "x")
    assert s.get_scope(agent("pat"), company.platform)["limits"]["eal"]["state"] == "breached"
    add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        frequency={"low": 0.01, "high": 0.05},
    )
    with_allowance = s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"]
    s.set_unmodelled(person("rita"), company.root, None, "x2")
    without = s.get_scope(agent("pat"), company.platform)["intangible"]["life_and_safety"]
    assert with_allowance == pytest.approx(1.3 * without, rel=0.001)


def test_the_record_suggests_an_allowance_and_only_the_risk_function_sets_it(company):
    s = company.service
    for who, code in (
        (person("ceo"), "not_permitted_for_tier"),
        (agent("rita"), "not_permitted_for_tier"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_unmodelled(who, company.root, 0.2, "x")
        assert e.value.code == code
    with pytest.raises(AletheiaError):
        s.set_unmodelled(person("rita"), company.root, -0.1, "x")
    assert (
        s.get_scope(agent("ceo"), company.root)["unmodelled"]["the_record_suggests"]["share"]
        is None
    )

    def loss(key, cost, risk_id=None):
        out = s.report_loss_event(
            agent("pat"),
            kind="loss",
            occurred_on="2026-12-01",
            summary=key,
            rationale="seen",
            idempotency_key=key,
            cost=cost,
            **({"risk_id": risk_id} if risk_id else {"scope_id": company.platform}),
        )
        s.decide_loss(person("pat"), out["event_id"], "confirm")

    loss("a", 300_000, company.risks["outage"])
    loss("b", 100_000, company.risks["outage"])
    loss("c", 100_000)  # nothing in the register described this one
    record = s.get_scope(agent("ceo"), company.root)["unmodelled"]["the_record_suggests"]
    assert record["losses_matching_a_risk"] == 2 and record["losses_matching_none"] == 1
    assert record["share"] == 0.25 and "never happened" in record["caution"]
    # Data has had no losses, so its own record says nothing.
    assert (
        s.get_scope(agent("dee"), company.data)["unmodelled"]["the_record_suggests"]["share"]
        is None
    )


# --- loss to people outside the company -----------------------------------------


def test_loss_to_others_is_shown_beside_the_companys_own_and_never_added(company):
    s = company.service
    before = s.get_scope(agent("dee"), company.data)
    assert before["loss_to_others"] is None
    theirs = add_risk(
        s,
        "dee",
        company.data,
        "Customer records exposed",
        frequency={"low": 0.5, "high": 1.5},
        magnitude={"low": 100_000, "high": 300_000},  # what it costs us
        loss_to_others={"low": 2_000_000, "high": 6_000_000},  # what it costs them
    )
    risk = s.get_risk(agent("dee"), theirs)
    assert risk["loss_to_others"]["per_event"]["low"] == 2_000_000
    assert int(risk["loss_to_others"]["eal"]) > 10 * int(risk["eal"])
    view = s.get_scope(agent("dee"), company.data)
    others = view["loss_to_others"]
    assert int(others["eal"]) == int(risk["loss_to_others"]["eal"])
    assert int(others["tail"]) > int(others["eal"]) and "any limit" in others["note"]
    assert others["by_risk"] == [
        {"risk_id": theirs, "title": "Customer records exposed", "eal": others["eal"]}
    ]
    # The company's own figures hold only the company's own loss.
    assert int(view["eal"]) == pytest.approx(int(before["eal"]) + int(risk["eal"]), rel=0.01)
    # It rolls up the tree, and a scope with none of it shows none.
    root = s.get_scope(agent("ceo"), company.root)
    assert root["loss_to_others"]["eal"] == others["eal"]
    children = {c["name"]: c["loss_to_others"] for c in root["children"]}
    assert children["Platform"] is None and children["Data"]["eal"] == others["eal"]
    # No limit applies to it, however large it is.
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 1e9, "tail": 1e10},
        allocations={company.data: {"eal": int(view["eal"]) * 2, "tail": 1e9}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    assert s.get_scope(agent("dee"), company.data)["budget_state"] == "within"
    assert s.verify()["consistent"]


def test_an_intangible_risk_can_carry_a_loss_to_others(company):
    s = company.service
    add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        frequency={"low": 0.01, "high": 0.05},
        loss_to_others={"low": 50_000_000, "high": 500_000_000},
    )
    view = s.get_scope(agent("pat"), company.platform)
    # Unpriced for the company, and still a cost to someone.
    assert int(view["loss_to_others"]["eal"]) > 1_000_000
    assert view["loss_to_others"]["by_risk"][0]["title"] == "Unsafe rollout"


def test_what_a_loss_cost_others_updates_what_the_risk_would_cost_them(company):
    s = company.service
    theirs = add_risk(
        s,
        "dee",
        company.data,
        "Customer records exposed",
        frequency={"low": 0.5, "high": 1.5},
        magnitude={"low": 100_000, "high": 300_000},
        loss_to_others={"low": 2_000_000, "high": 6_000_000},
    )
    before = s.get_risk(agent("dee"), theirs)
    stated = before["loss_to_others"]
    assert stated["losses_it_rests_on"] == 0
    assert 2_000_000 < int(stated["per_event_now"]["p50"]) < 6_000_000

    def loss(key, to_others, who=None):
        return s.report_loss_event(
            who or person("dee"),
            kind="loss",
            occurred_on="2026-12-01",
            summary="records exposed",
            rationale="seen",
            idempotency_key=key,
            risk_id=theirs,
            cost=200_000,
            cost_to_others=to_others,
        )

    # An agent's report waits for a person, as for any loss.
    pending = loss("a", 40_000_000, who=agent("dee"))
    assert s.get_risk(agent("dee"), theirs)["loss_to_others"] == stated
    (item,) = s.list_my_actions(agent("dee"))["actions"]
    assert item["cost_to_others"] == "40000000"
    s.decide_loss(person("dee"), pending["event_id"], "confirm")
    for n in range(3):
        loss(f"b{n}", 40_000_000)
    after = s.get_risk(agent("dee"), theirs)
    now = after["loss_to_others"]
    # Four losses that each cost others about ten times what was stated.
    assert now["losses_it_rests_on"] == 4 and now["per_event"] == stated["per_event"]
    assert int(now["per_event_now"]["p50"]) > 3 * int(stated["per_event_now"]["p50"])
    scope = s.get_scope(agent("dee"), company.data)
    assert int(scope["loss_to_others"]["eal"]) > 2 * int(stated["eal"])
    # The company's own cost was as expected, so its own size estimate barely moves.
    own_before = before["estimate"]["magnitude"]["mean"]
    assert after["estimate"]["magnitude"]["mean"] == pytest.approx(own_before, rel=0.25)
    assert s.verify()["consistent"]
    for bad in (-1, 0, "lots"):
        with pytest.raises(AletheiaError):
            loss("bad", bad)
    with pytest.raises(AletheiaError):
        s.report_loss_event(
            person("dee"),
            kind="near_miss",
            occurred_on="2026-12-01",
            summary="x",
            rationale="x",
            idempotency_key="nm",
            risk_id=theirs,
            cost_to_others=5,
        )
