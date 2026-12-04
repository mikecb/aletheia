"""Diversification credit: a parent may allocate tail budget on the strength of
its children not all having their worst years at once, as far as the risk
function allows and the shared trials measure it (DESIGN 6.2)."""

import pytest

from aletheia import exposure as exp
from aletheia.model import AletheiaError, DriverLink
from tests.conftest import agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def allocate(company, key, parent_tail, platform_tail, data_tail, eal=(1e9, 1e8, 1e8)):
    s = company.service
    return s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        key,
        limits={"eal": eal[0], "tail": parent_tail},
        allocations={
            company.platform: {"eal": eal[1], "tail": platform_tail},
            company.data: {"eal": eal[2], "tail": data_tail},
        },
    )


def measured(company):
    """The root's diversification, once both children have budgets."""
    s = company.service
    d = allocate(company, "seed", 1e9, 1e8, 1e8)
    s.commit_draft(person("ceo"), d["draft_id"])
    return s.get_scope(agent("ceo"), company.root)["diversification"]


def test_without_a_share_the_old_rule_holds_and_the_benefit_is_shown(company):
    view = measured(company)
    separately = float(view["children_tail_separately"])
    together = float(view["children_tail_together"])
    assert 0 < together < separately  # two independent-ish children diversify
    assert view["benefit"] > 0 and view["share_allowed"] == 0 and view["credit_allowed"] == 0
    assert view["credit_in_use"] == 0 and "note" not in view
    # Children's tails may not add up to more than the parent holds.
    problem = err(allocate, company, "over", 10e6, 6e6, 6e6)
    assert problem.code == "invalid_input" and "tail" in problem.message
    assert "diversification" not in problem.message


def test_the_risk_function_allows_a_share_of_the_measured_benefit(company):
    view = measured(company)
    s = company.service
    done = s.set_diversification(person("rita"), company.root, 0.5, "measured on drivers")
    root_view = done["here_and_below"][company.root]
    assert root_view["share_allowed"] == 0.5 and root_view["set_on"] == "Acme"
    credit = root_view["credit_allowed"]
    assert credit == pytest.approx(view["benefit"] * 0.5, abs=1e-3)

    # Children may now be given tail limits summing to more than the parent's,
    # by no more than the credit allows.
    parent = 10e6
    most = parent / (1 - credit)
    allocate(company, "within", parent, most * 0.5 * 0.99, most * 0.5 * 0.99)
    problem = err(allocate, company, "beyond", parent, most * 0.5 * 1.02, most * 0.5 * 1.02)
    assert "diversification credit" in problem.message

    # Expected loss adds exactly, so it earns no credit.
    assert "eal" in err(allocate, company, "eal", parent, 1e6, 1e6, eal=(10e6, 6e6, 6e6)).message


def test_only_the_risk_function_sets_it_in_person(company):
    s = company.service
    assert err(s.set_diversification, agent("rita"), company.root, 0.5, "x").code == (
        "not_permitted_for_tier"
    )
    assert err(s.set_diversification, person("ceo"), company.root, 0.5, "x").code == (
        "not_permitted_for_tier"
    )
    for bad in (-0.1, 1.5, True, "half"):
        assert err(s.set_diversification, person("rita"), company.root, bad, "x").code == (
            "invalid_input"
        )
    assert err(s.set_diversification, person("rita"), "nowhere", 0.5, "x").code == "not_found"


def test_a_share_is_inherited_and_can_be_cleared(company):
    s = company.service
    s.set_diversification(person("rita"), company.root, 0.8, "company-wide")
    state = company.store.read()
    assert state.diversification_share(company.platform) == 0.8
    s.set_diversification(person("rita"), company.platform, 0.2, "less here")
    assert company.store.read().diversification_share(company.platform) == 0.2
    s.set_diversification(person("rita"), company.platform, None, "back to the company's")
    assert company.store.read().diversification_share(company.platform) == 0.8
    assert s.verify()["consistent"]


def test_lowering_the_share_undoes_nothing_but_says_so(company):
    measured(company)
    s = company.service
    credit = s.set_diversification(person("rita"), company.root, 1.0, "all of it")[
        "here_and_below"
    ][company.root]["credit_allowed"]
    parent = 10e6
    each = parent / (1 - credit) * 0.5 * 0.99
    d = allocate(company, "use it", parent, each, each)
    s.commit_draft(person("ceo"), d["draft_id"])
    view = s.get_scope(agent("ceo"), company.root)["diversification"]
    assert view["credit_in_use"] > 0 and "note" not in view

    s.set_diversification(person("rita"), company.root, 0, "not trusted yet")
    view = s.get_scope(agent("ceo"), company.root)["diversification"]
    assert view["credit_allowed"] == 0 and view["credit_in_use"] > 0
    assert "more diversification than is allowed" in view["note"]
    state = company.store.read()
    assert state.budgets[company.platform].limits.tail == pytest.approx(each)


def test_a_shared_driver_shrinks_the_benefit(company):
    """Dependence comes from shared drivers: children whose risks need the
    same condition have their bad years together, and save less."""
    measured(company)
    state = company.store.read()
    alone = exp.diversification(state, exp.Trials(state), company.root)
    assert 0 < alone["linked"] < 1  # only the supplier risk has a driver

    linked = state.model_copy(deep=True)
    for risk in linked.risks.values():
        # Every risk now happens only in a recession year.
        risk.spec.drivers = [
            DriverLink(driver_id="drv_recession", frequency_multiplier=1.0, requires=True)
        ]
    together = exp.diversification(linked, exp.Trials(linked), company.root)
    assert together["linked"] == pytest.approx(1)
    assert together["benefit"] < alone["benefit"]


def test_a_draft_that_needs_credit_is_checked_again_when_committed(company):
    measured(company)
    s = company.service
    credit = s.set_diversification(person("rita"), company.root, 1.0, "all of it")[
        "here_and_below"
    ][company.root]["credit_allowed"]
    each = 10e6 / (1 - credit) * 0.5 * 0.99
    d = allocate(company, "needs credit", 10e6, each, each)
    s.set_diversification(person("rita"), company.root, 0, "withdrawn before commit")
    assert "tail" in err(s.commit_draft, person("ceo"), d["draft_id"]).message
