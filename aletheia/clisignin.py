"""Who is at the command line, where a deployment asks (STACK 8).

Locally, `--as` names who is acting, and whoever holds the database's
address is trusted to say so. A deployment that sets ALETHEIA_CLI_SIGN_IN=token
asks for more: every command that takes `--as` (or `--owner`) needs a token
from the company's identity provider naming that person, in ALETHEIA_TOKEN or
kept by `aletheia login`. A token issued to an agent client acts for its
person as an agent, so it can draft and never commit what only a person may.
What the design keeps for a person in person needs a sign-in at the provider
within the last 15 minutes, as in the web view, read from the token's
`auth_time`.

This keeps the command line from being a way round sign-in. It does not stop
someone who holds the database's address from writing to the database
directly: that address stays an administrator's secret."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .auth import AuthError, OidcSettings, OidcVerifier

# As the web view's (web.FRESH_SECONDS).
FRESH_SECONDS = 15 * 60

# Commands that commit what the design keeps for a person, in person (DESIGN
# 8.3): setting up, granting, the catalogue and allowances, approving or
# declining a prepared action, and confirming or rejecting a loss.
IN_PERSON = frozenset(
    {
        "bootstrap",
        "grant-role",
        "grant-feed",
        "set-driver",
        "set-harm-class",
        "set-condition",
        "set-indicator",
        "set-tier-price",
        "set-unmodelled",
        "set-diversification",
        "approve",
        "decline",
        "confirm-loss",
        "reject-loss",
        "eval",  # only with --record, which names a person
    }
)


@dataclass(frozen=True)
class SignedIn:
    who: str
    agent: str | None  # the agent carrying the token, where one is


def required(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether this deployment asks the command line for a token."""
    mode = environ.get("ALETHEIA_CLI_SIGN_IN", "").strip().lower()
    if mode in ("", "as"):
        return False
    if mode == "token":
        return True
    raise SystemExit("ALETHEIA_CLI_SIGN_IN is 'as' (the default) or 'token'")


def default_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "aletheia" / "cli-token.json"


def token(environ: Mapping[str, str] = os.environ, path: Path | None = None) -> str:
    """The token offered: ALETHEIA_TOKEN, else the one `aletheia login` keeps,
    renewed if near its end."""
    from . import agentlogin

    given = environ.get("ALETHEIA_TOKEN", "").strip()
    if given:
        return given
    path = path or default_file()
    if not path.exists():
        raise AuthError(
            "this deployment needs a sign-in on the command line: "
            "run aletheia login, or set ALETHEIA_TOKEN"
        )
    return agentlogin.current(path, environ.get("ALETHEIA_CLI_CLIENT_SECRET") or None)


def check(
    command: str,
    named: list[str],
    offered: str,
    verifier: OidcVerifier,
    clock: Callable[[], float] = time.time,
) -> SignedIn:
    """Who the token is for, which must be everyone `named` by `--as` or
    `--owner`. A command kept for a person in person needs the person's own
    token, signed in at the provider within FRESH_SECONDS."""
    claims, who, agent = verifier.cli_token(offered)
    for name in named:
        if name.strip().lower() != who.strip().lower():
            raise AuthError(f"you are signed in as {who}, not {name}")
    if command in IN_PERSON:
        if agent is not None:
            raise AuthError("an agent may draft this; only a person commits it")
        signed = claims.get("auth_time")
        if not isinstance(signed, int | float) or clock() - signed > FRESH_SECONDS:
            minutes = FRESH_SECONDS // 60
            raise AuthError(
                f"this needs a sign-in from the last {minutes} minutes: run aletheia login again"
            )
    return SignedIn(who=who, agent=agent)


def verifier_from_env(environ: Mapping[str, str] = os.environ) -> OidcVerifier:
    return OidcVerifier(OidcSettings.from_env(environ))
