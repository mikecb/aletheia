"""The command line, where a deployment asks for a token (STACK 8)."""

import time

import pytest

from aletheia import cli, clisignin
from aletheia.auth import AuthError, OidcSettings
from aletheia.service import Service
from aletheia.store import MemoryStore
from tests.conftest import Clock
from tests.idp import ISSUER, Idp, verifier


@pytest.fixture(scope="module")
def idp():
    return Idp()


def v(idp):
    return verifier(idp, agent_clients=("claude-laptop",), cli_clients=("aletheia-cli",))


def own(idp, ago=60, **claims) -> str:
    """What `aletheia login` gets: the person's claims, for the sign-in client."""
    base = {"aud": ["aletheia-cli"], "azp": "aletheia-cli", "sub": "u-pat", "email": "pat"}
    return idp.token(**(base | {"auth_time": int(time.time() - ago)} | claims))


def laptop(idp, **claims) -> str:
    base = {"aud": ["claude-laptop"], "azp": "claude-laptop", "sub": "u-pat", "email": "pat"}
    return idp.token(**(base | claims))


def test_the_mode_comes_from_the_environment():
    assert not clisignin.required({})
    assert not clisignin.required({"ALETHEIA_CLI_SIGN_IN": "as"})
    assert clisignin.required({"ALETHEIA_CLI_SIGN_IN": " Token "})
    with pytest.raises(SystemExit):
        clisignin.required({"ALETHEIA_CLI_SIGN_IN": "yes"})
    env = {"ALETHEIA_OIDC_ISSUER": ISSUER, "ALETHEIA_OIDC_AUDIENCE": "aletheia"}
    s = OidcSettings.from_env(env | {"ALETHEIA_OIDC_CLI_CLIENTS": "aletheia-cli, ,x"})
    assert s.cli_clients == ("aletheia-cli", "x")


def test_the_token_must_name_who_the_command_names(idp):
    signed = clisignin.check("losses", ["pat"], own(idp), v(idp))
    assert signed == clisignin.SignedIn(who="pat", agent=None)
    assert clisignin.check("losses", ["PAT"], own(idp), v(idp)).who == "pat"
    with pytest.raises(AuthError, match="signed in as pat, not omar"):
        clisignin.check("losses", ["pat", "omar"], own(idp), v(idp))
    made_out_to_aletheia = own(idp, aud="aletheia", azp="web")
    assert clisignin.check("losses", ["pat"], made_out_to_aletheia, v(idp)).who == "pat"


def test_only_a_listed_sign_in_client_may_hold_a_persons_token(idp):
    with pytest.raises(AuthError, match="not issued for this service"):
        clisignin.check("losses", ["pat"], own(idp, aud=["other"], azp="other"), v(idp))
    with pytest.raises(AuthError, match="sign-in client it is for"):
        clisignin.check("losses", ["pat"], own(idp, azp="other"), v(idp))
    with pytest.raises(AuthError, match="does not act for a person"):
        clisignin.check("losses", ["pat"], own(idp, sub="aletheia-cli"), v(idp))


def test_an_agents_token_acts_as_its_agent_and_never_in_person(idp):
    signed = clisignin.check("losses", ["pat"], laptop(idp), v(idp))
    assert signed == clisignin.SignedIn(who="pat", agent="claude-laptop")
    with pytest.raises(AuthError, match="only a person commits it"):
        clisignin.check("approve", ["pat"], laptop(idp, auth_time=int(time.time())), v(idp))


def test_in_person_commands_need_a_recent_sign_in(idp):
    assert clisignin.check("grant-role", ["pat"], own(idp, ago=60), v(idp)).agent is None
    with pytest.raises(AuthError, match="last 15 minutes"):
        clisignin.check("grant-role", ["pat"], own(idp, ago=16 * 60), v(idp))
    with pytest.raises(AuthError, match="last 15 minutes"):
        clisignin.check("grant-role", ["pat"], own(idp, auth_time=None), v(idp))
    assert clisignin.check("losses", ["pat"], own(idp, ago=3600), v(idp)).who == "pat"


def test_the_command_line_asks_for_the_token_only_where_the_deployment_does(
    idp, monkeypatch, tmp_path, capsys
):
    store = MemoryStore(Clock())
    service = Service(store)
    monkeypatch.setattr(cli, "_service", lambda: (service, store))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ALETHEIA_TOKEN", raising=False)
    monkeypatch.setattr(clisignin, "verifier_from_env", lambda: v(idp))
    monkeypatch.setenv("ALETHEIA_CLI_SIGN_IN", "token")
    boot = ["bootstrap", "--company", "Acme", "--owner", "pat"]
    with pytest.raises(SystemExit, match="run aletheia login"):
        cli.main(boot)
    monkeypatch.setenv("ALETHEIA_TOKEN", own(idp, sub="u-omar", email="omar"))
    with pytest.raises(SystemExit, match="signed in as omar, not pat"):
        cli.main(boot)
    monkeypatch.setenv("ALETHEIA_TOKEN", own(idp))
    cli.main(boot)
    monkeypatch.setenv("ALETHEIA_TOKEN", laptop(idp))
    grant = ["grant-role", "--as", "pat", "--to", "omar", "--role", "audit"]
    with pytest.raises(SystemExit, match="only a person commits it"):
        cli.main(grant)
    cli.main(["notifications", "--as", "pat"])  # not kept for a person: an agent may
    # Without the setting, --as is trusted as before.
    monkeypatch.delenv("ALETHEIA_CLI_SIGN_IN")
    monkeypatch.delenv("ALETHEIA_TOKEN")
    capsys.readouterr()
    cli.main(grant)
    assert "omar" in capsys.readouterr().out
