"""Re-organising scopes: budget follows the risks (DESIGN 6.4)."""

from datetime import timedelta

import pytest

from aletheia import exposure as exp
from aletheia.model import AletheiaError
from tests.conftest import add_risk, add_scope, agent, person

M = 1_000_000


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


@pytest.fixture
def org(company):
    """Acme (100M) -> Platform (50M, 20M in reserve) -> SRE (10M); Data (30M, 10M in reserve)."""
    s = company.service
    company.sre = add_scope(s, "pat", company.platform, "SRE", "sam")
    company.risks["pager"] = add_risk(s, "sam", company.sre, "Pager fatigue")
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b1",
        limits={"eal": 100 * M, "tail": 400 * M},
        allocations={
            company.platform: {"eal": 50 * M, "tail": 200 * M},
            company.data: {"eal": 30 * M, "tail": 120 * M},
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    for owner, scope, alloc, reserve, key in (
        (
            "pat",
            company.platform,
            {company.sre: {"eal": 10 * M, "tail": 40 * M}},
            {"eal": 20 * M, "tail": 80 * M},
            "b2",
        ),
        ("dee", company.data, None, {"eal": 10 * M, "tail": 40 * M}, "b3"),
    ):
        d = s.draft_budget_allocation(
            agent(owner), scope, "plan", key, allocations=alloc, reserve=reserve
        )
        s.commit_draft(person(owner), d["draft_id"])
    return company


def limits(org, scope_id, who="ceo"):
    b = org.service.get_scope(agent(who), scope_id)["budget"]
    return int(b["limits"]["eal"]), int(b["reserve"]["eal"])


def measure(org, scope_id, who="ceo"):
    return int(org.service.get_scope(agent(who), scope_id)["eal"])


def change(org, who, action, key, **kw):
    s = org.service
    draft = s.draft_scope_change(agent(who), action, "re-org", key, **kw)
    return draft, s.commit_draft(person(who), draft["draft_id"])


def allocations_hold(org):
    state = org.store.read()
    return exp.check_allocations(state, set(state.budgets)) == []


# --- moving a scope ---------------------------------------------------------


def test_a_moved_scope_takes_its_budget_and_its_exposure_with_it(org):
    s = org.service
    before = {k: measure(org, getattr(org, k)) for k in ("root", "platform", "data", "sre")}
    # Only the owner of the scope above both places may do it.
    assert (
        err(
            s.draft_scope_change,
            agent("pat"),
            "move",
            "r",
            "m0",
            scope_id=org.sre,
            parent_id=org.data,
        ).code
        == "not_found"
    )  # pat cannot see Data
    draft = s.draft_scope_change(
        agent("ceo"), "move", "SRE now serves data", "m1", scope_id=org.sre, parent_id=org.data
    )
    assert draft["approver"] == "ceo" and draft["status"] == "waiting"
    shown = {b["scope_id"]: b["limits"]["eal"] for b in draft["budgets_after"]}
    assert shown == {org.platform: str(40 * M), org.data: str(40 * M)}
    assert limits(org, org.platform)[0] == 50 * M  # nothing yet
    assert err(s.commit_draft, agent("ceo"), draft["draft_id"]).code == "not_permitted_for_tier"
    s.commit_draft(person("ceo"), draft["draft_id"])

    assert limits(org, org.platform) == (40 * M, 20 * M)
    assert limits(org, org.data) == (40 * M, 10 * M)
    assert limits(org, org.sre)[0] == 10 * M and limits(org, org.root)[0] == 100 * M
    assert allocations_hold(org)
    assert measure(org, org.sre) == before["sre"] and measure(org, org.root) == before["root"]
    assert measure(org, org.platform) == pytest.approx(before["platform"] - before["sre"], abs=2)
    assert measure(org, org.data) == pytest.approx(before["data"] + before["sre"], abs=2)
    # Sam still owns it and its risk; its new parent's owner can now see it.
    assert s.get_scope(agent("sam"))["scope"]["parent_id"] == org.data
    assert s.get_risk(agent("dee"), org.risks["pager"])["owner"] == "sam"
    assert err(s.get_scope, agent("pat"), org.sre).code == "not_found"
    assert s.verify()["consistent"]


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({"scope_id": "ROOT", "parent_id": "DATA"}, "stays where it is"),
        ({"scope_id": "PLATFORM", "parent_id": "SRE"}, "beneath itself"),
        ({"scope_id": "SRE", "parent_id": "PLATFORM"}, "already under"),
    ],
)
def test_moves_that_make_no_sense_are_refused(org, kw, needle):
    sub = {"ROOT": org.root, "DATA": org.data, "PLATFORM": org.platform, "SRE": org.sre}
    kw = {k: sub[v] for k, v in kw.items()}
    # Whoever owns the scope above both places is the one to ask.
    who = "pat" if kw["scope_id"] == org.sre else "ceo"
    e = err(org.service.draft_scope_change, agent(who), "move", "r", "m", **kw)
    assert e.code == "invalid_input" and needle in e.message


def test_a_move_needs_a_free_name_and_a_budget_to_join(org):
    s = org.service
    add_scope(s, "dee", org.data, "SRE", "sue")
    assert (
        err(
            s.draft_scope_change,
            agent("ceo"),
            "move",
            "r",
            "m1",
            scope_id=org.sre,
            parent_id=org.data,
        ).code
        == "conflict"
    )
    bare = add_scope(s, "ceo", org.root, "Labs", "lee")
    e = err(s.draft_scope_change, agent("ceo"), "move", "r", "m2", scope_id=org.sre, parent_id=bare)
    assert "has no budget" in e.message
    assert (
        err(s.draft_scope_change, agent("ceo"), "teleport", "r", "m3", scope_id=org.sre).code
        == "invalid_input"
    )


# --- moving a risk ----------------------------------------------------------


def test_a_risk_moved_down_takes_budget_from_its_owners_reserve(org):
    s, rid = org.service, org.risks["outage"]
    before_platform, before_sre = measure(org, org.platform), measure(org, org.sre)
    history = s.get_estimate_history(agent("pat"), rid, "frequency")
    # Platform's owner is above both, so it is theirs to decide.
    draft, _ = change(org, "pat", "move_risk", "r1", risk_id=rid, target_id=org.sre)
    assert draft["risks_moving"] == [{"risk_id": rid, "to": org.sre}]
    platform, sre = limits(org, org.platform), limits(org, org.sre)
    moved = sre[0] - 10 * M
    assert 0 < moved <= 20 * M
    assert platform == (
        50 * M,
        20 * M - moved,
    )  # what Platform holds is unchanged; its reserve is not
    assert sre == (10 * M + moved, moved)
    assert allocations_hold(org)
    assert measure(org, org.platform) == before_platform  # still inside Platform
    assert measure(org, org.sre) > before_sre
    risk = s.get_risk(agent("sam"), rid)
    assert risk["scope_id"] == org.sre and risk["owner"] == "sam"
    assert (
        s.get_estimate_history(agent("sam"), rid, "frequency") == history
    )  # its history is its own
    assert s.verify()["consistent"]


def test_a_risk_moved_across_takes_budget_through_every_scope_between(org):
    s, rid = org.service, org.risks["pager"]
    share = measure(org, org.sre)
    assert (
        err(
            s.draft_scope_change,
            agent("pat"),
            "move_risk",
            "r",
            "r0",
            risk_id=rid,
            target_id=org.data,
        ).code
        == "not_found"
    )
    change(org, "ceo", "move_risk", "r1", risk_id=rid, target_id=org.data)
    # SRE held nothing in reserve for its own risks, so no budget follows.
    assert limits(org, org.sre) == (10 * M, 0) and limits(org, org.data) == (30 * M, 10 * M)
    assert measure(org, org.sre) == 0 and share > 0
    # Give Data's risk to Platform: Data had a reserve, so budget goes with it.
    leak = org.risks["leak"]
    change(org, "ceo", "move_risk", "r2", risk_id=leak, target_id=org.platform)
    data, platform = limits(org, org.data), limits(org, org.platform)
    moved = 30 * M - data[0]
    assert 0 < moved <= 10 * M and data == (30 * M - moved, 10 * M - moved)
    assert platform == (50 * M + moved, 20 * M + moved)
    assert limits(org, org.root)[0] == 100 * M and allocations_hold(org)
    again = err(
        s.draft_scope_change,
        agent("pat"),
        "move_risk",
        "r",
        "r3",
        risk_id=leak,
        target_id=org.platform,
    )
    assert again.code == "invalid_input" and "already belongs" in again.message


def test_an_intangible_risk_takes_its_share_of_the_intangible_limit(org):
    s = org.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        org.root,
        "safety",
        "i1",
        limits={"eal": 100 * M, "tail": 400 * M, "intangible": {"life_and_safety": 0.05}},
        allocations={
            org.platform: {"eal": 50 * M, "tail": 200 * M, "intangible": {"life_and_safety": 0.04}}
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    d = s.draft_budget_allocation(
        agent("pat"),
        org.platform,
        "safety",
        "i2",
        reserve={"eal": 20 * M, "tail": 80 * M, "intangible": {"life_and_safety": 0.03}},
    )
    s.commit_draft(person("pat"), d["draft_id"])
    rid = add_risk(
        s,
        "pat",
        org.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        frequency={"low": 0.001, "high": 0.02},
    )
    change(org, "pat", "move_risk", "r1", risk_id=rid, target_id=org.sre)
    state = org.store.read()
    assert state.budgets[org.sre].limits.intangible == {"life_and_safety": 0.03}
    assert state.budgets[org.platform].reserve.intangible == {}
    assert state.budgets[org.platform].limits.intangible == {"life_and_safety": 0.04}
    assert allocations_hold(org)


# --- merging ----------------------------------------------------------------


def test_a_merged_scope_hands_over_its_risks_children_budget_and_records(org):
    s = org.service
    then = org.store.clock().isoformat()
    s.report_loss_event(
        person("dee"),
        "loss",
        org.store.clock.now.date().isoformat(),
        "Fraudulent invoice",
        "seen",
        "l",
        scope_id=org.data,
        cost=50_000,
    )
    archive = add_scope(s, "dee", org.data, "Archive", "ann")
    before = {k: measure(org, getattr(org, k)) for k in ("root", "platform", "data")}
    draft, done = change(org, "ceo", "merge", "g1", scope_id=org.data, target_id=org.platform)
    assert draft["would_remove"] == [org.data]

    assert err(s.get_scope, agent("ceo"), org.data).code == "not_found"
    assert err(s.get_scope, agent("dee")).code == "not_found"  # she owns nothing now
    assert limits(org, org.platform) == (80 * M, 30 * M) and limits(org, org.root)[0] == 100 * M
    assert allocations_hold(org)
    assert measure(org, org.platform) == pytest.approx(before["platform"] + before["data"], abs=2)
    assert measure(org, org.root) == before["root"]
    assert s.get_risk(agent("pat"), org.risks["leak"])["owner"] == "pat"
    assert s.get_scope(agent("ann"))["scope"]["parent_id"] == org.platform and archive
    # Its records now sit with Platform.
    (loss,) = s.list_losses(agent("pat"))["loss_events"]
    assert loss["scope_id"] == org.platform
    assert {j.scope_id for j in org.store.read().jobs.values()} == {org.platform}
    # The past is still readable as it was.
    assert s.get_scope(agent("ceo"), org.data, as_of=then)["scope"]["name"] == "Data"
    assert s.verify()["consistent"]
    why = s.explain_change(agent("pat"), org.platform, then)
    assert "scopes re-organised" in [e["what"] for e in why["events"]]


def test_open_breaches_pass_to_the_new_owner_to_confirm(org):
    s = org.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        org.root,
        "tighten",
        "t",
        allocations={org.data: {"eal": 10 * M + 1, "tail": 40 * M}},
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    # Make Data's risk far worse than its budget.
    s.submit_evidence(
        agent("dee"),
        org.risks["leak"],
        "observed",
        "bad year",
        [
            {"factor": "frequency", "observations": {"events": 60, "years": 1}},
            {"factor": "magnitude", "observations": {"costs": [9 * M] * 40}},
        ],
        "r",
        "e",
    )
    org.store.clock.now += timedelta(days=3, minutes=1)
    s.tick()
    mine = {b["limit"]: b["breach_id"] for b in s.list_breaches(agent("dee"))["breaches"]}
    assert "eal" in mine
    s.respond_to_breach(
        agent("dee"),
        mine["eal"],
        "treat",
        "plan",
        "p",
        plan={"actions": ["Encrypt"], "complete_by": "2027-06-01"},
    )
    assert s.get_breach(agent("dee"), mine["eal"])["status"] == "remediating"

    change(org, "ceo", "merge", "g1", scope_id=org.data, target_id=org.platform)
    b = s.get_breach(agent("pat"), mine["eal"])
    assert b["scope_id"] == org.platform and b["holder"] == "pat" and b["status"] == "open"
    assert b["deadline"] is not None and b["history"][-1]["event"] == "transferred"
    assert b["response"]["actions"] == ["Encrypt"]  # what was promised is still on the record
    assert ("respond_to_breach", "eal") in [
        (a["type"], a.get("limit")) for a in s.list_my_actions(agent("pat"))["actions"]
    ]


def test_a_new_owner_inherits_the_breach_and_must_confirm(org):
    s = org.service
    d = s.draft_budget_allocation(
        agent("pat"),
        org.platform,
        "tighten",
        "t",
        allocations={org.sre: {"eal": 1, "tail": 40 * M}},
    )
    s.commit_draft(person("pat"), d["draft_id"])
    org.store.clock.now += timedelta(days=3, minutes=1)
    s.tick()
    (b,) = s.list_breaches(agent("sam"))["breaches"]
    s.respond_to_breach(
        agent("sam"),
        b["breach_id"],
        "avoid",
        "stop",
        "p",
        plan={"actions": ["Stop on-call"], "complete_by": "2027-06-01"},
    )
    change(org, "pat", "change_owner", "o", scope_id=org.sre, owner="sue")
    got = s.get_breach(agent("sue"), b["breach_id"])
    assert got["holder"] == "sue" and got["status"] == "open" and got["owner"] == "sue"
    assert got["history"][-1] | {"at": 0, "by": 0} == {
        "at": 0,
        "by": 0,
        "event": "owner_changed",
        "to": "sue",
        "must": "confirm the response",
    }
    assert err(s.get_breach, agent("sam"), b["breach_id"]).code == "not_found"


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({"scope_id": "ROOT", "target_id": "DATA"}, "stays where it is"),
        ({"scope_id": "PLATFORM", "target_id": "SRE"}, "into itself or a scope beneath"),
        ({"scope_id": "DATA", "target_id": "DATA"}, "into itself"),
    ],
)
def test_merges_that_make_no_sense_are_refused(org, kw, needle):
    sub = {"ROOT": org.root, "DATA": org.data, "PLATFORM": org.platform, "SRE": org.sre}
    kw = {k: sub[v] for k, v in kw.items()}
    e = err(org.service.draft_scope_change, agent("ceo"), "merge", "r", "g", **kw)
    assert e.code == "invalid_input" and needle in e.message


def test_a_child_can_be_merged_up_into_its_parent(org):
    s = org.service
    before = measure(org, org.platform)
    change(org, "pat", "merge", "g1", scope_id=org.sre, target_id=org.platform)
    # Platform already held SRE's 10M; it now holds it directly.
    assert limits(org, org.platform) == (50 * M, 20 * M) and allocations_hold(org)
    assert measure(org, org.platform) == before
    assert s.get_risk(agent("pat"), org.risks["pager"])["owner"] == "pat"
    assert err(s.get_scope, agent("sam")).code == "not_found"
    assert s.verify()["consistent"]


def test_a_re_org_drafted_then_overtaken_cannot_be_committed(org):
    s = org.service
    draft = s.draft_scope_change(
        agent("ceo"), "move", "r", "m1", scope_id=org.sre, parent_id=org.data
    )
    change(org, "pat", "merge", "g1", scope_id=org.sre, target_id=org.platform)
    assert err(s.commit_draft, person("ceo"), draft["draft_id"]).code == "stale_draft"


# --- the ten-year limit on what cannot be undone ---------------------------------


def ten_year(org, scope_id, who="ceo"):
    held = org.service.get_scope(agent(who), scope_id)["budget"]["limits"]["irreversible"]
    return held.get("licence_to_operate")


@pytest.fixture
def final(org):
    """Platform and Data each hold a ten-year limit; Platform owns two
    irreversible risks of about the same size, SRE one more."""
    s = org.service
    spec = {
        "harm_class": "licence_to_operate",
        "irreversible": True,
        "frequency": {"low": 0.004, "high": 0.012},
    }
    org.risks["licence"] = add_risk(s, "pat", org.platform, "Licence withdrawn for good", **spec)
    org.risks["charter"] = add_risk(s, "pat", org.platform, "Charter revoked", **spec)
    org.risks["cert"] = add_risk(s, "sam", org.sre, "Certification lost for good", **spec)
    yearly = {"licence_to_operate": 0.2}
    d = s.draft_budget_allocation(
        agent("ceo"),
        org.root,
        "ten-year limits",
        "t1",
        limits={
            "eal": 100 * M,
            "tail": 400 * M,
            "intangible": {"licence_to_operate": 0.6},
            "irreversible": {"licence_to_operate": 0.5},
        },
        allocations={
            org.platform: {
                "eal": 50 * M,
                "tail": 200 * M,
                "intangible": yearly,
                "irreversible": {"licence_to_operate": 0.3},
            },
            org.data: {
                "eal": 30 * M,
                "tail": 120 * M,
                "intangible": yearly,
                "irreversible": {"licence_to_operate": 0.1},
            },
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    return org


def test_a_risk_that_moves_takes_its_share_of_the_ten_year_limit(final):
    org = final
    assert (ten_year(org, org.platform), ten_year(org, org.data)) == (0.3, 0.1)
    draft, _ = change(
        org, "ceo", "move_risk", "m1", risk_id=org.risks["licence"], target_id=org.data
    )
    platform, data = ten_year(org, org.platform), ten_year(org, org.data)
    # One of three like risks beneath Platform: about a third of its limit goes.
    moved = 0.3 - platform
    assert moved == pytest.approx(0.1, abs=0.03)
    assert data == pytest.approx(0.1 + moved, abs=1e-6)
    # The company's own limit covers both before and after.
    assert ten_year(org, org.root) == 0.5
    assert draft["draft_id"] and org.service.verify()["consistent"]


def test_a_scope_with_no_ten_year_limit_is_not_given_one(final):
    org = final
    assert ten_year(org, org.sre) is None
    change(org, "pat", "move_risk", "m2", risk_id=org.risks["charter"], target_id=org.sre)
    # The risk is still beneath Platform, whose limit covers everything
    # beneath it, so that limit stays; SRE never had one and still has none.
    assert ten_year(org, org.sre) is None
    assert ten_year(org, org.platform) == 0.3


def test_a_scope_that_moves_takes_its_ten_year_limit_with_it(final):
    org = final
    s = org.service
    d = s.draft_budget_allocation(
        agent("pat"),
        org.platform,
        "give SRE a ten-year limit",
        "t2",
        allocations={
            org.sre: {"eal": 10 * M, "tail": 40 * M, "irreversible": {"licence_to_operate": 0.08}}
        },
    )
    s.commit_draft(person("pat"), d["draft_id"])
    change(org, "ceo", "move", "m3", scope_id=org.sre, parent_id=org.data)
    assert ten_year(org, org.sre) == 0.08
    assert ten_year(org, org.platform) == pytest.approx(0.22, abs=1e-6)
    assert ten_year(org, org.data) == pytest.approx(0.18, abs=1e-6)
    assert ten_year(org, org.root) == 0.5
