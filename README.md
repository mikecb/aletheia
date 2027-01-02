# Aletheia

A risk engine for one company. Every risk is a loss distribution in money over
the next 12 months, owned by one scope, and measured against that scope's risk
budget. Exposure and budgets roll up the organisation; agents are the main way
in.

- [DESIGN.md](DESIGN.md): what it does and why
- [STACK.md](STACK.md): how it is built
- [TOOLS.md](TOOLS.md): the tool interface agents use

## Status

Phases 1 to 4 are built.

- **Core:** the scope tree, the register, the append-only ledger, Bayesian
  estimates updated by observed evidence, simulation and roll-up, budgets and
  their states, and what-if.
- **Accountability:** breach records, the owner's required response,
  escalation up the tree when deadlines pass, acceptance from the level above
  for a fixed term, and an explanation of why a scope's exposure moved.

- **Agents:** judged evidence with the autonomy tiers (small, sourced
  judgements apply at once; material ones go to the owner), platform agent
  jobs for discovery and update, a runner that drives them with Claude Code,
  and connectors for three domains: cyber and technology; third parties and
  suppliers (the supplier register and sanctions screening; see
  [docs/third-parties.md](docs/third-parties.md)); and operational risk (the
  loss log, key risk indicators, and audit findings; see
  [docs/operational-risk.md](docs/operational-risk.md)).

- **Calibration:** loss events and near misses (confirmed by a person before
  they count), time without a loss counted as evidence, every source of
  estimates scored against what happened, and the weight a source's next
  estimates get set by its record.

- **Decisions:** a decision is recorded with what it does to the register and
  what it is expected to gain; before it is taken the engine shows the added
  risk at every level and the effect on each budget, with the gain weighed
  beside the loss it adds in the same simulated years (never netted, and
  alternatives side by side), and afterwards what actually happened.

- **The driver network:** a driver can be held as a belief updated by evidence,
  and drivers can influence one another, so that one update about the world
  reaches every risk that depends on it. `get_dependence`, and "What moves together" on a scope's page, show how
  much of a scope's tail rests on what is said to move together, and on
  which shared causes (see `docs/driver-network-review.md` for where this came
  from).

- **Conditions inside the company:** a condition such as a team below
  strength has a few bands, and the risks that depend on it say what each
  band multiplies their frequency by. An indicator's readings set the band;
  the engine works out the band at which the scope's budget state would
  change, so the indicator's red line comes from the budget. A condition can
  also weaken the controls linked to it, by one change in their odds of
  working that a control may depart from, so those controls fail together.
  Decisions can hold a condition in a band for a time; losses record the
  bands they happened in; and the links are learned from losses and tests
  in each band, scored, and counted for less when they do not predict.

- **Controls:** a control on a risk has a reduction and a reliability; tests
  of it update the reliability, so a control that stops working raises
  exposure. Risks can be changed or retired by proposal.

44 tools are available.

- **Pooling:** a new risk's starting estimate (how often, how often an
  attempt succeeds, and the typical loss) is drawn toward what the other
  risks in its reference class have actually shown, as hard as they agree
  with one another, and recorded with the prior. The risk function can give
  a class outside industry data, which it pools with from its first risk.
  When a class has moved since a risk's estimate was set, the risk says so,
  and its owner can accept pooling it again.

- **Diversification credit:** a parent's tail budget can be allocated on the
  strength of its children not all having their worst years at once,
  measured from shared drivers and only as far as the risk function allows
  (`aletheia set-diversification`, or an agent's `draft_diversification`
  committed in the web view). None by default.

- **Re-organisation:** scopes can be moved and merged and risks moved between
  them, with budget following the risks and open breaches passing to the new
  owner.

- **Notifications:** people are told when something needs them, through an
  outbox delivered to a webhook, and a briefing agent explains each breach to
  its owner.

- **Three agent runners:** Claude Code (testing), the Claude API, and Claude
  Managed Agents. The last two are untested against the live API.

- **Sign-in and the web view:** the tool interface over HTTP for anyone signed
  in through the company's OpenID Connect provider, and a small web view for
  reading your scopes and committing in person. Until the web view exists, a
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
    --low 0.05 --high 0.3 --rationale "Current outlook"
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

Deadlines only move when the engine is told that time has passed. Run
`uv run aletheia worker` alongside the server (or `uv run aletheia tick` and
`uv run aletheia deliver` from a scheduler) so that breaches are confirmed,
escalated, and reopened on time, and people are told.

The worker also runs a schedule: the readers below on a cadence, and the
monthly calibration. The one shipped with Aletheia
([`aletheia/schedule.toml`](aletheia/schedule.toml)) reads Nomos's findings,
control results and inventory changes every 15 minutes once `ALETHEIA_NOMOS_URL` is set (with
the service client in [Reading Nomos](#reading-nomos)), Horae's readings
every 15 minutes once `ALETHEIA_HORAE_URL` is set ([Reading
Horae](#reading-horae)), CISA's known exploited
vulnerabilities daily for the products in `ALETHEIA_KEV_MATCH`, Pallas's
expected controls, tiers and third parties once `ALETHEIA_PALLAS_URL` is set
([Reading Pallas](#reading-pallas)), Pallas's third parties (or, without
Pallas, the supplier register in `ALETHEIA_SUPPLIERS`) against OFAC's list
daily, and calibrates
every 30 days. A task whose settings are not there is skipped, and nothing
runs until the company is bootstrapped. `worker --schedule PATH` (or
`ALETHEIA_SCHEDULE`) uses your own file instead, and `none` turns it off. A
schedule may run only `ingest`, `calibrate` and `plan-jobs`: nothing that is
done for a person. When each task last ran is kept in the database; one that
failed is tried again within the hour.

Notifications are posted as JSON to a webhook. Set `ALETHEIA_WEBHOOK_URL` for a
default (a Slack incoming-webhook URL works as it is), and optionally
`ALETHEIA_WEBHOOKS` to the path of a JSON file mapping a person to their own
URL. `uv run aletheia notifications --as alice` shows what you have been told.

`uv run aletheia verify` checks the register against a replay of the ledger.

## Sign-in, the HTTP tool interface, and the web view

The commands above use a local connection where you say who the agent acts
for. For a shared deployment, people sign in through your identity provider:

```sh
export ALETHEIA_OIDC_ISSUER=https://your-idp.example.com     # any OpenID Connect provider
export ALETHEIA_OIDC_AUDIENCE=aletheia                       # what agents' tokens are issued for
export ALETHEIA_MCP_URL=https://risk.example.com/mcp         # where the tool interface is published
uv run aletheia serve --http --host 0.0.0.0 --port 8000

export ALETHEIA_OIDC_CLIENT_ID=... ALETHEIA_OIDC_CLIENT_SECRET=...   # the web view's registration
export ALETHEIA_PUBLIC_URL=https://risk.example.com          # redirect URI is <this>/callback
export ALETHEIA_SESSION_SECRET=$(openssl rand -hex 32)
uv run aletheia web --host 0.0.0.0 --port 8080
```

The person is identified by the token's `email` claim (set
`ALETHEIA_OIDC_PRINCIPAL_CLAIM` to use another), which must match the names
used as scope owners. Put both behind TLS. The web view is where budgets, scope
changes, acceptances and reported losses are committed in person; the
`approve` and `confirm-loss` commands remain for local use.

### Connect an agent

A Claude on your own machine reaches the tool interface with a token that
acts for you, without the database or a shell on the server. Register a
client for agents at the provider with the device code grant (in Pocket ID,
a public OIDC client with device code allowed), list it in
`ALETHEIA_OIDC_AGENT_CLIENTS` on the server, and sign in once. Pocket ID
leaves the email out of such tokens; Aletheia then asks the provider's
userinfo endpoint who the token is for (STACK 8):

```sh
uv run aletheia agent-login --issuer https://your-idp.example.com --client claude-laptop
```

It prints a link and a code; open the link, sign in, and approve. The token
is kept in `~/.config/aletheia/agent-token.json`, readable only by you, and
renewed when it nears its end. Point Claude Code at the server with it:

```json
{"mcpServers": {"aletheia": {"type": "http", "url": "https://risk.example.com/mcp",
  "headersHelper": "aletheia agent-token --headers"}}}
```

The agent acts as you, never as your own sign-in: it can propose and draft,
and you still commit in the web view. The ledger records the agent beside
you on each entry it writes. A confidential agent client's secret goes in
`ALETHEIA_AGENT_CLIENT_SECRET`.

Locally, `--as` names who is acting on the command line, and whoever holds
the database's address is trusted to say so. A deployment can ask for more
(STACK 8): register a second device-code client for people's own sign-in,
and set `ALETHEIA_CLI_SIGN_IN=token`, `ALETHEIA_OIDC_CLI_CLIENTS` (the
sign-in clients) and `ALETHEIA_CLI_CLIENT` (the one `aletheia login` uses).
Then every command that takes `--as` or `--owner` needs a token naming that
person: `aletheia login` keeps one in `~/.config/aletheia/cli-token.json`,
or set `ALETHEIA_TOKEN`. A token from `aletheia agent-token` acts as that
agent and can never commit what only a person may. Setting up, granting,
the catalogue and allowances, approving, declining, and confirming or
rejecting a loss need your own token from a sign-in in the last 15 minutes
(the token's `auth_time`), as in the web view. The database's address stays
an administrator's secret: this closes the command line, not the database.

![A scope in breach: limits used, the loss curve, and where the loss comes from](docs/screenshots/03-scope-platform-breached.png)

More screenshots are in [`docs/screenshots`](docs/screenshots).

## Running with Docker

`compose.yaml` runs the web view and the worker from the published image
(`ghcr.io/mikecb/aletheia`, see [Which image runs](#which-image-runs)), with PostgreSQL 16 beside them. The tables are
created or updated on every start. Put the settings in a `.env` file next to
it; `docker compose config` names any that are missing:

```sh
ALETHEIA_DB_PASSWORD=...                       # letters and digits only
ALETHEIA_OIDC_ISSUER=https://id.example.com
ALETHEIA_OIDC_AUDIENCE=aletheia
ALETHEIA_OIDC_CLIENT_ID=... ALETHEIA_OIDC_CLIENT_SECRET=...
ALETHEIA_PUBLIC_URL=https://risk.example.com   # the provider must allow <this>/callback
ALETHEIA_SESSION_SECRET=...                    # openssl rand -hex 32
```

```sh
docker compose up -d                           # the web view on port 8080
docker compose logs server | grep "setup code"    # then sign in at /claim with it
docker compose exec server aletheia grant-role --as alice@example.com --to rita@example.com --role risk_function
```

Until the company exists, the server prints a one-time setup code to its log
(or takes `ALETHEIA_SETUP_CODE`, at least 16 characters). The first person to
sign in at `/claim` with it, within 15 minutes of signing in, names the
company and its currency and owns it; `aletheia bootstrap` still does the
same from a shell.

Owners are named as the provider's `email` claim names them. The tool
interface over HTTP is opt-in: set `ALETHEIA_MCP_URL` and run
`docker compose --profile mcp up -d` (port 8000). `docker compose build`
builds the image from this checkout instead.

The worker's schedule (above) is set with `ALETHEIA_NOMOS_URL`,
`ALETHEIA_HORAE_URL`, `ALETHEIA_PALLAS_URL`, `ALETHEIA_KEV_MATCH` and, only without Pallas,
`ALETHEIA_SUPPLIERS` (a path inside the container: mount the register).

The `agents` service runs the platform agents: every
`ALETHEIA_AGENT_INTERVAL` seconds (900) it runs `plan-jobs`, then
`run-jobs --limit $ALETHEIA_AGENT_JOBS` (3) on `ALETHEIA_AGENT_BACKEND`. The
default, `managed-agents`, runs each job as a session on Claude Managed Agents
under the deployment's own `ANTHROPIC_API_KEY`, capped at 5 USD a job; the
service runs `agents sync` each round, which creates the agents once and
updates them only when a definition changes, and keeps their ids in a volume.
The service answers the agents' tool calls itself, so nothing has to be
reachable from outside. `claude-api` uses the same key and runs the loop here.
`claude-code` signs in with one person's `CLAUDE_CODE_OAUTH_TOKEN` and is for
testing only. Without its credential, jobs stay queued. `ALETHEIA_AGENT_MODEL`
picks the model, and `ALETHEIA_AGENT_WEB_HOSTS` the sites agents may reach (see
[Platform agents](#platform-agents); `*` for any site).

### Which image runs

Every image is built from `main` by `.github/workflows/image.yml`, and carries
signed build provenance and a signed bill of materials.

| Tag | What it is |
| --- | --- |
| `edge` | The newest build of `main` |
| `sha-<commit>` | The build of one commit |
| `latest`, `0.2.0` | A release: the image already built for the tagged commit, not a rebuild |

`compose.yaml` runs `latest` unless `ALETHEIA_IMAGE` is set in `.env`.
`scripts/verified-pull.sh` sets it. It pulls a tag, checks that the image's
provenance says it was built in this repository, by that workflow, from
`main`, and only then pins the image's digest in `.env`:

```sh
scripts/verified-pull.sh --up        # the latest release
scripts/verified-pull.sh edge --up   # follow main
```

It needs `docker` and [`gh`](https://cli.github.com). To check an image by
hand:

```sh
gh attestation verify oci://ghcr.io/mikecb/aletheia@sha256:<digest> \
  --repo mikecb/aletheia \
  --signer-workflow mikecb/aletheia/.github/workflows/image.yml \
  --source-ref refs/heads/main
```

To release, raise `version` in `pyproject.toml` in a pull request, then tag
the merged commit `v<version>` and push the tag. The tag must match the
version and be on `main`, and the image for that commit must verify.

## Losses and calibration

```sh
uv run aletheia report-loss --as alice --kind loss --on 2027-03-02 \
    --risk <risk_id> --cost 250000 --summary "Regional outage, 6 hours"
uv run aletheia losses --as alice --status pending     # reported by agents, awaiting you
uv run aletheia confirm-loss <event_id> --as alice     # --cost N, or --cost-from-tier
uv run aletheia calibrate                              # score sources; the worker runs it monthly
```

A loss an agent reports changes nothing until a person confirms it. A loss
that matches no risk is sent to a discovery agent. `tick` (or the worker)
counts each month without a recorded loss as evidence, so estimates come down
over quiet periods; that is only right if losses are actually being reported.

## Platform agents

Agents are given work as jobs. Signals come in through connectors, the
scheduler turns them (and estimates gone stale) into jobs, and a runner hands
each job to an agent that can only read its job's scope and write what its role
allows.

```sh
# what the outside world or your own systems saw
uv run aletheia ingest kev --match "vendor-a,product-b"      # CISA known exploited vulnerabilities
uv run aletheia ingest suppliers suppliers.csv               # the supplier register, as CSV
uv run aletheia ingest sanctions                            # Pallas's third parties against OFAC's list
uv run aletheia ingest sanctions --suppliers suppliers.csv  # or a CSV register, without Pallas
uv run aletheia ingest losses losses.csv                     # the internal loss-event log
uv run aletheia ingest kris kris.csv                         # key risk indicators at amber or red
uv run aletheia ingest findings findings.csv                 # audit and control-test findings
uv run aletheia ingest file incidents.jsonl --source tickets  # one JSON object per line: id, title, body...
uv run aletheia ingest feed --url URL --feed NAME --source SRC  # a publisher's feed, by cursor (below)

uv run aletheia plan-jobs                    # queue update and discovery jobs
uv run aletheia run-jobs --limit 2           # run them with Claude Code, under your Claude login
uv run aletheia jobs --as rita               # what each agent did (risk function or audit)
```

For production, `run-jobs --backend claude-api` drives jobs through the Claude
API from this process, and `--backend managed-agents` runs them as sessions on
Claude Managed Agents (run `uv run aletheia agents sync` once first, and after
changing an agent definition). Both need an Anthropic API credential in the
environment, and neither has yet been run against the live API.

Discovery and update agents can reach any site, since they follow signals to
pages wherever those are; calibration has no web unless you give it some, and
briefing has none. A page an agent fetches is a way out for anything it has
read, so you can narrow this for every role:
`ALETHEIA_AGENT_WEB_HOSTS=nvd.nist.gov,cisa.gov` (each covers its subdomains),
`none` for no web, or `*` for any site for every role. Re-run `agents sync`
after changing it.

By default `run-jobs` uses the `claude` command on this machine and whatever account it is
signed in to. That is for testing only: it spends that account's usage and is
one person's identity, not a production one. An agent's small, sourced
judgements are applied directly; anything material appears in the owner's
`list_my_actions` to accept, amend, or reject.

### Reading Nomos

Nomos publishes its catalog of systems, findings, control results and inventory changes as feeds. Aletheia reads
them as a service client of the identity provider: register a client for it
(in Pocket ID, an OIDC client with a secret), give its id and secret to
Aletheia as `ALETHEIA_NOMOS_CLIENT_ID` and `ALETHEIA_NOMOS_CLIENT_SECRET`
beside `ALETHEIA_OIDC_ISSUER`, and list the client in Nomos's
`NOMOS_FEED_READERS` as `<client id>=catalog,findings,control-results,inventory-changes,readings`. Set
`ALETHEIA_NOMOS_URL` and the worker reads all four every 15 minutes; by hand, each
run reads the snapshot the first time and the changes after the last cursor
after that:

```sh
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed findings --kind findings --client-env ALETHEIA_NOMOS --scope <scope id>
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed control-results --kind control-results --client-env ALETHEIA_NOMOS
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed inventory-changes --kind inventory-changes --client-env ALETHEIA_NOMOS
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed catalog --kind catalog --client-env ALETHEIA_NOMOS
```

The catalog gives the systems the company runs, by Nomos's system id, with
each one's name, owner and criticality tier. A risk names the systems it
bears on, and a control the systems it protects, as `systems` (Nomos ids,
listed by `list_systems`); a system is never a scope. Only a system in the
catalog can be named, and one Nomos retires stays on what names it, shown
as retired.

An inventory change becomes a signal (kind `inventory`) for the discovery
and update agents: a system confirmed or retired, its owner, attributes,
composition or operator evidence changed. Nomos also publishes every device
or resource that joins or leaves a system (`asset.added`, `asset.removed`);
those are read only when asked, since each signal costs an agent a look:
`--types 'system.*,asset.*'`, or `ALETHEIA_NOMOS_CHANGE_TYPES` for the
worker. The members a system already had when confirmed are never signals.

A finding becomes a signal when it is raised and again at each change of
state, like a findings export. A control result becomes tests of the
controls that name it: give a control `outside_ref: "nomos:CC-ENC-01.2"`
(that sub-control on every system) or `"nomos:sys_01JE6Z3K8Q/CC-ENC-01.2"`
(on one system) with `record_control`, and each week after it ends counts
one test per system, failed if it deviated at any point that week. Results
no control names are counted in the output as `unmatched` and otherwise
left alone. Without the client variables, `--token-env` (by default
`ALETHEIA_FEED_TOKEN`) holds a static bearer token instead.

### Reading Pallas

Pallas publishes the controls it expects of each Nomos system as its
`expected-controls` feed (Pallas FEEDS 2, served in the family's line as its
schema 2). Aletheia keeps each as an obligation: the sub-control's
statement, its owner, the frameworks behind it and any exception. Register a
client for Aletheia at the identity provider, give it to Aletheia as
`ALETHEIA_PALLAS_CLIENT_ID` and `ALETHEIA_PALLAS_CLIENT_SECRET`, grant it
`reader:expected-controls` in Pallas, and set `ALETHEIA_PALLAS_URL`; the
worker then reads it every 15 minutes. By hand:

```sh
uv run aletheia ingest feed --url https://pallas.example.internal --source pallas \
    --feed expected-controls --kind expected-controls --client-env ALETHEIA_PALLAS
```

A control says which obligations it meets with `record_control`
(`meets: [{system, sub_control}]`); Nomos's results for that system and
sub-control are then counted as its tests, as `outside_ref` does, which
stays for anything else. `list_obligations` shows each obligation's state.
An obligation no control in place meets is an action (`meet_obligations`)
for the owners of the scopes whose risks name its system, or for the risk
function where none does. One that Pallas says is excepted, or that Nomos
shows deviating (`deviates`) or missing (`unbound`), becomes a signal of
kind `obligation`, once for each time it reaches that state. Nothing creates
a risk or a control by itself.

The same client reads Pallas's `criticality-tiers` (what each tier means,
daily) and `third-parties` (the register, every 15 minutes); grant it
`reader:criticality-tiers` and `reader:third-parties`. `list_systems` shows
each system's tier with its meaning and the third parties it depends on; a
system with none recorded shows `null`, which is unknown, not "no
suppliers". `ingest sanctions` without `--suppliers` screens the register's
legal names against OFAC's list (the worker's `sanctions-register` task,
daily), and a match names the systems that depend on the party. The CSV
register (`--suppliers`, `ALETHEIA_SUPPLIERS`) is for a deployment with no
Pallas.

### The risk feed

Aletheia publishes one feed, `risk`, in the family's line (FEED-CONVENTION
v0.3) at `/feeds/v1/risk/snapshot` and `/feeds/v1/risk/changes` on the web
view. It holds a record per Nomos system (how many active risks name it,
their scopes, its 12-month exposure as a band, and whether a breach is open)
and one per obligation (whether a control in place meets it, and the band the
system would be in if those controls failed). Where Pallas's third-party
register is read it also holds a record per third party in use (kind
`third_party`, keyed by Pallas's identifier): how many active risks reach
it, by naming it, through a system that depends on it or through a
subsidiary, with the scopes, band and open breach as for a system. That is
what rides on the third party and the systems it serves, not a share of
blame. A band is the system's
expected loss as a share of the expected-loss budgets of the scopes whose
risks name it: low under a tenth, medium under a half, high under the whole,
severe beyond.

A reader signs in as a service client of the identity provider, and the
risk function grants it, in person:

```sh
uv run aletheia grant-feed --as rita@example.com --client pallas-reader --feed risk
uv run aletheia grant-feed --as rita@example.com --client pallas-reader --feed risk-figures
```

`risk-figures` adds the money figures (expected loss, the 95% expected
shortfall, what a failed control would add), which are the company's own
view of its losses; without it they are left out. `--revoke` takes a grant
away. The worker works the feed out from the register every 15 minutes
(task `risk-feed`, or `aletheia publish-feeds` by hand) and publishes a line
only where a record changed; nothing is worked out until a reader is
granted the feed. Only the current view is held, so a snapshot `as_of` a
date before the last change is refused.

A second feed, `agent-work`, says what Aletheia's platform agents did: one
record per job (role, state, backend, model, a digest of what it was told,
tokens, cost) and one per change a job made or proposed, with what became
of it. It holds no free text and names no one (STACK.md section 7), and is
granted the same way, with `--feed agent-work`.

### Reading Horae

Horae, the eventing and anomaly engine, publishes a `readings` feed per site:
open anomalies, anomalies opened in the last day, and each objective's
standing and remaining allowance (its `docs/feeds.md` lists them). Register
a client for Aletheia at the identity provider as for Nomos, give it to
Aletheia as `ALETHEIA_HORAE_CLIENT_ID` and `ALETHEIA_HORAE_CLIENT_SECRET`,
grant it in Horae with `HORAE_FEED_READERS=<client id>=readings,anomalies` (or in
Horae's access file, for a site other than its default), and set
`ALETHEIA_HORAE_URL`. The worker then reads it every 15 minutes as source
`horae`; by hand:

```sh
uv run aletheia ingest feed --url https://horae.example.internal --source horae \
    --feed readings --client-env ALETHEIA_HORAE
```

A reading changes nothing until its indicator is registered as measuring a
condition, with Horae's identifier as its source reference:

```sh
uv run aletheia set-indicator --as you@example.com --id home-anomalies \
    --name "Open anomalies at home" --condition <condition id> \
    --source-ref horae:default:anomalies.open --thresholds 1,5 \
    --rationale "..."
```

Readings of indicators not registered are counted as `unregistered`, and
kept as offers: `aletheia offered-indicators --as you@example.com` (or the
`list_offered_indicators` tool) lists each, with what it counts, its last
value, and its low and high over 90 days, to register from. A reading from a
feed holds while the feed is read, since a publisher writes a line only when
a value changes.

Nomos publishes a `readings` feed too (its FEEDS 6a): open, high, backlog and
waived findings, the share of expected controls it cannot see, and
inventory changes, for the estate (`nomos:all:…`), each tier
(`nomos:tier_1:…`) and each system (`nomos:sys_…:…`). Grant Aletheia's Nomos
client `readings` as well; the worker reads it with its other Nomos feeds
(task `nomos-readings`). For a scope with several systems, one indicator can combine their readings:
give `--source-ref` several identifiers, comma-separated, and `--combine sum`
(or `max`). Its value is worked out once each has been read.
Once an indicator counting findings or anomalies is
registered, the signals for the records it counts say so, and the update
agent does not weigh them again (DESIGN 10.9).

Horae's `anomalies` feed is read on the same schedule, with the same client
(grant it `readings,anomalies`): each anomaly becomes a signal when it opens
and again when it closes, naming the Nomos system and host it was seen on
where Horae knows them, for the update agent to weigh. By hand, `--kind
anomalies`, with `--min-score 6` to keep only the larger departures and
`--ignore 'sensor.sp500*,*charge*'` to drop anomalies whose entity, entity
name or series matches a pattern. Each anomaly read is a signal an agent
looks at, so on a busy site set the worker's `ALETHEIA_HORAE_MIN_SCORE` and
`ALETHEIA_HORAE_IGNORE` to the same effect; unset, every anomaly is read. To read a second Horae site, add a task to your own
schedule with that site's client and another `--source`.

### The longer horizon

Risks whose danger builds over years are also reported over 1, 5 and 10 years
(`get_horizon`, and on a scope's page): the chance of each intangible harm
beside what the yearly limit allows, and the money loss in each of those
years. A driver can stay once present (`set-driver --persistent`), or tend
to last without being permanent (`--stays 0.6`, or a range: `--stays
0.4:0.8`), and its
chance can change by year (`--later 6:0.08`, or an arrival curve as a survey
publishes it: `--within 5:0.08 --within 10:0.4`). Worked examples are in
[`docs/ai-risk-test.md`](docs/ai-risk-test.md) and
[`docs/quantum-risk-test.md`](docs/quantum-risk-test.md).

The harm classes an intangible risk may be in are the risk function's to
define: three to start with, and others with `set-harm-class` (for example a
class for loss of freedom, marked `--irreversible`).

### Evaluating an agent

```sh
uv run aletheia eval --list                  # the scenarios, and what each expects
uv run aletheia eval                         # run the update agent on all of them
uv run aletheia eval --role discovery        # or discovery, calibration, briefing
uv run aletheia eval --scenario 04-quiet-period --repeat 5
uv run aletheia eval --instructions draft.md # try other instructions without editing the agent
```

Each scenario is a small company and some signals with a known right answer.
A run hands the job to a real agent (Claude Code by default, under your login)
and scores what it wrote: how far each estimate moved, whether it was sourced,
whether data went in as data. The summary prints; the full record, with every
piece of evidence and the agent's own report, goes to `.aletheia/evals/`. It
uses its own database, `aletheia_eval`, which it erases between runs.

A new scenario can be drafted from a proposal a person rejected
(`aletheia eval-draft`, one call to a model that a person starts) and counts
once a person has read and confirmed it (`aletheia eval-confirm`). See
"Cases for every role" in STACK.md.

With `ALETHEIA_EVAL_BAR` set (such as 0.8), an agent's judged evidence
applies at once only while its role's result meets the bar on the model the
agents run; otherwise the owner decides. A person in the risk function
records a result where it counts:

```sh
uv run aletheia eval --repeat 3 --backend claude-api --model claude-opus-5-5 --record --as rita
```

A run made on another machine is recorded from its `results.json`, without
running it again:

```sh
uv run aletheia eval --record-from results.json --model claude-opus-5-5 --as rita
```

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
