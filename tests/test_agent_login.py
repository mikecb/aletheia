"""Agents acting for a person: tokens issued to agent clients, and signing in
an agent on a person's own machine by device code (STACK 8)."""

import asyncio
import json
import stat

import pytest

from aletheia import agentlogin
from aletheia.auth import AuthError, McpTokenVerifier, OidcSettings
from aletheia.model import Principal
from aletheia.service import Service
from tests.conftest import FREQ, MAG, person
from tests.idp import ISSUER, Idp, verifier


@pytest.fixture(scope="module")
def idp():
    return Idp()


def laptop(idp, **claims) -> str:
    """What a provider like Pocket ID issues to an agent client by the device
    grant: the person's claims, for that client alone."""
    return idp.token(
        **(
            {"aud": ["claude-laptop"], "azp": "claude-laptop", "sub": "u-dana"}
            | {"email": "dana"}
            | claims
        )
    )


def test_agent_clients_come_from_the_environment():
    env = {
        "ALETHEIA_OIDC_ISSUER": ISSUER,
        "ALETHEIA_OIDC_AUDIENCE": "aletheia",
        "ALETHEIA_OIDC_AGENT_CLIENTS": " claude-laptop, managed ,,",
    }
    assert OidcSettings.from_env(env).agent_clients == ("claude-laptop", "managed")
    assert OidcSettings.from_env(env | {"ALETHEIA_OIDC_AGENT_CLIENTS": ""}).agent_clients == ()


def test_a_token_issued_to_an_agent_client_acts_for_its_person(idp):
    v = verifier(idp, agent_clients=("claude-laptop",))
    _, who, agent = v.agent_token(laptop(idp))
    assert (who, agent) == ("dana", "claude-laptop")
    # The same token is refused where the client is not listed as an agent's.
    with pytest.raises(AuthError, match="not issued for this service"):
        verifier(idp).agent_token(laptop(idp))


def test_an_agent_clients_audience_must_be_the_client_that_asked(idp):
    v = verifier(idp, agent_clients=("claude-laptop",))
    with pytest.raises(AuthError, match="agent client it is for"):
        v.agent_token(laptop(idp, azp="some-other-app"))
    with pytest.raises(AuthError, match="agent client it is for"):
        v.agent_token(laptop(idp, azp=None))


def test_an_agent_clients_own_token_acts_for_nobody(idp):
    v = verifier(idp, agent_clients=("claude-laptop",))
    # Got by client credentials: no person signed in.
    with pytest.raises(AuthError):
        v.agent_token(
            idp.token(
                email=None,
                email_verified=None,
                aud=["claude-laptop"],
                client_id="claude-laptop",
                sub="client-claude-laptop",
            )
        )
    with pytest.raises(AuthError, match="does not act for a person"):
        v.agent_token(laptop(idp, sub="claude-laptop"))
    with pytest.raises(AuthError, match="does not act for a person"):
        v.agent_token(laptop(idp, sub="client-claude-laptop"))


def test_the_act_claim_names_the_agent_where_a_provider_sends_one(idp):
    v = verifier(idp, agent_clients=("claude-laptop",))
    _, who, agent = v.agent_token(laptop(idp, act={"sub": "claude-code-on-dana-mac"}))
    assert (who, agent) == ("dana", "claude-code-on-dana-mac")
    # A token for Aletheia's own audience is read as it always was.
    _, who, agent = v.agent_token(idp.token(email="dana"))
    assert (who, agent) == ("dana", None)
    _, who, agent = v.agent_token(idp.token(email="dana", azp="managed"))
    assert agent == "managed"


def test_the_tool_interface_records_the_agent_on_each_entry(idp, store):
    check = McpTokenVerifier(verifier(idp, agent_clients=("claude-laptop",)))
    access = asyncio.run(check.verify_token(laptop(idp)))
    assert access.subject == "dana" and access.client_id == "claude-laptop"
    assert asyncio.run(check.verify_token(laptop(idp, azp="nope"))) is None

    service = Service(store)
    root = service.bootstrap(person("dana"), "Acme", "dana", {"trials": 500})["scope_id"]
    spec = {
        "scope_id": root,
        "title": "Regional outage",
        "origin": "endogenous",
        "arises_from": "one region",
        "frequency": FREQ,
        "magnitude": MAG,
    }
    by_agent = Principal(id="dana", agent="claude-laptop")
    proposed = service.propose_risk(by_agent, spec, "seen in the logs", "p1")
    service.decide_proposal(person("dana"), proposed["proposal_id"], "accept", "yes", "d1")
    entries = {e.id: e for e in store.entries()}
    (agents_entry,) = (entries[ref] for ref in proposed["ledger_ref"])
    assert (agents_entry.principal, agents_entry.agent) == ("dana", "claude-laptop")
    assert all(e.agent is None for e in entries.values() if e.id != agents_entry.id)


# --- signing in on a laptop ---------------------------------------------------------------


class Provider:
    """The device grant as a provider answers it, scripted."""

    def __init__(self, token_answers: list[tuple[int, dict]], device=True):
        self.token_answers = token_answers
        self.device = device
        self.posts: list[tuple[str, dict]] = []

    def fetch(self, url: str) -> dict:
        assert url == f"{ISSUER}/.well-known/openid-configuration"
        config = {"issuer": ISSUER, "token_endpoint": f"{ISSUER}/token"}
        if self.device:
            config["device_authorization_endpoint"] = f"{ISSUER}/device"
        return config

    def post(self, url: str, fields: dict) -> tuple[int, dict]:
        self.posts.append((url, fields))
        if url.endswith("/device"):
            return 200, {
                "device_code": "dc-1",
                "user_code": "ABCD-EFGH",
                "verification_uri": f"{ISSUER}/device",
                "interval": 2,
                "expires_in": 60,
            }
        return self.token_answers.pop(0)


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def login(provider, clock, secret=None):
    return agentlogin.DeviceLogin(
        ISSUER, "claude-laptop", secret, provider.fetch, provider.post, clock, clock.sleep
    )


def test_device_login_waits_for_approval_and_slows_down_when_asked():
    provider = Provider(
        [
            (400, {"error": "authorization_pending"}),
            (400, {"error": "slow_down"}),
            (200, {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600}),
        ]
    )
    clock = Clock()
    flow = login(provider, clock)
    started = flow.start()
    assert started["user_code"] == "ABCD-EFGH"
    kept = flow.wait(started)
    assert clock.slept == [2, 2, 7]
    assert kept == {
        "issuer": ISSUER,
        "client_id": "claude-laptop",
        "access_token": "at-1",
        "refresh_token": "rt-1",
        "expires_at": clock.now + 3600,
    }
    device, *polls = provider.posts
    assert device[1] == {"client_id": "claude-laptop", "scope": agentlogin.DEFAULT_SCOPE}
    assert all(f["grant_type"] == agentlogin.DEVICE_GRANT for _, f in polls)
    assert all("client_secret" not in f for _, f in provider.posts)  # a public client


def test_device_login_stops_when_declined_or_out_of_time():
    flow = login(Provider([(400, {"error": "access_denied"})]), Clock())
    with pytest.raises(AuthError, match="declined"):
        flow.wait(flow.start())
    flow = login(Provider([(400, {"error": "authorization_pending"})] * 40), Clock())
    with pytest.raises(AuthError, match="ran out"):
        flow.wait(flow.start())
    flow = login(Provider([(400, {"error": "expired_token"})]), Clock())
    with pytest.raises(AuthError, match="ran out"):
        flow.wait(flow.start())
    with pytest.raises(AuthError, match="device_authorization_endpoint"):
        login(Provider([], device=False), Clock()).start()


def test_a_confidential_agent_client_sends_its_secret():
    provider = Provider([(200, {"access_token": "at", "expires_in": 60})])
    flow = login(provider, Clock(), secret="s3")
    flow.wait(flow.start())
    assert all(f["client_secret"] == "s3" for _, f in provider.posts)


def test_the_token_is_kept_for_its_owner_alone_and_renewed_near_its_end(tmp_path):
    path = tmp_path / "aletheia" / "agent-token.json"
    clock = Clock()
    agentlogin.save(
        path,
        {
            "issuer": ISSUER,
            "client_id": "claude-laptop",
            "access_token": "at-1",
            "refresh_token": "rt-1",
            "expires_at": clock.now + 600,
        },
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    provider = Provider([(200, {"access_token": "at-2", "expires_in": 600})])

    def make(issuer, client):
        assert (issuer, client) == (ISSUER, "claude-laptop")
        return login(provider, clock)

    assert agentlogin.current(path, login=make, clock=clock) == "at-1"
    assert provider.posts == []
    clock.now += 560  # within a minute of its end
    assert agentlogin.current(path, login=make, clock=clock) == "at-2"
    ((_, fields),) = provider.posts
    assert fields == {
        "client_id": "claude-laptop",
        "grant_type": "refresh_token",
        "refresh_token": "rt-1",
    }
    kept = json.loads(path.read_text())
    # The provider did not rotate it, so the old refresh token is kept.
    assert kept["access_token"] == "at-2" and kept["refresh_token"] == "rt-1"


def test_a_token_that_cannot_be_renewed_asks_for_a_new_sign_in(tmp_path):
    path = tmp_path / "t.json"
    with pytest.raises(AuthError, match="agent-login"):
        agentlogin.current(path)
    clock = Clock()
    agentlogin.save(
        path,
        {"issuer": ISSUER, "client_id": "c", "access_token": "at", "expires_at": clock.now - 1},
    )
    with pytest.raises(AuthError, match="agent-login"):
        agentlogin.current(path, login=lambda i, c: login(Provider([]), clock), clock=clock)
    refused = Provider([(400, {"error": "invalid_grant"})])
    agentlogin.save(
        path,
        {
            "issuer": ISSUER,
            "client_id": "c",
            "access_token": "at",
            "refresh_token": "rt",
            "expires_at": clock.now - 1,
        },
    )
    with pytest.raises(AuthError, match="agent-login"):
        agentlogin.current(path, login=lambda i, c: login(refused, clock), clock=clock)


def test_agent_token_prints_headers_for_claude_code(tmp_path, capsys):
    from aletheia.cli import main

    path = tmp_path / "t.json"
    agentlogin.save(
        path,
        {"issuer": ISSUER, "client_id": "c", "access_token": "at-9", "expires_at": 9e12},
    )
    main(["agent-token", "--file", str(path), "--headers"])
    assert json.loads(capsys.readouterr().out) == {"Authorization": "Bearer at-9"}
    main(["agent-token", "--file", str(path)])
    assert capsys.readouterr().out.strip() == "at-9"


# --- who an agent's token is for, from the provider's userinfo (STACK 8) --------------

USERINFO = f"{ISSUER}/api/oidc/userinfo"


def asking(idp, answers: dict, asked: list, endpoint=USERINFO):
    """A verifier for `idp` whose configuration names `endpoint`, answering
    userinfo from `answers` by the token's subject."""
    from aletheia.auth import OidcVerifier
    from tests.idp import settings

    def fetch(url):
        doc = idp.fetch(url)
        if url.endswith("/.well-known/openid-configuration") and endpoint:
            doc = doc | {"userinfo_endpoint": endpoint}
        return doc

    def userinfo(url, token):
        assert url == endpoint
        import jwt

        sub = jwt.decode(token, options={"verify_signature": False})["sub"]
        asked.append(sub)
        if isinstance(answers.get(sub), Exception):
            raise answers[sub]
        return answers.get(sub, {"sub": sub})

    return OidcVerifier(
        settings(agent_clients=("claude-laptop",)),
        fetch=idp.fetch if not endpoint else fetch,
        userinfo=userinfo,
    )


def test_a_token_without_email_is_asked_of_userinfo_once(idp):
    asked: list = []
    v = asking(idp, {"u-dana": {"sub": "u-dana", "email": "dana", "email_verified": True}}, asked)
    token = laptop(idp, email=None, email_verified=None)
    for _ in range(2):
        _, who, agent = v.agent_token(token)
        assert (who, agent) == ("dana", "claude-laptop")
    assert asked == ["u-dana"]  # kept until the token expires
    v.agent_token(laptop(idp))  # carries the email: no call
    assert asked == ["u-dana"]


def test_userinfo_must_be_for_the_tokens_own_subject_and_verified(idp):
    from aletheia import http

    asked: list = []
    answers = {
        "u-eve": {"sub": "u-dana", "email": "dana", "email_verified": True},
        "u-unv": {"sub": "u-unv", "email": "dana", "email_verified": False},
        "u-none": {"sub": "u-none"},
        "u-401": http.FetchError("https://id.example.test/api/oidc/userinfo answered 401"),
        "u-bad": ValueError("not json"),
    }
    v = asking(idp, answers, asked)
    cases = {
        "u-eve": "for someone else",
        "u-unv": "not verified",
        "u-none": "no email claim",
        "u-401": "answered 401",
        "u-bad": r"could not be asked \(ValueError\)",
    }
    for sub, why in cases.items():
        with pytest.raises(AuthError, match=why):
            v.agent_token(laptop(idp, email=None, email_verified=None, sub=sub))
    with pytest.raises(AuthError):
        v.agent_token(laptop(idp, email=None, email_verified=None, sub="u-unv"))
    assert asked.count("u-unv") == 2  # a refusal is not kept
    asked.clear()
    with pytest.raises(AuthError, match="does not act for a person"):
        v.agent_token(laptop(idp, email=None, email_verified=None, sub="claude-laptop"))
    assert asked == []


def test_userinfo_endpoint_must_be_published_and_https(idp):
    token = laptop(idp, email=None, email_verified=None)
    for endpoint, why in ((None, "no email claim"), ("http://id.example.test/ui", "not https")):
        with pytest.raises(AuthError, match=why):
            asking(idp, {}, [], endpoint=endpoint).agent_token(token)
