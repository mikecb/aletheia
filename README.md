# Aletheia

A risk engine for one company. Every risk is a loss distribution in money over
the next 12 months, owned by one scope, and measured against that scope's risk
budget. Exposure and budgets roll up the organisation; agents are the main way
in.

- [DESIGN.md](DESIGN.md): what it does and why
- [STACK.md](STACK.md): how it is built
- [TOOLS.md](TOOLS.md): the tool interface agents use

## Status

Phase 1 (the core) is built: the scope tree, the register, the append-only
ledger, Bayesian estimates updated by observed evidence, simulation and
roll-up, budgets and their states, what-if, and the first 15 tools.

Not built yet: breaches and escalation, judged evidence and autonomy tiers,
controls, loss events and calibration, platform-run agents, sign-in through
the company identity provider, and the web view. Until the web view exists, a
person commits human-only actions from the command line.

## Run it

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), and PostgreSQL.

```sh
createdb aletheia                      # once
export ALETHEIA_DATABASE_URL=postgresql://localhost/aletheia
uv sync
uv run aletheia init-db
uv run aletheia bootstrap --company "Acme" --owner alice
uv run aletheia grant-role --as alice --to rita --role risk_function
uv run aletheia set-driver --as rita --id drv_recession --name "Recession" \
    --probability 0.15 --rationale "Current outlook"
```

Then connect an agent. The repository's `.mcp.json` lets Claude Code start the
server; say who the agent acts for:

```sh
ALETHEIA_PRINCIPAL=alice claude
```

Ask it what is in your scope, to propose a risk, to record evidence, or to
draft a budget. When it drafts a budget or a new scope, commit it yourself:

```sh
uv run aletheia approvals --as alice
uv run aletheia approve <draft_id> --as alice
```

`uv run aletheia verify` checks the register against a replay of the ledger.

## Develop

```sh
uv run ruff check . && uv run ruff format --check .   # lint and formatting
uv run pytest                                         # tests
```

CI runs both on every pull request, on Python 3.12 and 3.13 against
PostgreSQL 16. Changes reach `main` through a pull request.

## Test

```sh
createdb aletheia_test
ALETHEIA_TEST_DATABASE_URL=postgresql://localhost/aletheia_test uv run pytest
```

On a Debian or Ubuntu machine with PostgreSQL installed as a service,
`scripts/dev-db.sh` starts it and creates both databases with the default
credentials the code and tests expect, so no variables need setting.

Without a test database the Postgres tests are skipped and the rest run in
memory. Set `ALETHEIA_REQUIRE_POSTGRES=1` to make a missing database an error.
