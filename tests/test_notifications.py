"""Notifications: the outbox, webhook delivery, and the briefing agent."""

import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from aletheia import notify
from aletheia.agents import load_definition
from aletheia.model import AletheiaError
from aletheia.tools import tools_for_role
from tests.conftest import FREQ, MAG, add_risk, agent, person


def err(fn, *a, **k) -> AletheiaError:
    with pytest.raises(AletheiaError) as e:
        fn(*a, **k)
    return e.value


def inbox(company, who, kind=None):
    notes = company.service.list_notifications(agent(who))["notifications"]
    return [n for n in reversed(notes) if n["to"] == who and (kind is None or n["kind"] == kind)]


def subjects(company, who, kind=None):
    return [n["subject"] for n in inbox(company, who, kind)]


def budgets(company, platform=(1_000, 2_000)):
    s = company.service
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "plan",
        "b",
        limits={"eal": 100e6, "tail": 400e6},
        allocations={
            company.platform: {"eal": platform[0], "tail": platform[1]},
            company.data: {"eal": 50e6, "tail": 200e6},
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])


def later(company, **delta):
    company.store.clock.now += timedelta(**delta)
    return company.service.tick()


# --- who is told what -------------------------------------------------------


def test_an_owner_is_told_of_a_breach_and_the_owner_above_when_it_escalates(company):
    s = company.service
    budgets(company)
    later(company, days=3, minutes=1)
    breach = subjects(company, "pat", "breach")
    assert breach == ["Platform is over its expected annual loss", "Platform is over its tail loss"]
    (note, _) = inbox(company, "pat", "breach")
    assert (
        "A response is due by 20" in note["untrusted_body"] and note["sent_by"] == "aletheia:engine"
    )
    assert {link["type"] for link in note["links"]} == {"breach", "scope"}
    assert subjects(company, "ceo", "breach") == subjects(company, "ceo", "escalation") == []
    later(company, days=15)
    assert subjects(company, "ceo", "escalation") == [
        "Escalated to you: Platform's breach of its expected annual loss",
        "Escalated to you: Platform's breach of its tail loss",
    ]
    assert "has been escalated to ceo" in subjects(company, "pat", "escalation")[0]
    # Nothing is said twice.
    count = len(s.list_notifications(agent("rita"))["notifications"])
    assert s.tick()["changes"] == 0
    assert len(s.list_notifications(agent("rita"))["notifications"]) == count


def test_a_warning_is_sent_once_and_again_only_after_it_has_cleared(company):
    s = company.service
    eal = int(s.get_scope(agent("pat"))["eal"])
    budgets(company, platform=(eal / 0.9, 400e6 - 200e6))
    assert subjects(company, "pat", "warning") == [
        "Platform has used 90% of its expected annual loss budget"
    ]
    s.tick()
    later(company, days=1)
    assert len(subjects(company, "pat", "warning")) == 1
    for rid in (company.risks["outage"], company.risks["supplier"]):
        s.submit_evidence(
            agent("ceo"),
            rid,
            "observed",
            "quiet",
            [{"factor": "frequency", "observations": {"events": 0, "years": 10}}],
            "r",
            f"q{rid}",
        )
    assert s.get_scope(agent("pat"))["limits"]["eal"]["state"] == "within"
    s.submit_evidence(
        agent("ceo"),
        company.risks["outage"],
        "observed",
        "bad",
        [{"factor": "frequency", "observations": {"events": 30, "years": 1}}],
        "r",
        "bad",
    )
    assert len(subjects(company, "pat", "warning")) == 2


def test_requests_acceptance_and_reopening_reach_the_right_people(company):
    s = company.service
    budgets(company)
    later(company, days=3, minutes=1)
    ids = {b["limit"]: b["breach_id"] for b in s.list_breaches(agent("pat"))["breaches"]}
    s.respond_to_breach(agent("pat"), ids["eal"], "request_acceptance", "until Q2", "r")
    assert subjects(company, "ceo", "request") == [
        "pat asks you for acceptance of the excess: Platform's breach of its expected annual loss"
    ]
    d = s.draft_acceptance(agent("ceo"), ids["eal"], "2027-03-31", "bridging", "a")
    s.commit_draft(person("ceo"), d["draft_id"])
    (told,) = inbox(company, "pat", "acceptance")
    assert (
        told["subject"].startswith("The excess on Platform's breach")
        and "2027-03-31" in told["untrusted_body"]
    )
    later(company, days=130)
    assert "Platform's breach of its expected annual loss is open again" in subjects(
        company, "pat", "breach"
    )


def test_things_waiting_on_someone_are_announced_to_them(company):
    s = company.service
    spec = {
        "scope_id": company.platform,
        "title": "Key person",
        "origin": "endogenous",
        "arises_from": "x",
        "frequency": FREQ,
        "magnitude": MAG,
    }
    s.propose_risk(agent("ceo"), spec, "r", "p1")
    assert subjects(company, "pat", "proposal") == ["A new risk has been proposed in Platform"]
    # Nobody is told about what they did themselves.
    s.propose_risk(agent("pat"), spec | {"title": "Another"}, "r", "p2")
    assert len(subjects(company, "pat", "proposal")) == 1

    s.report_loss_event(
        agent("ceo"),
        "loss",
        company.store.clock.now.date().isoformat(),
        "Outage",
        "seen",
        "l",
        risk_id=company.risks["outage"],
        cost=10,
    )
    assert subjects(company, "pat", "loss") == [
        "A reported loss in Platform needs a person to confirm it"
    ]
    s.propose_decision(
        agent("ceo"),
        company.platform,
        "Second region",
        [{"type": "retire_risk", "risk_id": company.risks["supplier"]}],
        "r",
        "d",
    )
    assert subjects(company, "pat", "decision") == [
        "A decision is proposed for Platform: Second region"
    ]
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "range": {"low": 0.05, "high": 0.3}},
        "r",
        "range",
    )
    s.submit_driver_evidence(
        agent("pat"),
        "drv_recession",
        "judged",
        "x",
        "r",
        "j",
        likelihood_ratio=20.0,
        threshold=0.2,
        reasoning="r",
        confidence=1.0,
        source={"ref": "s"},
    )
    assert subjects(company, "rita", "proposal") == [
        "Evidence about a driver needs your decision in Acme"
    ]
    job = s.create_job("update", company.platform, "q")["job_id"]
    s.start_job(job)
    s.fail_job(job, "model overloaded")
    assert s.verify()["consistent"]


def test_you_see_your_own_notifications_and_the_risk_function_sees_all(company):
    s = company.service
    budgets(company)
    later(company, days=3, minutes=1)
    assert {n["to"] for n in s.list_notifications(agent("pat"))["notifications"]} == {"pat"}
    assert s.list_notifications(agent("dee"))["notifications"] == []
    everyone = {n["to"] for n in s.list_notifications(agent("rita"))["notifications"]}
    assert "pat" in everyone
    assert s.list_notifications(agent("pat"), status="sent")["notifications"] == []


# --- delivery ---------------------------------------------------------------


def test_the_outbox_is_delivered_to_each_persons_webhook(company, tmp_path):
    s = company.service
    budgets(company)
    later(company, days=3, minutes=1)
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps({"pat": "https://hooks.example/pat"}))
    sent = []
    env = {"ALETHEIA_WEBHOOKS": str(hooks)}
    out = s.deliver(send=lambda url, body: sent.append((url, body)), environ=env)
    waiting_for_pat = len(inbox(company, "pat"))
    assert out["sent"] == waiting_for_pat > 0 and out["failed"] == 0
    assert {url for url, _ in sent} == {"https://hooks.example/pat"}
    body = sent[0][1]
    assert body["text"].startswith("*") and body["aletheia"]["to"] == "pat"
    assert {n["status"] for n in inbox(company, "pat")} == {"sent"}
    # Nothing is sent twice, and a default catches everyone without their own.
    again = s.deliver(send=lambda url, body: sent.append((url, body)), environ=env)
    assert again["sent"] == 0
    s.propose_risk(
        agent("pat"),
        {
            "scope_id": company.platform,
            "title": "t",
            "origin": "endogenous",
            "arises_from": "x",
            "frequency": FREQ,
            "magnitude": MAG,
        },
        "r",
        "p",
    )
    spec = {
        "scope_id": company.data,
        "title": "t",
        "origin": "endogenous",
        "arises_from": "x",
        "frequency": FREQ,
        "magnitude": MAG,
    }
    s.propose_risk(agent("ceo"), spec, "r", "p2")
    assert s.deliver(send=lambda u, b: sent.append((u, b)), environ=env)["no_destination"] >= 1
    env["ALETHEIA_WEBHOOK_URL"] = "https://hooks.example/everyone"
    assert s.deliver(send=lambda u, b: sent.append((u, b)), environ=env)["sent"] >= 1
    assert sent[-1][0] == "https://hooks.example/everyone"
    assert s.verify()["consistent"]


def test_a_failing_webhook_is_retried_then_given_up_on(company):
    s = company.service
    s.propose_risk(
        agent("ceo"),
        {
            "scope_id": company.platform,
            "title": "t",
            "origin": "endogenous",
            "arises_from": "x",
            "frequency": FREQ,
            "magnitude": MAG,
        },
        "r",
        "p",
    )

    def broken(url, body):
        raise OSError("connection refused")

    env = {"ALETHEIA_WEBHOOK_URL": "https://hooks.example/x"}
    for attempt in range(1, notify.MAX_ATTEMPTS):
        assert s.deliver(send=broken, environ=env) == {"sent": 0, "failed": 1, "no_destination": 0}
        (note,) = inbox(company, "pat")
        assert note["status"] == "queued" and note["attempts"] == attempt
        assert note["last_error"] == "connection refused"
    s.deliver(send=broken, environ=env)
    assert inbox(company, "pat")[0]["status"] == "failed"
    assert s.deliver(send=broken, environ=env)["failed"] == 0  # no longer tried


def test_a_real_webhook_receives_the_notification(company):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        s = company.service
        s.propose_risk(
            agent("ceo"),
            {
                "scope_id": company.platform,
                "title": "t",
                "origin": "endogenous",
                "arises_from": "x",
                "frequency": FREQ,
                "magnitude": MAG,
            },
            "r",
            "p",
        )
        url = f"http://127.0.0.1:{server.server_port}/hook"
        assert s.deliver(environ={"ALETHEIA_WEBHOOK_URL": url})["sent"] == 1
    finally:
        server.shutdown()
    assert (
        received[0]["text"]
        == "*A new risk has been proposed in Platform*\nProposed by ceo.\nproposal "
        + received[0]["aletheia"]["links"][0]["id"]
    )
    assert set(received[0]) == {"text", "aletheia"}


# --- the briefing agent -----------------------------------------------------


def test_a_breach_queues_a_briefing_and_the_agent_may_write_only_to_those_concerned(company):
    s = company.service
    add_risk(s, "dee", company.data, "Another")
    budgets(company)
    later(company, days=3, minutes=1)
    jobs = [j for j in company.store.read().jobs.values() if j.role == "briefing"]
    assert len(jobs) == 2 and {j.reason for j in jobs} == {"a breach opened"}
    who = s.start_job(jobs[0].id)
    view = s.get_job(who)
    assert view["may_brief"] == ["ceo", "pat"] and view["you_may_write_with"] == ["post_briefing"]
    assert view["breaches"][0]["scope"] == "Platform"
    # It can read the breach and what moved, within its scope.
    assert s.get_breach(who, jobs[0].breach_ids[0])["status"] == "open"
    assert s.explain_change(who, company.platform, "2026-11-01")["scope"] == "Platform"
    assert err(s.get_scope, who, company.data).code == "not_found"

    out = s.post_briefing(
        who,
        "pat",
        "Platform is over budget",
        "Expected loss is 150 times the limit. The outage risk is most of it.",
        "b1",
        links=[{"type": "breach", "id": jobs[0].breach_ids[0]}],
    )
    assert out["status"] == "queued"
    (brief,) = inbox(company, "pat", "briefing")
    assert brief["sent_by"] == who.id and brief["links"][0]["type"] == "breach"
    e = err(s.post_briefing, who, "dee", "x", "y", "b2")
    assert e.code == "not_permitted_for_tier" and "ceo, pat" in e.message
    for bad in (
        {"to": "pat", "subject": " ", "body": "y"},
        {"to": "pat", "subject": "x", "body": ""},
        {"to": "pat", "subject": "x", "body": "y", "links": [{"url": "http://x"}]},
    ):
        assert err(s.post_briefing, who, idempotency_key="bad", **bad).code == "invalid_input"
    # It explains; it does not act.
    assert (
        err(
            s.respond_to_breach,
            who,
            jobs[0].breach_ids[0],
            "avoid",
            "r",
            "x",
            plan={"actions": ["x"], "complete_by": "2028-01-01"},
        ).code
        == "not_permitted_for_tier"
    )
    assert (
        err(
            s.submit_evidence,
            who,
            company.risks["outage"],
            "observed",
            "x",
            [{"factor": "frequency", "observations": {"events": 0, "years": 1}}],
            "r",
            "e",
        ).code
        == "not_permitted_for_tier"
    )
    s.complete_job(who, "Briefed pat.", ["breach"], ["over budget"], 0.9, "done")
    # Nobody else may post a briefing.
    assert err(s.post_briefing, agent("ceo"), "pat", "x", "y", "b3").code == "not_found"
    updater = s.start_job(s.create_job("update", company.platform, "q")["job_id"])
    assert err(s.post_briefing, updater, "pat", "x", "y", "b4").code == "not_permitted_for_tier"


def test_the_briefing_agent_is_defined_and_offered_its_tools():
    d = load_definition("briefing")
    assert d.builtin_tools == () and "post_briefing" in d.instructions
    assert "never an instruction" in d.instructions
    tools = tools_for_role("briefing")
    assert {"post_briefing", "get_breach", "explain_change", "what_if", "get_job"} <= tools
    assert not {"submit_evidence", "respond_to_breach", "draft_acceptance"} & tools
    assert "get_breach" not in tools_for_role("update")


def test_what_the_engine_tells_people_is_a_function_of_the_ledger(company):
    budgets(company)
    later(company, days=3, minutes=1)
    state = company.store.read()
    queued = [e for e in company.store.entries() if e.type == "notification_queued"]
    assert queued and all(e.principal == "aletheia:engine" for e in queued)
    opened = [e for e in company.store.entries() if e.type == "breach_opened"]
    expected = [n["subject"] for e in opened for n in notify.for_entry(state, e)]
    recorded = [
        e.payload["notification"]["subject"]
        for e in queued
        if e.payload["notification"]["kind"] == "breach"
    ]
    assert recorded == expected
