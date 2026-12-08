"""Auto-apply earned by evaluations: judged evidence from an agent applies at
once only while its role's evaluation, on the model the agents run, meets
the bar (STACK 8)."""

from datetime import timedelta

import pytest

from aletheia import evalbar
from aletheia.model import AletheiaError
from tests.conftest import agent, person
from tests.test_judged import SMALL, judged

MODEL = "claude-opus-5-5"


@pytest.fixture
def barred(monkeypatch):
    monkeypatch.setenv("ALETHEIA_EVAL_BAR", "0.8")
    monkeypatch.setenv("ALETHEIA_AGENT_MODEL", MODEL)


def record(s, passed, key, runs=5, model=MODEL):
    return s.record_eval(person("rita"), "update", model, runs, passed, {"a": "x"}, key)


def test_without_a_bar_judged_evidence_applies_as_before(company, monkeypatch):
    monkeypatch.delenv("ALETHEIA_EVAL_BAR", raising=False)
    s, rid = company.service, company.risks["leak"]
    assert judged(s, "dee", rid, "j1", SMALL)["outcome"] == "applied"


def test_judged_evidence_is_proposed_until_the_update_agent_meets_the_bar(company, barred):
    s, rid = company.service, company.risks["leak"]
    held = judged(s, "dee", rid, "j1", SMALL)
    assert held["outcome"] == "proposed" and "Never evaluated" in held["reason"]

    record(s, passed=3, key="low")
    assert "below the bar" in judged(s, "dee", rid, "j2", SMALL)["reason"]
    out = record(s, passed=5, key="high")
    assert out["earned"] and out["role"] == "update"
    assert judged(s, "dee", rid, "j3", SMALL)["outcome"] == "applied"

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("ALETHEIA_AGENT_MODEL", "claude-sonnet-5-5")
    roles = {r["role"]: r for r in s.list_eval_standing(agent("dee"))["roles"]}
    assert "now run claude-sonnet-5-5" in roles["update"]["why"]
    monkeypatch.undo()
    later = s.store.clock() + timedelta(days=91)
    s.store.clock = lambda: later
    roles = {r["role"]: r for r in s.list_eval_standing(agent("dee"))["roles"]}
    assert "days ago" in roles["update"]["why"] and not roles["briefing"]["earned"]


def test_only_a_person_in_the_risk_function_records_an_evaluation(company, barred):
    s = company.service
    for who in (agent("rita"), person("pat")):
        with pytest.raises(AletheiaError) as e:
            s.record_eval(who, "update", MODEL, 1, 1, {}, "k")
        assert e.value.code == "not_permitted_for_tier"
    with pytest.raises(AletheiaError):
        s.record_eval(person("rita"), "update", MODEL, 1, 2, {}, "k2")
    record(s, passed=5, key="k3")
    assert s.store.read().eval_results["update"]["recorded_by"] == "rita"
    assert s.verify()["consistent"]


def test_an_evaluation_is_summed_for_each_role():
    got = evalbar.by_role([
        {"role": "update", "scenario": "a", "passed": True},
        {"role": "update", "scenario": "a", "passed": False},
    ])  # fmt: skip
    assert got["update"] == {"runs": 2, "passed": 1, "by_scenario": {"a": "1/2"}}
