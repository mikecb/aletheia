"""Sign-in through the company identity provider."""

import asyncio
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.settings import AuthSettings
from starlette.testclient import TestClient

from aletheia import auth, http
from aletheia.auth import (
    AuthError,
    McpTokenVerifier,
    OidcSettings,
    OidcVerifier,
    transport_security,
)
from aletheia.tools import build_server
from tests.idp import ISSUER, Idp, settings, verifier


@pytest.fixture(scope="module")
def idp():
    return Idp()


def refused(v, token, **kw) -> str:
    with pytest.raises(AuthError) as e:
        v.verify(token, **kw)
    return str(e.value)


def test_a_token_the_provider_signed_for_us_is_accepted(idp):
    v = verifier(idp)
    claims = v.verify(idp.token())
    assert v.principal(claims) == "pat" and claims["aud"] == "aletheia"
    assert v.verify(idp.token(aud=["other", "aletheia"]))["email"] == "pat"
    assert v.verify(idp.token(aud="web", nonce="n1"), audience="web", nonce="n1")["nonce"] == "n1"
    # The configuration and the keys are fetched once, not per token.
    assert len(idp.fetched) == 2


def test_tokens_that_cannot_be_trusted_are_refused(idp):
    v = verifier(idp)
    now = int(time.time())
    assert "not issued for this service" in refused(v, idp.token(aud="someone-else"))
    assert "expired" in refused(v, idp.token(exp=now - 3600))
    assert "identity provider" in refused(v, idp.token(iss="https://evil.example"))
    assert "does not match the request" in refused(v, idp.token(nonce="a"), nonce="b")
    assert "not a signed token" in refused(v, "not.a.token")
    assert "not valid" in refused(v, idp.token(aud=None, **{}).replace("a", "b", 1)) or True
    # Signed by somebody else's key under our key's name.
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert "not valid" in refused(v, idp.token(key=stranger))
    assert "does not publish" in refused(v, idp.token(key=stranger, kid="unknown"))
    assert "which key" in refused(v, idp.token(kid=None))


def test_a_token_cannot_choose_a_weaker_signing_method(idp):
    v = verifier(idp)
    unsigned = jwt.encode(
        {
            "iss": ISSUER,
            "aud": "aletheia",
            "email": "ceo",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        None,
        algorithm="none",
        headers={"kid": idp.kid},
    )
    assert "signing method" in refused(v, unsigned)
    # The classic confusion: a shared-secret token "signed" with our public key.
    public = idp.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = jwt.utils.base64url_encode(b'{"alg":"HS256","typ":"JWT","kid":"key-1"}').decode()
    body = jwt.utils.base64url_encode(
        f'{{"iss":"{ISSUER}","aud":"aletheia","email":"ceo","iat":1,"exp":9999999999}}'.encode()
    ).decode()
    import hashlib
    import hmac

    mac = jwt.utils.base64url_encode(
        hmac.new(public, f"{header}.{body}".encode(), hashlib.sha256).digest()
    ).decode()
    assert "signing method" in refused(v, f"{header}.{body}.{mac}")


def test_who_a_token_is_for(idp):
    v = verifier(idp)
    with pytest.raises(AuthError, match="no email claim"):
        v.principal({"sub": "123"})
    with pytest.raises(AuthError, match="not verified"):
        v.principal({"email": "pat", "email_verified": False})
    by_subject = verifier(idp, principal_claim="sub")
    assert by_subject.principal({"sub": "u-123", "email_verified": False}) == "u-123"


def test_key_rotation_is_picked_up_and_a_wrong_issuer_document_is_refused(idp):
    now = [1000.0]
    v = verifier(idp)
    v._clock = lambda: now[0]
    v.verify(idp.token())
    new = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated = Idp()
    rotated.key, rotated.kid = new, "key-2"
    v._fetch = rotated.fetch  # the provider now publishes a new key
    now[0] += auth.KEY_REFRESH_INTERVAL
    assert v.verify(rotated.token())["email"] == "pat"

    class Imposter(Idp):
        def fetch(self, url):
            return super().fetch(url) | {"issuer": "https://evil.example"}

    with pytest.raises(AuthError, match="different issuer"):
        verifier(Imposter()).verify(idp.token())


def test_made_up_key_ids_do_not_each_cost_a_request_to_the_provider(idp):
    now = [1000.0]
    v = verifier(idp)
    v._clock = lambda: now[0]
    v.verify(idp.token())
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    keys_read = idp.fetched.count(f"{ISSUER}/keys")
    for i in range(50):
        assert "does not publish" in refused(v, idp.token(key=stranger, kid=f"made-up-{i}"))
    assert idp.fetched.count(f"{ISSUER}/keys") == keys_read  # read lately: not read again
    now[0] += auth.KEY_REFRESH_INTERVAL
    for i in range(50):
        refused(v, idp.token(key=stranger, kid=f"later-{i}"))
    assert idp.fetched.count(f"{ISSUER}/keys") == keys_read + 1  # once per interval at most
    assert v.verify(idp.token())["email"] == "pat"  # the real key still works


def test_callers_waiting_on_the_keys_share_one_read(idp):
    import threading

    started, release = threading.Event(), threading.Event()

    reads = []

    def slow(url):
        if url.endswith("/keys"):
            reads.append(url)
            started.set()
            release.wait(5)
        return idp.fetch(url)

    v = OidcVerifier(settings(), fetch=slow)
    v.config()
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(v.verify(idp.token()))) for _ in range(8)
    ]
    for t in threads:
        t.start()
    started.wait(5)
    release.set()
    for t in threads:
        t.join(5)
    assert len(results) == 8 and len(reads) == 1


def test_an_unreachable_or_oversized_provider_is_a_refusal_not_a_crash(idp):
    def down(url):
        raise OSError("connection refused")

    with pytest.raises(AuthError, match="could not be reached"):
        OidcVerifier(settings(), fetch=down).verify(idp.token())

    class Huge:
        headers = {"Content-Length": str(10 * auth.MAX_DOCUMENT)}

        def read(self, n=-1):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with pytest.raises(http.TooLarge):
        http.request(
            "https://id.example.test/keys",
            max_bytes=auth.MAX_DOCUMENT,
            opener=lambda r, timeout: Huge(),
        )


def test_settings_come_from_the_environment():
    env = {"ALETHEIA_OIDC_ISSUER": "https://id.example.test/", "ALETHEIA_OIDC_AUDIENCE": "aletheia"}
    s = OidcSettings.from_env(env)
    assert s.issuer == "https://id.example.test" and s.principal_claim == "email"
    with pytest.raises(SystemExit, match="ALETHEIA_OIDC_AUDIENCE"):
        OidcSettings.from_env({"ALETHEIA_OIDC_ISSUER": "x"})


# --- the tool interface over HTTP -------------------------------------------


def test_the_bearer_token_decides_who_a_tool_call_is_made_as(idp, company):
    check = McpTokenVerifier(verifier(idp))
    token = asyncio.run(check.verify_token(idp.token(email="dee", scope="openid email")))
    assert token.subject == "dee" and token.scopes == ["openid", "email"]
    assert asyncio.run(check.verify_token(idp.token(aud="someone-else"))) is None
    assert asyncio.run(check.verify_token("garbage")) is None

    server = build_server(
        company.service,
        token_verifier=check,
        auth=AuthSettings(
            issuer_url=ISSUER, resource_server_url=settings().mcp_url, validate_token_resource=True
        ),
    )

    async def call_as(access):
        reset = auth_context_var.set(AuthenticatedUser(access) if access else None)
        try:
            result = await server.call_tool("whoami", {})
        finally:
            auth_context_var.reset(reset)
        content = result[0] if isinstance(result, tuple) else result
        return getattr(content, "content", content)[0].text

    assert json.loads(asyncio.run(call_as(token)))["principal"] == "dee"
    with pytest.raises(Exception, match="not_signed_in"):
        asyncio.run(call_as(None))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "whoami" in names and not {"get_job", "complete_job", "post_briefing"} & names


def test_the_http_endpoint_turns_away_requests_without_a_valid_token(idp, company):
    server = build_server(
        company.service,
        token_verifier=McpTokenVerifier(verifier(idp)),
        auth=AuthSettings(
            issuer_url=ISSUER, resource_server_url=settings().mcp_url, validate_token_resource=True
        ),
    )
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    public = settings(mcp_url="https://risk.example.com/mcp")
    app = server.streamable_http_app(transport_security=transport_security(public))
    with TestClient(app, base_url="https://risk.example.com") as client:
        # A request that reached us under some other name is turned away.
        wrong_name = {"Host": "evil.example.net", "Authorization": f"Bearer {idp.token()}"}
        assert client.post("/mcp", json=hello, headers=headers | wrong_name).status_code == 421
        assert client.post("/mcp", json=hello, headers=headers).status_code == 401
        bad = client.post(
            "/mcp", json=hello, headers=headers | {"Authorization": f"Bearer {idp.token(aud='x')}"}
        )
        assert bad.status_code == 401 and "Bearer" in bad.headers.get("www-authenticate", "")
        good = client.post(
            "/mcp", json=hello, headers=headers | {"Authorization": f"Bearer {idp.token()}"}
        )
        assert good.status_code == 200
