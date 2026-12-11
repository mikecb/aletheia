"""The risk feed Aletheia publishes, and who may read it (DESIGN 10.8,
step 4)."""

import json

import pytest
from starlette.testclient import TestClient

from aletheia import connectors, riskfeed
from aletheia.model import AletheiaError
from aletheia.web import create_app
from tests import feedcheck
from tests.conftest import agent, person
from tests.idp import Idp, settings, verifier
from tests.test_nomos_catalog import catalog, system  # noqa: F401
from tests.test_nomos_feeds import CONTROL, publisher  # noqa: F401
from tests.test_pallas_obligations import expected, meet, pallas  # noqa: F401
from tests.test_service import set_budgets


@pytest.fixture(scope="module")
def idp():
    return Idp()


def reader_token(idp, client):
    """A service client's own token, as Pocket ID issues one."""
    return idp.token(aud=client, client_id=client, sub=f"client-{client}", email=None,
                     email_verified=None)  # fmt: skip


@pytest.fixture
def named(company, pallas):  # noqa: F811
    """Pat's outage risk names sys_A, and a control on it meets sys_A/sc_enc."""
    s = company.service
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "runs there", "sys", changes={"systems": ["sys_A"]}
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "sys-ok")
    set_budgets(company)
    meet(company, "m1", [{"system": "sys_A", "sub_control": "sc_enc"}])
    return company


def grant(company, client, feed, revoke=False):
    return company.service.grant_feed(person("rita"), client, feed, revoke)


def test_only_the_risk_function_grants_in_person(named):
    s = named.service
    with pytest.raises(AletheiaError, match="only a signed-in person"):
        s.grant_feed(agent("rita"), "pallas", "risk")
    with pytest.raises(AletheiaError, match="only the risk function"):
        s.grant_feed(person("pat"), "pallas", "risk")
    with pytest.raises(AletheiaError, match="feed is one of"):
        s.grant_feed(person("rita"), "pallas", "findings")
    assert grant(named, "pallas", "risk")["granted"] is True
    grant(named, "pallas", "risk-figures")
    assert named.store.read().feed_grants == {"pallas": ["risk", "risk-figures"]}
    grant(named, "pallas", "risk-figures", revoke=True)
    assert named.store.read().feed_grants == {"pallas": ["risk"]}


def test_nothing_is_worked_out_until_someone_may_read_it(named):
    assert named.service.publish_feeds()["published"] == 0
    assert named.store.published_current("risk") == ({}, 0)


def test_the_records_and_their_bands(named):
    s = named.service
    grant(named, "nomos", "risk")
    first = s.publish_feeds()["published"]
    current, last = named.store.published_current("risk")
    assert first == len(current) == 5  # sys_A, sys_B; sc_enc, sc_keys on A; sc_log on B
    a = current['{"system_id":"sys_A"}']["record"]
    assert a["kind"] == "system" and a["active_risks"] == 1
    assert a["scopes"] == [named.platform] and a["band"] in ("low", "medium", "high", "severe")
    assert a["figures"]["expected_loss"] > 0
    b = current['{"system_id":"sys_B"}']["record"]
    assert b["active_risks"] == 0 and b["band"] is None  # nothing names it
    enc = current['{"sub_control":"sc_enc","system_id":"sys_A"}']["record"]
    assert enc["met"] is True and enc["controls"] == 1
    assert enc["figures"]["change_if_failed"] > 0  # the control's work, undone
    keys = current['{"sub_control":"sc_keys","system_id":"sys_A"}']["record"]
    assert keys["met"] is False and keys["figures"]["change_if_failed"] == 0

    # Published again with nothing changed: no lines.
    assert s.publish_feeds()["published"] == 0
    assert named.store.published_current("risk")[1] == last


def test_bands():
    assert riskfeed.band(5, 100) == "low"
    assert riskfeed.band(10, 100) == "medium"
    assert riskfeed.band(60, 100) == "high"
    assert riskfeed.band(100, 100) == "severe"
    assert riskfeed.band(1, None) is None
    assert riskfeed.band(0, 0) == "low"


def app_for(company, idp):
    app = create_app(company.service, settings(), verifier(idp))
    return TestClient(app, base_url="http://testserver")


def getter(client, token):
    def get(path, query):
        r = client.get(path, params=query, headers={"Authorization": f"Bearer {token}"}
                       if token else {})  # fmt: skip
        return r.status_code, r.text

    return get


def test_the_feed_keeps_the_convention(named, idp):
    grant(named, "nomos", "risk")
    named.service.publish_feeds()
    client = app_for(named, idp)
    problems = feedcheck.check_publisher(
        getter(client, reader_token(idp, "nomos")), "risk",
        anonymous=getter(client, None),
    )  # fmt: skip
    assert problems == []


def test_money_figures_only_with_their_grant(named, idp):
    grant(named, "nomos", "risk")
    grant(named, "pallas", "risk")
    grant(named, "pallas", "risk-figures")
    named.service.publish_feeds()
    client = app_for(named, idp)

    def snapshot(who):
        status, text = getter(client, reader_token(idp, who))("/feeds/v1/risk/snapshot", {})
        assert status == 200
        return feedcheck.parse(text)[:-1]

    assert all("figures" not in x["record"] for x in snapshot("nomos"))
    assert all("figures" in x["record"] for x in snapshot("pallas"))
    for who, status in (("horae", 403), (None, 401)):
        got, _ = getter(client, reader_token(idp, who) if who else None)(
            "/feeds/v1/risk/snapshot", {}
        )
        assert got == status
    # A person's token is not a reader's.
    status, _ = getter(client, idp.token(aud="nomos", client_id="nomos"))(
        "/feeds/v1/risk/snapshot", {}
    )
    assert status == 401
    status, _ = getter(client, reader_token(idp, "nomos"))("/feeds/v1/findings/snapshot", {})
    assert status == 403
    status, _ = getter(client, reader_token(idp, "nomos"))(
        "/feeds/v1/risk/changes", {"after": "0", "since": "x"}
    )
    assert status == 400


def test_a_change_and_a_retirement_are_lines(named):
    s = named.service
    grant(named, "nomos", "risk")
    s.publish_feeds()
    _, last = named.store.published_current("risk")
    # The control meeting sc_enc is removed: the obligation is no longer met.
    rid = named.risks["outage"]
    (c,) = s.get_risk(agent("pat"), rid)["controls"]
    out = s.record_control(agent("pat"), rid, "gone", "rm", control_id=c["control_id"],
                           remove=True)  # fmt: skip
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "rm-ok")
    # And Pallas no longer expects sc_keys.
    rows, _ = connectors.pallas_expected_controls(
        [json.dumps(expected(9, "sys_A", "sc_keys", op="retire", to="2026-12-01"))]
    )
    s.record_obligations("pallas", "expected-controls", rows, "9")
    assert s.publish_feeds()["published"] == 3  # sys_A's figures, sc_enc, sc_keys
    lines = named.store.published("risk", last, 100)
    by_key = {json.dumps(x["key"], sort_keys=True): x for x in lines}
    enc = by_key['{"sub_control": "sc_enc", "system_id": "sys_A"}']
    assert enc["op"] == "upsert" and enc["record"]["met"] is False
    keys = by_key['{"sub_control": "sc_keys", "system_id": "sys_A"}']
    assert keys["op"] == "retire"
    current, _ = named.store.published_current("risk")
    assert '{"sub_control":"sc_keys","system_id":"sys_A"}' not in current
