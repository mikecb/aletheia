"""Company sign-in through OpenID Connect (STACK 8).

Aletheia trusts one identity provider. `OidcVerifier` checks a token that
provider signed and says who it is for. The MCP server uses it for the bearer
tokens agents carry; the web view uses it for the ID token a person gets when
they sign in themselves."""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

import jwt

# Signed with the provider's private key. Never "none", and never a shared
# secret, which would let anyone holding the public key forge a token.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")


class AuthError(Exception):
    """A token that cannot be trusted. The message is safe to show."""


def fetch_json(url: str, timeout: float = 10) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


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
        )


class OidcVerifier:
    def __init__(
        self,
        settings: OidcSettings,
        fetch: Callable[[str], dict] = fetch_json,
        leeway: float = 30,
    ):
        self.settings, self._fetch, self._leeway = settings, fetch, leeway
        self._config: dict | None = None
        self._keys: dict[str, jwt.PyJWK] = {}

    def config(self) -> dict:
        """The provider's published configuration."""
        if self._config is None:
            doc = self._fetch(f"{self.settings.issuer}/.well-known/openid-configuration")
            if str(doc.get("issuer", "")).rstrip("/") != self.settings.issuer:
                raise AuthError("the identity provider's configuration names a different issuer")
            self._config = doc
        return self._config

    def _load_keys(self) -> None:
        keys = self._fetch(self.config()["jwks_uri"]).get("keys", [])
        self._keys = {
            k["kid"]: jwt.PyJWK.from_dict(k)
            for k in keys
            if k.get("kid") and k.get("use", "sig") == "sig"
        }

    def _key(self, kid: str | None) -> jwt.PyJWK:
        if not kid:
            raise AuthError("the token does not say which key signed it")
        if kid not in self._keys:
            self._load_keys()  # the provider may have rotated its keys
        if kid not in self._keys:
            raise AuthError(
                "the token was signed with a key the identity provider does not publish"
            )
        return self._keys[kid]

    def verify(self, token: str, audience: str | None = None, nonce: str | None = None) -> dict:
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
        from mcp.server.auth.provider import AccessToken

        try:
            claims = self._verifier.verify(token)
            subject = self._verifier.principal(claims)
        except AuthError:
            return None
        scope = claims.get("scope") or claims.get("scp") or ""
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp") or claims.get("client_id") or "unknown"),
            scopes=scope.split() if isinstance(scope, str) else list(scope),
            expires_at=int(claims["exp"]),
            resource=self._verifier.settings.mcp_url,
            subject=subject,
            claims=claims,
        )
