"""The tool interface, called the way an agent calls it."""

import asyncio
import json

import pytest

from aletheia.model import Principal
from aletheia.tools import build_server
from tests.conftest import person


def tool(server, name, **args):
    async def go():
        return await server.call_tool(name, args)

    result = asyncio.run(go())
    content = result[0] if isinstance(result, tuple) else result
    content = getattr(content, "content", content)
    return json.loads(content[0].text)


@pytest.fixture
def servers(company):
    return {who: build_server(company.service, Principal(id=who)) for who in ("ceo", "pat", "dee")}


def test_every_phase_one_tool_is_listed_with_a_description(servers):
    tools = asyncio.run(servers["pat"].list_tools())
    names = {t.name for t in tools}
    assert names == {
        "whoami",
        "list_my_actions",
        "get_scope",
        "list_risks",
        "get_risk",
        "get_estimate_history",
        "search_register",
        "list_drivers",
        "propose_risk",
        "submit_evidence",
        "decide_proposal",
        "draft_budget_allocation",
        "draft_scope_change",
        "get_approval",
        "what_if",
    }
    assert all(t.description and len(t.description) > 40 for t in tools)
    schema = next(t for t in tools if t.name == "submit_evidence").input_schema
    assert set(schema["required"]) == {
        "risk_id",
        "kind",
        "summary",
        "effects",
        "rationale",
        "idempotency_key",
    }


def test_an_owners_agent_can_do_a_weekly_check_in(servers, company):
    pat = servers["pat"]
    assert tool(pat, "whoami")["owns"][0]["name"] == "Platform"
    scope = tool(pat, "get_scope")
    top = scope["top_contributors"][0]
    risk = tool(pat, "get_risk", risk_id=top["risk_id"])
    assert risk["title"] == top["title"] and "estimate" in risk
    out = tool(
        pat,
        "submit_evidence",
        risk_id=top["risk_id"],
        kind="observed",
        summary="No incidents in two years of logs",
        effects=[{"factor": "frequency", "observations": {"events": 0, "years": 2}}],
        rationale="Incident log review",
        idempotency_key="weekly-1",
        source={"ref": "incident-log-2026"},
    )
    assert out["outcome"] == "applied"
    assert int(out["effect"]["eal"]["after"]) < int(out["effect"]["eal"]["before"])
    hist = tool(pat, "get_estimate_history", risk_id=top["risk_id"], factor="frequency")
    assert hist["chain"][-1]["source_ref"] == "incident-log-2026"


def test_an_agent_can_prepare_but_not_commit_a_budget(servers, company):
    ceo = servers["ceo"]
    draft = tool(
        ceo,
        "draft_budget_allocation",
        scope_id=company.root,
        rationale="plan",
        idempotency_key="b1",
        limits={"eal": 9_000_000, "tail": 30_000_000},
    )
    assert draft["status"] == "waiting"
    assert "commit" not in {t.name for t in asyncio.run(ceo.list_tools())}
    assert tool(ceo, "get_scope", scope_id=company.root)["budget"] is None
    company.service.commit_draft(person("ceo"), draft["draft_id"])
    assert tool(ceo, "get_approval", draft_id=draft["draft_id"])["status"] == "committed"
    assert tool(ceo, "get_scope", scope_id=company.root)["budget"]["limits"]["tail"] == "30000000"


def test_errors_reach_the_agent_with_their_code(servers, company):
    with pytest.raises(Exception, match="not_found"):
        tool(servers["pat"], "get_scope", scope_id=company.data)
    with pytest.raises(Exception, match="invalid_input.*low must be less than high"):
        tool(
            servers["pat"],
            "propose_risk",
            rationale="r",
            idempotency_key="k",
            risk={
                "scope_id": company.platform,
                "title": "t",
                "origin": "endogenous",
                "arises_from": "x",
                "frequency": {"low": 3, "high": 1},
                "magnitude": {"low": 1, "high": 2},
            },
        )


def test_an_unexpected_failure_is_not_described_to_the_agent(servers, company, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("password=hunter2 at 10.0.0.5")

    monkeypatch.setattr(company.service, "whoami", boom)
    with pytest.raises(Exception) as e:
        tool(servers["pat"], "whoami")
    assert "hunter2" not in str(e.value)
