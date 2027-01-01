"""The web view: sign-in, read-only pages, and committing in person."""

import time
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from aletheia import web
from aletheia.web import create_app
from tests.conftest import FREQ, MAG, add_risk, agent
from tests.idp import ISSUER, Idp, settings, verifier


class Browser:
    """One person's browser, the web view, and the identity provider."""

    def __init__(self, company, idp):
        self.company, self.idp, self.now = company, idp, time.time()
        self.exchanged: list[dict] = []
        self.id_token_claims: dict = {}
        app = create_app(
            company.service, settings(), verifier(idp), self._exchange, clock=lambda: self.now
        )
        self.client = TestClient(app, base_url="http://testserver", follow_redirects=False)

    def _exchange(self, endpoint, fields):
        self.exchanged.append({"endpoint": endpoint, **fields})
        return {"id_token": self.idp.token(aud="web", **self.id_token_claims)}

    def sign_in(self, who, path="/login", **claims):
        """Go to the provider and come back signed in as `who`."""
        to_provider = self.client.get(path)
        assert to_provider.status_code == 303
        asked = parse_qs(urlparse(to_provider.headers["location"]).query)
        self.id_token_claims = {"email": who, "nonce": asked["nonce"][0]} | claims
        back = self.client.get(f"/callback?code=abc&state={asked['state'][0]}")
        return to_provider, asked, back

    def csrf(self):
        """The form token in this browser's session, as our pages embed it."""
        import base64
        import json

        body = self.client.cookies.get(web.SESSION_COOKIE).rsplit(".", 1)[0]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["csrf"]

    def with_session(self, value):
        """A new browser holding the given session cookie."""
        other = Browser(self.company, self.idp)
        other.now = self.now
        other.client.cookies.set(web.SESSION_COOKIE, value)
        return other


@pytest.fixture(scope="module")
def idp():
    return Idp()


@pytest.fixture
def browser(company, idp):
    return Browser(company, idp)


def draft_budget(company, key="b"):
    return company.service.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "The FY27 plan <b>as agreed</b>",
        key,
        limits={"eal": 9_000_000, "tail": 30_000_000},
    )["draft_id"]


# The link shown in place of the buttons when the sign-in is not fresh.
AGAIN = 'href="/login?fresh=1&amp;next=/approvals"'


# --- sign-in ----------------------------------------------------------------


def test_nothing_is_shown_until_you_sign_in(browser):
    for path in ("/", "/approvals", "/scope/anything"):
        r = browser.client.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    assert browser.client.post("/approvals/draft_x", data={}).status_code == 303
    assert browser.client.get("/static/app.css").status_code == 200


def test_signing_in_goes_through_the_provider_and_proves_the_request(browser):
    to_provider, asked, back = browser.sign_in("pat", "/login?next=/approvals")
    assert to_provider.headers["location"].startswith(f"{ISSUER}/authorize?")
    assert asked["client_id"] == ["web"] and asked["response_type"] == ["code"]
    assert asked["redirect_uri"] == ["http://testserver/callback"]
    assert asked["code_challenge_method"] == ["S256"] and "prompt" not in asked
    assert back.status_code == 303 and back.headers["location"] == "/approvals"
    (sent,) = browser.exchanged
    assert sent["endpoint"] == f"{ISSUER}/token" and sent["code"] == "abc"
    assert sent["grant_type"] == "authorization_code" and sent["client_secret"] == "s"
    # The proof sent to the token endpoint is the one whose hash went to the provider.
    import base64
    import hashlib

    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert asked["code_challenge"] == [challenge]
    # RFC 7636 4.1: providers refuse a verifier outside 43 to 128 characters.
    assert 43 <= len(sent["code_verifier"]) <= 128
    home = browser.client.get("/")
    assert home.status_code == 200 and "pat · " in home.text and "Platform" in home.text
    cookie = back.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie


def test_sign_in_responses_that_do_not_belong_are_refused(browser):
    assert browser.client.get("/callback?code=abc&state=guess").status_code == 400
    _, asked, _ = browser.sign_in("pat")
    browser.client.cookies.clear()
    browser.client.get("/login")
    wrong_state = browser.client.get(f"/callback?code=abc&state={asked['state'][0]}")
    assert wrong_state.status_code == 400 and "did not match" in wrong_state.text
    # A token minted for a different sign-in attempt.
    fresh = Browser(browser.company, browser.idp)
    to_provider = fresh.client.get("/login")
    state = parse_qs(urlparse(to_provider.headers["location"]).query)["state"][0]
    fresh.id_token_claims = {"email": "ceo", "nonce": "someone-elses"}
    replay = fresh.client.get(f"/callback?code=abc&state={state}")
    assert replay.status_code == 400 and "does not match the request" in replay.text
    assert fresh.client.get("/").status_code == 303  # still signed out
    # An unverified address is nobody.
    other = Browser(browser.company, browser.idp)
    _, _, back = other.sign_in("ceo", email_verified=False)
    assert back.status_code == 400 and "not verified" in back.text


def test_you_are_only_ever_sent_back_to_this_site(browser):
    _, _, back = browser.sign_in("pat", "/login?next=https://evil.example/")
    assert back.headers["location"] == "/"
    other = Browser(browser.company, browser.idp)
    _, _, back = other.sign_in("pat", "/login?next=//evil.example/")
    assert back.headers["location"] == "/"


def test_a_tampered_or_expired_session_is_no_session(browser):
    browser.sign_in("pat")
    value = browser.client.cookies.get(web.SESSION_COOKIE)
    body, mac = value.rsplit(".", 1)
    assert browser.with_session(value).client.get("/").status_code == 200
    assert browser.with_session(f"{body}.{'0' * len(mac)}").client.get("/").status_code == 303
    assert browser.with_session("nonsense").client.get("/").status_code == 303
    late = browser.with_session(value)
    late.now += web.SESSION_SECONDS + 1
    assert late.client.get("/").status_code == 303
    assert browser.client.get("/logout").status_code == 303
    assert browser.client.get("/").status_code == 303


# --- reading ----------------------------------------------------------------


def test_you_see_your_scopes_and_nothing_outside_your_authority(browser, company):
    add_risk(company.service, "pat", company.platform, "<script>alert(1)</script> injection")
    browser.sign_in("pat")
    page = browser.client.get(f"/scope/{company.platform}")
    assert page.status_code == 200 and "Regional outage" in page.text and "unbudgeted" in page.text
    # Text written by others is shown as text.
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; injection" in page.text
    assert page.headers["content-security-policy"].startswith("default-src 'none'")
    assert page.headers["cache-control"] == "no-store"
    hidden = browser.client.get(f"/scope/{company.data}")
    assert hidden.status_code == 404 and "no such scope" in hidden.text
    assert "Data leak" not in hidden.text
    stranger = Browser(company, browser.idp)
    stranger.sign_in("nobody")
    assert "You do not own a scope" in stranger.client.get("/").text


def test_a_decision_page_shows_its_gain_beside_the_loss_it_adds(browser, company):
    s = company.service
    out = s.propose_decision(
        agent("pat"),
        company.platform,
        "Open a <b>second</b> region",
        [
            {
                "type": "add_risk",
                "risk": {"title": "Failover misfires", "frequency": FREQ, "magnitude": MAG},
            }
        ],
        "EU customers",
        "d1",
        expected_gain={"low": 500_000, "high": 3_000_000},
    )
    browser.sign_in("pat")
    scope = browser.client.get(f"/scope/{company.platform}")
    assert f"/decision/{out['decision_id']}" in scope.text
    page = browser.client.get(f"/decision/{out['decision_id']}")
    text = " ".join(page.text.split())
    assert page.status_code == 200 and "If it were taken now" in text
    assert "Chance the gain falls short of the loss it adds" in text
    assert "never netted" in text and "&lt;b&gt;second&lt;/b&gt;" in page.text
    assert browser.client.get("/decision/dec_nope").status_code == 404
    other = Browser(company, browser.idp)
    other.sign_in("dee")
    assert other.client.get(f"/decision/{out['decision_id']}").status_code == 404


# --- committing in person ---------------------------------------------------


def test_a_draft_shows_exactly_what_it_does_and_takes_effect_only_on_commit(browser, company):
    s = company.service
    draft = draft_budget(company)
    browser.sign_in("ceo")
    page = browser.client.get("/approvals")
    assert "Committing this will do exactly the following" in page.text
    assert "9000000" in page.text and "30000000" in page.text and "Acme" in page.text
    assert "The FY27 plan &lt;b&gt;as agreed&lt;/b&gt;" in page.text
    assert s.get_scope(agent("ceo"), company.root)["budget"] is None

    done = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert done.status_code == 303 and "committed" in done.headers["location"]
    assert s.get_scope(agent("ceo"), company.root)["budget"]["limits"]["eal"] == "9000000"
    assert "The draft was committed." in browser.client.get(done.headers["location"]).text
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text
    entry = [e for e in company.store.entries() if e.type == "draft_committed"][-1]
    assert entry.principal == "ceo"
    # Sending the same commit twice does nothing more; changing your mind afterwards is refused.
    again = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert again.status_code == 303
    commits = [e for e in company.store.entries() if e.payload.get("draft_id") == draft]
    assert [e.type for e in commits] == ["draft_committed"]
    undo = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "decline"}
    )
    assert undo.status_code == 400 and "already committed" in undo.text


def test_a_commit_needs_our_form_and_a_sign_in_from_just_now(browser, company):
    s, draft = company.service, draft_budget(company)
    browser.sign_in("ceo")
    forged = browser.client.post(
        f"/approvals/{draft}", data={"csrf": "guess", "decision": "commit"}
    )
    assert forged.status_code == 403 and "Nothing was changed" in forged.text
    missing = browser.client.post(f"/approvals/{draft}", data={"decision": "commit"})
    assert missing.status_code == 403
    assert s.get_scope(agent("ceo"), company.root)["budget"] is None

    page = browser.client.get("/approvals").text
    assert "Commit</button>" in page and "Sign in again" not in page

    token = browser.csrf()
    browser.now += web.FRESH_SECONDS + 1  # the sign-in is no longer fresh
    # The page offers a link to sign in again, not the buttons: a form's submission
    # redirected to the provider is stopped by form-action (STACK 9).
    page = browser.client.get("/approvals").text
    assert AGAIN in page and "Sign in again to commit" in page
    assert "Commit</button>" not in page and "Decline</button>" not in page
    # Sent anyway, from a page shown earlier, it is refused here, on this site.
    stale = browser.client.post(f"/approvals/{draft}", data={"csrf": token, "decision": "commit"})
    assert stale.status_code == 403 and "location" not in stale.headers
    assert "Nothing was changed" in stale.text and AGAIN in stale.text
    assert s.get_scope(agent("ceo"), company.root)["budget"] is None
    # Signing in again asks the provider to make the person prove themselves now.
    _, asked, back = browser.sign_in("ceo", "/login?fresh=1&next=/approvals")
    assert asked["prompt"] == ["login"] and asked["max_age"] == ["0"]
    assert back.headers["location"] == "/approvals"
    assert "Commit</button>" in browser.client.get("/approvals").text
    ok = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert ok.status_code == 303 and s.get_scope(agent("ceo"), company.root)["budget"] is not None


def test_a_provider_that_says_the_sign_in_is_old_is_believed(browser, company):
    draft = draft_budget(company)
    browser.sign_in("ceo", auth_time=int(browser.now) - 3600)  # signed in an hour ago, silently
    r = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert r.status_code == 403 and "location" not in r.headers
    assert company.service.get_scope(agent("ceo"), company.root)["budget"] is None
    assert "Sign in again to commit" in browser.client.get("/approvals").text


def test_only_the_approver_can_commit_and_declining_changes_nothing(browser, company):
    s, draft = company.service, draft_budget(company)
    browser.sign_in("pat")
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text
    other = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert other.status_code == 404
    boss = Browser(company, browser.idp)
    boss.sign_in("ceo")
    declined = boss.client.post(
        f"/approvals/{draft}", data={"csrf": boss.csrf(), "decision": "decline"}
    )
    assert "declined" in declined.headers["location"]
    assert s.get_scope(agent("ceo"), company.root)["budget"] is None
    assert s.get_approval(agent("ceo"), draft)["status"] == "declined"


def test_a_draft_that_can_no_longer_be_committed_says_so(browser, company):
    s = company.service
    first, second = draft_budget(company, "b1"), None
    browser.sign_in("ceo")
    browser.client.post(f"/approvals/{first}", data={"csrf": browser.csrf(), "decision": "commit"})
    d = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "r",
        "a1",
        allocations={company.platform: {"eal": 9_000_000, "tail": 30_000_000}},
    )
    second = s.draft_budget_allocation(
        agent("ceo"),
        company.root,
        "r",
        "a2",
        allocations={company.data: {"eal": 9_000_000, "tail": 30_000_000}},
    )["draft_id"]
    browser.client.post(
        f"/approvals/{d['draft_id']}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    page = browser.client.get("/approvals").text
    assert "This can no longer be committed" in page and "exceeds what is held" in page
    assert f'action="/approvals/{second}"' in page and page.count(">Commit<") == 0
    refused = browser.client.post(
        f"/approvals/{second}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert refused.status_code == 400


def test_a_reported_loss_is_confirmed_in_person(browser, company):
    s, rid = company.service, company.risks["outage"]
    out = s.report_loss_event(
        agent("ceo"),
        "loss",
        company.store.clock.now.date().isoformat(),
        "Six hour outage",
        "seen",
        "l",
        risk_id=rid,
        cost=250_000,
    )
    before = s.get_risk(agent("pat"), rid)["evidence_count"]
    browser.sign_in("pat")
    page = browser.client.get("/approvals").text
    assert "Six hour outage" in page and "250,000" in page and "Regional outage" in page
    assert "Confirm it happened</button>" in page
    # Confirming needs a fresh sign-in too.
    browser.now += web.FRESH_SECONDS + 1
    page = browser.client.get("/approvals").text
    assert "Confirm it happened</button>" not in page and "Sign in again to confirm" in page
    stale = browser.client.post(
        f"/losses/{out['event_id']}", data={"csrf": browser.csrf(), "decision": "confirm"}
    )
    assert stale.status_code == 403 and "location" not in stale.headers and AGAIN in stale.text
    assert s.get_risk(agent("pat"), rid)["evidence_count"] == before
    browser.sign_in("pat", "/login?fresh=1&next=/approvals")
    done = browser.client.post(
        f"/losses/{out['event_id']}", data={"csrf": browser.csrf(), "decision": "confirm"}
    )
    assert "confirmed" in done.headers["location"]
    assert s.get_risk(agent("pat"), rid)["evidence_count"] == before + 2
    entry = [e for e in company.store.entries() if e.type == "loss_decided"][-1]
    assert entry.principal == "pat"


def test_the_web_view_refuses_to_start_without_its_secrets(company, idp):
    for bad in ({"session_secret": "short"}, {"client_id": ""}):
        with pytest.raises(SystemExit):
            create_app(company.service, settings(**bad), verifier(idp))


# --- reading: names, not identifiers, and pictures of the loss ----------------


def test_limits_and_waiting_items_are_named_in_plain_words(browser, company):
    s = company.service
    s.commit_draft(
        browser_person("ceo"),
        s.draft_budget_allocation(
            agent("ceo"),
            company.root,
            "plan",
            "b0",
            limits={"eal": 9_000_000, "tail": 30_000_000},
            allocations={company.platform: {"eal": 1_000, "tail": 2_000}},
        )["draft_id"],
    )
    draft_budget(company, "b1")
    s.report_loss_event(
        agent("pat"),
        kind="loss",
        occurred_on="2026-12-01",
        summary="down",
        rationale="seen",
        idempotency_key="l1",
        risk_id=company.risks["outage"],
        cost=5_000,
    )
    browser.sign_in("ceo")
    home = browser.client.get("/").text
    assert "Budget allocation to commit" in home and "<td>Acme</td>" in home
    assert "Reported loss to confirm: Regional outage" in home and "<td>Platform</td>" in home
    assert "<td>scope_" not in home and "commit draft" not in home
    assert "Expected annual loss" in home and "Tail loss" in home and "<td>eal</td>" not in home
    page = browser.client.get(f"/scope/{company.platform}").text
    assert (
        "Expected annual loss" in page
        and "<td>eal</td>" not in page
        and "<td>tail</td>" not in page
    )


def test_a_budget_draft_is_shown_as_what_changes(browser, company):
    draft_budget(company)
    browser.sign_in("ceo")
    page = browser.client.get("/approvals").text
    assert "<th>Scope</th><th>Limit</th>" in page and "If committed" in page
    assert "not set" in page and "9,000,000" in page and "30,000,000" in page
    # The exact record is still there for whoever wants it.
    assert "The exact record" in page and "&#34;eal&#34;: &#34;9000000&#34;" in page
    company.service.commit_draft(
        browser_person("ceo"),
        company.service.list_my_actions(agent("ceo"))["actions"][0]["draft_id"],
    )
    draft_budget(company, "again")
    assert "9,000,000 (no change)" in browser.client.get("/approvals").text


def test_a_scope_page_draws_the_loss_and_where_it_comes_from(browser, company):
    browser.sign_in("pat")
    page = browser.client.get(f"/scope/{company.platform}")
    assert "Potential loss in a year" in page.text and '<polyline class="curve"' in page.text
    assert "Where the loss comes from" in page.text and 'class="pair"' in page.text
    assert "Inside the company" in page.text and "From outside" in page.text
    # Nothing on the page needs a script or an inline style to draw.
    assert "<script" not in page.text and "style=" not in page.text
    view = company.service.get_scope(agent("pat"), company.platform)
    split = view["by_origin"]
    assert int(split["endogenous"]["eal"]) + int(split["exogenous"]["eal"]) == pytest.approx(
        int(view["eal"]), abs=2
    )


def test_the_loss_distribution_agrees_with_the_measures(company):
    s = company.service
    d = s.get_loss_distribution(agent("pat"), company.platform)
    view = s.get_scope(agent("pat"), company.platform)
    assert d["eal"] == view["eal"] and d["tail"] == view["tail"]
    chances = [p for _, p in d["curve"]]
    assert chances == sorted(chances, reverse=True) and chances[0] == d["chance_of_any_loss"]
    q = {k: int(v) for k, v in d["quantiles"].items()}
    assert q["p50"] <= q["p90"] <= q["tail_starts"] <= q["p99"] and q["tail_starts"] <= int(
        d["tail"]
    )
    with pytest.raises(Exception, match="no such scope"):
        s.get_loss_distribution(agent("pat"), company.data)


def browser_person(who):
    from tests.conftest import person

    return person(who)


def test_a_scope_page_shows_the_longer_horizon_for_intangible_harm(browser, company):
    s = company.service
    s.set_driver(
        person_("rita"),
        {"id": "drv_here", "name": "It exists", "probability": 0.2, "persistent": True},
        "test",
        "here",
    )
    add_risk(
        s,
        "pat",
        company.platform,
        "Unsafe rollout",
        harm_class="life_and_safety",
        origin="exogenous",
        arises_from=None,
        frequency={"low": 0.001, "high": 0.01},
        drivers=[{"driver_id": "drv_here", "frequency_multiplier": 40}],
    )
    browser.sign_in("pat")
    page = browser.client.get(f"/scope/{company.platform}").text
    assert "Over a longer horizon" in page and "10 years" in page
    assert "It exists (stays once present)" in page
    # Something in scope changes over the years, so money is shown over them too.
    assert "Expected loss in that year" in page and "Expected loss in total by then" in page
    browser.sign_in("dee")
    assert "Over a longer horizon" not in browser.client.get(f"/scope/{company.data}").text


def person_(who):
    from tests.conftest import person

    return person(who)


def test_the_loss_curve_is_put_in_words_that_fit_a_rare_loss(browser, company):
    s = company.service
    browser.sign_in("pat")
    usual = browser.client.get(f"/scope/{company.platform}").text
    assert (
        "In half of years the loss stays under" in usual and "One year in ten it exceeds" in usual
    )
    add_risk(
        s,
        "dee",
        company.data,
        "Rare and large",
        frequency={"low": 0.002, "high": 0.008},
        magnitude={"low": 1_000_000, "high": 50_000_000},
    )
    retire = s.propose_risk_change(agent("dee"), company.risks["leak"], "gone", "r", retire=True)
    s.decide_proposal(agent("dee"), retire["proposal_id"], "accept", "ok", "ok")
    browser.sign_in("dee")
    rare = browser.client.get(f"/scope/{company.data}").text
    assert "of years there is no loss at all" in rare and "stays under 0" not in rare


def test_a_risk_has_a_page_of_its_own(browser, company):
    s = company.service
    s.set_driver(
        person_("rita"),
        {"id": "drv_here", "name": "The machine exists", "probability": 0.2, "persistent": True},
        "test",
        "here",
    )
    risk_id = add_risk(
        s,
        "pat",
        company.platform,
        "Forged <b>release</b>",
        description="Devices accept anything signed by the root key.",
        harm_class="integrity",
        origin="exogenous",
        arises_from=None,
        irreversible=True,
        frequency={"low": 0.05, "high": 0.3},
        drivers=[{"driver_id": "drv_here", "requires": True}],
        precursor={
            "description": "A signing request without two approvals",
            "frequency": {"low": 0.2, "high": 1},
        },
        loss_to_others={"low": 50_000_000, "high": 500_000_000},
    )
    out = s.record_control(
        agent("pat"),
        risk_id,
        "plan",
        "c",
        control={
            "name": "New signing scheme",
            "factor": "frequency",
            "reduction": {"low": 0.8, "high": 0.95},
            "planned_for": "2029-06-30",
            "progress": 0.35,
            "milestones": [{"on": "2028-06-30", "share": 0.6}],
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok")
    browser.sign_in("pat")
    scope = browser.client.get(f"/scope/{company.platform}").text
    assert f'href="/risk/{risk_id}"' in scope
    page = browser.client.get(f"/risk/{risk_id}")
    text = page.text
    assert page.status_code == 200 and "Forged &lt;b&gt;release&lt;/b&gt;" in text
    assert "<b>release</b>" not in text and "style=" not in text and "<script" not in text
    for expected in (
        "It could not be undone.",
        "Not priced: a harm to integrity.",
        "Watched for beforehand: A signing request without two approvals",
        "The machine exists",
        "cannot happen without it",
        "New signing scheme",
        "planned for 2029-06-30, 35% done (in steps: 60% by 2028-06-30)",
        "Expected annual loss to people outside the company",
        "Loss to others",
    ):
        assert expected in text, expected
    # A priced risk shows its money and its evidence; someone else's is not shown.
    s.submit_evidence(
        agent("pat"),
        company.risks["outage"],
        "observed",
        "Two outages last year",
        [{"factor": "frequency", "observations": {"events": 2, "years": 1}}],
        "the record",
        "e",
        source={"ref": "incident-log"},
    )
    outage = browser.client.get(f"/risk/{company.risks['outage']}").text
    assert "Tail loss" in outage and "Two outages last year" in outage and "incident-log" in outage
    assert "1 piece(s) of evidence" in outage
    hidden = browser.client.get(f"/risk/{company.risks['leak']}")
    assert hidden.status_code == 404 and "Data leak" not in hidden.text
    assert Browser(company, browser.idp).client.get(f"/risk/{risk_id}").status_code == 303


def test_the_irreversible_row_is_marked_against_its_ten_year_limit(browser, company):
    s = company.service
    add_risk(
        s,
        "pat",
        company.platform,
        "Licence withdrawn for good",
        harm_class="licence_to_operate",
        irreversible=True,
        frequency={"low": 0.004, "high": 0.012},
    )

    def budget(key, ten_year):
        yearly = {"licence_to_operate": 0.05}
        d = s.draft_budget_allocation(
            agent("ceo"),
            company.root,
            "plan",
            key,
            limits={
                "eal": 1e9,
                "tail": 1e10,
                "intangible": yearly,
                "irreversible": {"licence_to_operate": 0.9},
            },
            allocations={
                company.platform: {
                    "eal": 1e8,
                    "tail": 1e9,
                    "intangible": yearly,
                    "irreversible": {"licence_to_operate": ten_year},
                }
            },
        )
        s.commit_draft(person_("ceo"), d["draft_id"])

    browser.sign_in("pat")
    budget("roomy", 0.5)
    page = browser.client.get(f"/scope/{company.platform}").text
    assert "Its ten-year limit" in page and "50.0%" in page
    row = page[page.index("Of which cannot be undone") : page.index("Its ten-year limit")]
    assert "breached" not in row
    # No money figure is over its limit, so the page does not talk about red ones.
    assert "figures in red" not in page
    budget("tight", 0.02)
    page = browser.client.get(f"/scope/{company.platform}").text
    row = page[page.index("Of which cannot be undone") : page.index("Its ten-year limit")]
    assert row.count("breached") == 1 and "2.0%" in page


def test_a_scope_page_says_what_its_children_save_together(browser, company):
    from tests.test_diversification import measured

    measured(company)
    browser.sign_in("ceo")
    page = browser.client.get(f"/scope/{company.root}").text
    assert "taken one by one" in page and "it is headroom this scope holds" in page
    company.service.set_diversification(browser_person("rita"), company.root, 0.5, "test")
    page = browser.client.get(f"/scope/{company.root}").text
    assert "may allocate tail budget on" in page and "as allowed for Acme" in page


def test_a_risk_page_says_what_its_class_contributed(browser, company):
    from tests.conftest import add_risk
    from tests.test_pooling import CLASS, member

    for n in range(3):
        member(company, n, 8, 4)
    rid = add_risk(company.service, "pat", company.platform, "Joined", reference_class=CLASS)
    browser.sign_in("pat")
    page = browser.client.get(f"/risk/{rid}").text
    assert "drew on what its reference class" in page
    assert "frequency from 3 other risks" in page and "3 similar risks" in page
    alone = browser.client.get(f"/risk/{company.risks['outage']}").text
    assert "reference class" not in alone


def test_a_risk_page_names_outside_data_it_drew_on(browser, company):
    from tests.conftest import add_risk
    from tests.test_pooling import CLASS, INDUSTRY, record

    record(company, "frequency", INDUSTRY, relevance=0.5)
    rid = add_risk(company.service, "pat", company.platform, "First", reference_class=CLASS)
    browser.sign_in("pat")
    page = browser.client.get(f"/risk/{rid}").text
    assert "frequency from outside data (https://example.org/study" in page
    assert "counted at 0.5 of its weight" in page and "other risk" not in page
    assert "outside data on its class" in page


def test_a_risk_page_says_when_its_class_has_moved(browser, company):
    from tests.conftest import add_risk
    from tests.test_pooling import CLASS, INDUSTRY, record

    rid = add_risk(company.service, "pat", company.platform, "Early", reference_class=CLASS)
    browser.sign_in("pat")
    assert "has changed since" not in browser.client.get(f"/risk/{rid}").text
    record(company, "frequency", INDUSTRY)
    page = " ".join(browser.client.get(f"/risk/{rid}").text.split())
    assert "Its reference class has changed since its starting estimate was set" in page
    assert "for frequency, 0 other risks then, 0 and outside data now" in page


def test_a_scope_page_shows_risks_that_may_be_counted_twice(browser, company):
    s = company.service
    out = s.propose_risk_change(
        agent("pat"),
        company.risks["outage"],
        "describe",
        "describe",
        changes={
            "description": "The primary cloud region goes down and the service is unavailable."
        },
    )
    s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", "ok:describe")
    add_risk(
        s,
        "pat",
        company.platform,
        "Cloud region outage",
        description="Our main cloud region fails and the service goes down.",
    )
    browser.sign_in("pat")
    text = browser.client.get(f"/scope/{company.platform}").text
    assert "Possibly counted twice" in text and "Cloud region outage" in text
    assert "sharing scope" in text


def test_a_condition_page_shows_each_band_and_the_red_line(browser, company):
    from tests.conftest import person

    s = company.service
    s.set_condition(
        person("rita"),
        {
            "id": "cond_staffing",
            "name": "Operations staffing",
            "scope_id": company.platform,
            "bands": ["normal", "stretched", "critical"],
            "chances": [0.7, 0.2, 0.1],
            "control_odds": {"critical": 0.25},
        },
        "test",
        "cond",
    )
    s.set_indicator(
        person("rita"),
        {
            "id": "ind_vacancy",
            "name": "Vacancy rate",
            "condition_id": "cond_staffing",
            "source_ref": "vacancy",
            "thresholds": [10, 25],
            "cadence_days": 31,
        },
        "test",
        "ind",
    )
    s.record_readings(
        "hr", [{"indicator": "vacancy", "value": 12, "at": company.store.clock.now.isoformat()}]
    )
    out = s.record_control(
        person("pat"),
        company.risks["outage"],
        "failover",
        "ctl",
        control={
            "name": "Failover drill",
            "factor": "frequency",
            "reduction": {"low": 0.4, "high": 0.6},
            "conditions": [{"condition_id": "cond_staffing", "odds": {"stretched": 0.8}}],
        },
    )
    s.decide_proposal(person("pat"), out["proposal_id"], "accept", "ok", "ok")
    browser.sign_in("pat")
    scope = browser.client.get(f"/scope/{company.platform}").text
    assert 'href="/condition/cond_staffing"' in scope and "stretched" in scope
    page = browser.client.get("/condition/cond_staffing")
    assert page.status_code == 200
    for expected in (
        "Measured in <strong>stretched</strong>",
        "Its scope in each band",
        "critical",
        "Controls it weakens",
        "Failover drill",
        "times 0.8 when stretched (its own figure)",
        "times 0.25 when critical.",
    ):
        assert expected in page.text, expected
    assert "<script" not in page.text and "style=" not in page.text


def test_a_catalogue_change_an_agent_drafted_is_committed_in_the_web_view(browser, company):
    s = company.service
    draft = s.draft_catalogue_change(
        agent("pat"),
        "driver",
        {"id": "drv_war", "name": "War in the region", "range": {"low": 0.01, "high": 0.08}},
        "seen in three reports",
        "w1",
    )["draft_id"]
    browser.sign_in("rita")
    page = browser.client.get("/approvals").text
    assert "Catalogue change" in page and "War in the region" in page
    done = browser.client.post(
        f"/approvals/{draft}", data={"csrf": browser.csrf(), "decision": "commit"}
    )
    assert done.status_code in (302, 303)
    assert s.store.read().drivers["drv_war"].estimated_by == "rita"


def test_a_draft_links_to_its_card_on_the_approvals_page(browser, company, monkeypatch):
    monkeypatch.setenv("ALETHEIA_PUBLIC_URL", "https://risk.example.test/")
    draft = draft_budget(company)
    link = f"https://risk.example.test/approvals#draft-{draft}"
    [item] = [
        i
        for i in company.service.list_my_actions(agent("ceo"))["actions"]
        if i.get("draft_id") == draft
    ]
    assert item["link"] == link
    browser.sign_in("ceo")
    assert f'id="draft-{draft}"' in browser.client.get("/approvals").text


# --- the first-run claim (STACK 8) -------------------------------------------------------


def test_the_first_person_with_the_setup_code_sets_aletheia_up(store, idp, capsys, monkeypatch):
    from types import SimpleNamespace

    from aletheia.service import Service

    monkeypatch.delenv("ALETHEIA_SETUP_CODE", raising=False)
    empty = SimpleNamespace(service=Service(store))
    browser = Browser(empty, idp)
    logged = capsys.readouterr().err
    assert "Aletheia is not set up" in logged and "/claim" in logged
    code = logged.rsplit("setup code ", 1)[1].strip()
    browser.sign_in("ceo")
    assert "Enter the setup code" in browser.client.get("/claim").text
    form = {"csrf": browser.csrf(), "company": "Acme", "currency": "eur"}
    wrong = browser.client.post("/claim", data=form | {"code": "not-the-code"})
    assert wrong.status_code == 400 and "not the setup code" in wrong.text
    assert not store.read().scopes
    stale = Browser(empty, idp)
    stale.sign_in("omar", auth_time=int(stale.now) - 3600)
    late = stale.client.post("/claim", data=form | {"csrf": stale.csrf(), "code": code})
    assert late.status_code == 403
    done = browser.client.post("/claim", data=form | {"code": code})
    assert done.status_code == 303 and "owned%20by%20ceo" in done.headers["location"]
    (scope,) = store.read().scopes.values()
    assert scope.owner == "ceo" and scope.name == "Acme"
    again = browser.client.post("/claim", data=form | {"code": code, "company": "Other"})
    assert again.status_code == 400 and "already been set up" in again.text
    assert len(store.read().scopes) == 1
    assert "has been set up" in browser.client.get("/claim").text
    capsys.readouterr()
    Browser(empty, idp)
    assert "not set up" not in capsys.readouterr().err


def test_a_setup_code_can_be_given_and_must_be_long(store, idp, capsys, monkeypatch):
    from types import SimpleNamespace

    from aletheia.service import Service

    empty = SimpleNamespace(service=Service(store))
    monkeypatch.setenv("ALETHEIA_SETUP_CODE", "short")
    with pytest.raises(SystemExit, match="at least 16"):
        Browser(empty, idp)
    monkeypatch.setenv("ALETHEIA_SETUP_CODE", "a-long-enough-setup-code")
    browser = Browser(empty, idp)
    assert "a-long-enough-setup-code" not in capsys.readouterr().err
    browser.sign_in("ceo")
    data = {"csrf": browser.csrf(), "code": "a-long-enough-setup-code", "company": "Acme"}
    assert browser.client.post("/claim", data=data).status_code == 303


def test_a_scope_links_to_what_moves_together(browser, company):
    s = company.service
    for title in ("Lender pulls a line", "Customers default"):
        add_risk(
            s, "pat", company.platform, title, origin="exogenous", arises_from=None,
            drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 8.0}],
        )  # fmt: skip
    browser.sign_in("pat")
    assert (
        f"/scope/{company.platform}/dependence"
        in browser.client.get(f"/scope/{company.platform}").text
    )
    page = browser.client.get(f"/scope/{company.platform}/dependence").text
    view = s.get_dependence(agent("pat"), company.platform)
    for row in (
        "Nothing shared",
        "As specified",
        "With a shared cause nobody named",
        "All together",
    ):
        assert row in page
    assert "Tail (95%)" in page and "Further tail (99%)" in page
    assert "Recession" in page and "Shared causes, by what each adds to the tail" in page
    assert f"{int(view['views']['as_specified']['tail']):,}" in page
    assert "Simulated as independent of everything" in page and "Regional outage" in page
    # Only for who may see the scope.
    browser.sign_in("dee")
    assert browser.client.get(f"/scope/{company.platform}/dependence").status_code in (403, 404)
