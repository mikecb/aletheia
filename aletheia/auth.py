"""Company sign-in through OpenID Connect (STACK 8).

Aletheia trusts one identity provider. `OidcVerifier` checks a token that
provider signed and says who it is for. The MCP server uses it for the bearer
tokens agents carry; the web view uses it for the ID token a person gets when
they sign in themselves."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import jwt

from . import http

# Signed with the provider's private key. Never "none", and never a shared
# secret, which would let anyone holding the public key forge a token.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")


class AuthError(Exception):
    """A token that cannot be trusted. The message is safe to show."""


# A provider's configuration and keys are a few kilobytes.
MAX_DOCUMENT = 256 * 1024
# How long an unknown key waits before the provider's keys are read again. A
# provider rotates its keys rarely and publishes a new one before signing
# with it; anyone can make up a key id.
KEY_REFRESH_INTERVAL = 60.0
# The most answers from the provider's userinfo endpoint kept at once, each
# until its token expires (STACK 8).
USERINFO_CACHE = 1024


def fetch_json(url: str, timeout: float = 10) -> dict:
    body = http.request(
        url,
        headers={"Accept": "application/json"},
        timeout=timeout,
        max_bytes=MAX_DOCUMENT,
        retries=1,
        backoff=0.5,
    )
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} did not return a JSON object")
    return doc


def fetch_userinfo(url: str, token: str, timeout: float = 10) -> dict:
    """GET the provider's userinfo endpoint (OpenID Connect Core 5.3) with an
    access token as the bearer, and read the JSON object answered."""
    body = http.request(
        url,
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        timeout=timeout,
        max_bytes=MAX_DOCUMENT,
        retries=0,
    )
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise AuthError("the identity provider's answer is not a JSON object")
    return doc


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    # Who tokens for the tool interface must be issued for.
    audience: str
    # The web view's own registration with the provider.
    client_id: str = ""
    client_secret: str = ""
    # Which claim names the person. It must match the names used as scope owners.
    principal_claim: str = "email"
    public_url: str = "http://localhost:8080"
    mcp_url: str = "http://localhost:8000/mcp"
    session_secret: str = ""
    # Clients registered at the provider for agents (STACK 8). A token issued
    # to one of them, for a person, is that client acting for that person:
    # never the person's own sign-in.
    agent_clients: tuple[str, ...] = ()
    # Clients registered for a person's own sign-in on the command line
    # (`aletheia login`, STACK 8). A token issued to one is that person's.
    cli_clients: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, environ=os.environ) -> OidcSettings:
        def need(name: str) -> str:
            value = environ.get(name)
            if not value:
                raise SystemExit(f"{name} is not set; sign-in needs it")
            return value

        return cls(
            issuer=need("ALETHEIA_OIDC_ISSUER").rstrip("/"),
            audience=need("ALETHEIA_OIDC_AUDIENCE"),
            client_id=environ.get("ALETHEIA_OIDC_CLIENT_ID", ""),
            client_secret=environ.get("ALETHEIA_OIDC_CLIENT_SECRET", ""),
            principal_claim=environ.get("ALETHEIA_OIDC_PRINCIPAL_CLAIM", "email"),
            public_url=environ.get("ALETHEIA_PUBLIC_URL", "http://localhost:8080").rstrip("/"),
            mcp_url=environ.get("ALETHEIA_MCP_URL", "http://localhost:8000/mcp"),
            session_secret=environ.get("ALETHEIA_SESSION_SECRET", ""),
            agent_clients=tuple(
                c.strip()
                for c in environ.get("ALETHEIA_OIDC_AGENT_CLIENTS", "").split(",")
                if c.strip()
            ),
            cli_clients=tuple(
                c.strip()
                for c in environ.get("ALETHEIA_OIDC_CLI_CLIENTS", "").split(",")
                if c.strip()
            ),
        )


class OidcVerifier:
    def __init__(
        self,
        settings: OidcSettings,
        fetch: Callable[[str], dict] = fetch_json,
        leeway: float = 30,
        refresh_interval: float = KEY_REFRESH_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        userinfo: Callable[[str, str], dict] = fetch_userinfo,
        wall: Callable[[], float] = time.time,
    ):
        self.settings, self._fetch, self._leeway = settings, fetch, leeway
        self._refresh_interval, self._clock = refresh_interval, clock
        self._userinfo, self._wall = userinfo, wall
        # Who an access token without the principal claim is for, as the
        # userinfo endpoint said: by a hash of the token (never the token),
        # with the token's expiry.
        self._who: dict[str, tuple[float, str]] = {}
        self._who_lock = threading.Lock()
        self._config: dict | None = None
        self._keys: dict[str, jwt.PyJWK] = {}
        self._keys_read_at: float | None = None
        # One reader of the provider at a time: callers that arrive while the
        # keys are being read wait for that read rather than starting another.
        self._lock = threading.Lock()

    def config(self) -> dict:
        """The provider's published configuration."""
        if self._config is None:
            with self._lock:
                if self._config is None:
                    self._config = self._read_config()
        return self._config

    def _read_config(self) -> dict:
        try:
            doc = self._fetch(f"{self.settings.issuer}/.well-known/openid-configuration")
        except (OSError, ValueError):
            raise AuthError("the identity provider could not be reached") from None
        if str(doc.get("issuer", "")).rstrip("/") != self.settings.issuer:
            raise AuthError("the identity provider's configuration names a different issuer")
        if not isinstance(doc.get("jwks_uri"), str):
            raise AuthError("the identity provider's configuration names no keys")
        return doc

    def _load_keys(self) -> None:
        """Read the provider's keys. Called with the lock held."""
        if self._config is None:
            self._config = self._read_config()
        self._keys_read_at = self._clock()
        try:
            keys = self._fetch(self._config["jwks_uri"]).get("keys", [])
        except (OSError, ValueError, AttributeError):
            raise AuthError("the identity provider's keys could not be read") from None
        loaded = {}
        for k in keys if isinstance(keys, list) else []:
            if not isinstance(k, dict) or not k.get("kid") or k.get("use", "sig") != "sig":
                continue
            try:
                loaded[k["kid"]] = jwt.PyJWK.from_dict(k)
            except jwt.PyJWTError:
                continue  # a key of a kind this service does not verify with
        self._keys = loaded

    def _key(self, kid: str | None) -> jwt.PyJWK:
        if not kid or not isinstance(kid, str):
            raise AuthError("the token does not say which key signed it")
        if kid not in self._keys:
            with self._lock:
                # The provider may have rotated its keys. Read them again only
                # if no one has lately: a key id costs nothing to make up, and
                # each one must not cost a request to the provider.
                fresh = self._keys_read_at is not None and (
                    self._clock() - self._keys_read_at < self._refresh_interval
                )
                if kid not in self._keys and not fresh:
                    self._load_keys()
        if kid not in self._keys:
            raise AuthError(
                "the token was signed with a key the identity provider does not publish"
            )
        return self._keys[kid]

    def verify(
        self, token: str, audience: str | list[str] | None = None, nonce: str | None = None
    ) -> dict:
        """The claims of a token this provider signed for us, or AuthError."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("that is not a signed token") from None
        if header.get("alg") not in ALGORITHMS:
            raise AuthError("the token uses a signing method that is not accepted")
        key = self._key(header.get("kid"))
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[header["alg"]],
                audience=audience or self.settings.audience,
                issuer=[self.settings.issuer, self.settings.issuer + "/"],
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("the token has expired") from None
        except jwt.InvalidAudienceError:
            raise AuthError("the token was not issued for this service") from None
        except jwt.InvalidIssuerError:
            raise AuthError("the token was not issued by the company's identity provider") from None
        except jwt.PyJWTError:
            raise AuthError("the token is not valid") from None
        if nonce is not None and claims.get("nonce") != nonce:
            raise AuthError("the sign-in response does not match the request")
        return claims

    def feed_reader(self, token: str) -> str:
        """The service client a bearer token on a feed endpoint is for
        (DESIGN 10.8). A service's token, got by the client-credentials
        grant, is issued for the client that asked for it, as Pocket ID does:
        it is accepted when signed, in date, naming that client as its
        audience and as itself, and carrying no person. What the client may
        read is what the risk function granted it."""
        try:
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError:
            raise AuthError("that is not a signed token") from None
        client = unverified.get("client_id") or unverified.get("azp")
        if not isinstance(client, str) or not client.strip():
            raise AuthError("the token names no client")
        claims = self.verify(token, audience=client)
        if (claims.get("client_id") or claims.get("azp")) != client or claims.get("sub") not in (
            client,
            f"client-{client}",
        ):
            raise AuthError("the token is not a service client's own")
        if claims.get("email_verified") or claims.get("act"):
            raise AuthError("the token is not a service client's own")
        return client

    def agent_token(self, token: str) -> tuple[dict, str, str | None]:
        """The claims of a token on the tool interface, the person it acts
        for, and the agent carrying it (STACK 8).

        A token is accepted when it is issued for ALETHEIA_OIDC_AUDIENCE, as
        always, or for one of ALETHEIA_OIDC_AGENT_CLIENTS and to that same
        client: a provider that puts the asking client in `aud`, as Pocket ID
        does, issues an agent client's tokens for that client alone. Either
        way the token must name a person; a client's own token, got with no
        person signed in, is refused. The agent is the `act` claim's subject
        where the provider sends one (RFC 8693), and otherwise the client the
        token was issued to. A provider that leaves the principal claim out
        of its access tokens, as Pocket ID does, is asked by its userinfo
        endpoint (STACK 8). Only standard claims and endpoints are used, so
        any OpenID Connect provider will do."""
        agents = list(self.settings.agent_clients)
        claims = self.verify(token, audience=[self.settings.audience, *agents])
        client = claims.get("azp") or claims.get("client_id")
        client = client.strip() if isinstance(client, str) and client.strip() else None
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.settings.audience not in audiences:
            # Accepted only for an agent client: it must be the one asking.
            if client is None or client not in agents or client not in audiences:
                raise AuthError("the token was not issued to the agent client it is for")
        if client is not None and claims.get("sub") in (client, f"client-{client}"):
            raise AuthError("a client's own token does not act for a person")
        who = self._person(token, claims)
        act = claims.get("act")
        actor = act.get("sub") if isinstance(act, dict) else None
        agent = actor.strip() if isinstance(actor, str) and actor.strip() else client
        return claims, who, agent

    def cli_token(self, token: str) -> tuple[dict, str, str | None]:
        """The claims of a token given to the command line, the person it is
        for, and the agent carrying it, if one is (STACK 8).

        A token issued to an agent client, or carrying `act`, is read as on
        the tool interface: an agent acting for its person. Any other must
        be the person's own: issued for ALETHEIA_OIDC_AUDIENCE, or for one of
        ALETHEIA_OIDC_CLI_CLIENTS and to that same client, as `aletheia login`
        gets one. A client's own token is refused either way."""
        agents, clis = list(self.settings.agent_clients), list(self.settings.cli_clients)
        claims = self.verify(token, audience=[self.settings.audience, *agents, *clis])
        client = claims.get("azp") or claims.get("client_id")
        client = client.strip() if isinstance(client, str) and client.strip() else None
        if claims.get("act") or client in agents:
            return self.agent_token(token)
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.settings.audience not in audiences:
            if client is None or client not in clis or client not in audiences:
                raise AuthError("the token was not issued to the sign-in client it is for")
        if client is not None and claims.get("sub") in (client, f"client-{client}"):
            raise AuthError("a client's own token does not act for a person")
        who = self._person(token, claims)
        if who.startswith("client:"):
            raise AuthError("a person's token cannot name a service client")
        return claims, who, None

    def _person(self, token: str, claims: dict) -> str:
        """Who a verified access token is for: by its own principal claim
        where it carries one, else by the provider's userinfo endpoint,
        asked with the token, whose `sub` must be the token's."""
        claim = self.settings.principal_claim
        own = claims.get(claim)
        if isinstance(own, str) and own.strip():
            return self.principal(claims)
        key = hashlib.sha256(token.encode()).hexdigest()
        now = self._wall()
        with self._who_lock:
            held = self._who.get(key)
        if held is not None and held[0] > now:
            return held[1]
        sub = claims.get("sub")
        endpoint = str(self.config().get("userinfo_endpoint") or "")
        if not isinstance(sub, str) or not sub or not endpoint:
            raise AuthError(f"the token has no {claim} claim to say who it is for")
        if not endpoint.startswith("https://") and not endpoint.startswith("http://localhost"):
            raise AuthError("the identity provider's userinfo endpoint is not https")
        try:
            info = self._userinfo(endpoint, token)
        except AuthError:
            raise
        except Exception as e:  # noqa: BLE001 - any failure refuses, naming only its kind
            detail = str(e) if isinstance(e, http.FetchError) else type(e).__name__
            raise AuthError(
                f"the identity provider's userinfo endpoint could not be asked ({detail})"
            ) from None
        if info.get("sub") != sub:
            raise AuthError("the identity provider's userinfo is for someone else")
        who = self.principal({claim: info.get(claim), "email_verified": info.get("email_verified")})
        exp = claims.get("exp")
        until = float(exp) if isinstance(exp, int | float) else now
        with self._who_lock:
            for k in [k for k, (t, _) in self._who.items() if t <= now]:
                del self._who[k]
            while len(self._who) >= USERINFO_CACHE:
                del self._who[next(iter(self._who))]
            self._who[key] = (until, who)
        return who

    def principal(self, claims: dict) -> str:
        """Who the token is for, by the configured claim."""
        claim = self.settings.principal_claim
        who = claims.get(claim)
        if not isinstance(who, str) or not who.strip():
            raise AuthError(f"the token has no {claim} claim to say who it is for")
        if claim == "email" and claims.get("email_verified") is False:
            raise AuthError("the identity provider has not verified that email address")
        return who.strip()


def transport_security(settings: OidcSettings):
    """Which Host headers the tool interface answers to: the public address
    it is published at, and this machine. Anything else is turned away, which
    stops a web page from reaching it through a name of its own."""
    from urllib.parse import urlparse

    from mcp.server.transport_security import TransportSecuritySettings

    public = urlparse(settings.mcp_url)
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    if public.hostname and public.hostname not in ("127.0.0.1", "localhost", "::1"):
        hosts += [public.netloc, f"{public.hostname}:*"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[
            f"{public.scheme}://{public.netloc}",
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
        ],
    )


class McpTokenVerifier:
    """Checks the bearer token on a tool-interface request."""

    def __init__(self, verifier: OidcVerifier):
        self._verifier = verifier

    async def verify_token(self, token: str):
        import anyio
        from mcp.server.auth.provider import AccessToken

        try:
            # Checking may read the provider's keys; that waits off the event
            # loop, so other requests are not held up behind it.
            claims, subject, agent = await anyio.to_thread.run_sync(
                self._verifier.agent_token, token
            )
        except AuthError:
            return None
        scope = claims.get("scope") or claims.get("scp") or ""
        return AccessToken(
            token=token,
            # The agent carrying the token, recorded with each entry it writes.
            client_id=agent or "unknown",
            scopes=scope.split() if isinstance(scope, str) else list(scope),
            expires_at=int(claims["exp"]),
            resource=self._verifier.settings.mcp_url,
            subject=subject,
            claims=claims,
        )


# --- Aletheia as a client of other services ------------------------------------------

# A service token is used until this long before it expires.
TOKEN_MARGIN = 60.0


def post_form(url: str, fields: dict) -> dict:
    """A form posted to the provider's token endpoint, and its JSON answer."""
    import urllib.parse

    body = http.request(
        url,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        timeout=10,
        max_bytes=MAX_DOCUMENT,
        # Asking for a token twice is harmless, unlike trading a sign-in code.
        retries=1,
        backoff=0.5,
    )
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise ValueError("the token endpoint did not return a JSON object")
    return doc


class ClientToken:
    """A token for one of Aletheia's own service clients at the identity
    provider, for reading another service (a sibling's feeds). It is asked
    for with the client-credentials grant, the secret sent in the form
    (client_secret_post), at the token endpoint the provider's configuration
    names, and kept until TOKEN_MARGIN before it expires. Neither the secret
    nor the token is ever put in a message."""

    def __init__(
        self,
        issuer: str,
        client_id: str,
        client_secret: str,
        fetch: Callable[[str], dict] = fetch_json,
        post: Callable[[str, dict], dict] = post_form,
        clock: Callable[[], float] = time.time,
    ):
        self._discovery = OidcVerifier(
            OidcSettings(issuer=issuer.rstrip("/"), audience=client_id), fetch=fetch
        )
        self.client_id, self._secret = client_id, client_secret
        self._post, self._clock = post, clock
        self._token: str | None = None
        self._until = 0.0
        self._lock = threading.Lock()

    def token(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._until:
                self._token, self._until = self._ask()
            return self._token

    def _ask(self) -> tuple[str, float]:
        endpoint = self._discovery.config().get("token_endpoint")
        if not isinstance(endpoint, str) or not endpoint:
            raise AuthError("the identity provider's configuration names no token endpoint")
        try:
            answer = self._post(
                endpoint,
                {
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self._secret,
                },
            )
        except (OSError, ValueError) as e:
            # The helper's messages name the address and status, never the form.
            raise AuthError(
                f"the identity provider gave no token for client {self.client_id}: {e}"
            ) from None
        token = answer.get("access_token")
        if not isinstance(token, str) or not token:
            raise AuthError(f"the identity provider gave no token for client {self.client_id}")
        now = self._clock()
        try:
            expires = float(jwt.decode(token, options={"verify_signature": False})["exp"])
        except (jwt.PyJWTError, KeyError, TypeError, ValueError):
            lasts = answer.get("expires_in")
            ok = isinstance(lasts, (int, float)) and not isinstance(lasts, bool)
            expires = now + float(lasts) if ok else now
        # A token with no stated end is used once and asked for again.
        return token, expires - TOKEN_MARGIN


_clients: dict[tuple[str, str], ClientToken] = {}
_clients_lock = threading.Lock()


def client_token(issuer: str, client_id: str, client_secret: str) -> str:
    """A token for this client, reused within the process until it is due
    to be renewed."""
    with _clients_lock:
        client = _clients.get((issuer, client_id))
        if client is None or client._secret != client_secret:
            client = _clients[(issuer, client_id)] = ClientToken(issuer, client_id, client_secret)
    return client.token()
