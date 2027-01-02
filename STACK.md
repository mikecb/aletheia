# Aletheia — Stack

Status: draft v0.7 · 2026-12-07 · companion to [DESIGN.md](DESIGN.md) and
[TOOLS.md](TOOLS.md)

## 1. Decisions

| Area | Choice |
|---|---|
| Language | Python |
| Datastore | PostgreSQL only: ledger, derived state, trial vectors, job queue |
| Simulation | Vectorised NumPy over shared trials |
| Inference | Closed-form (conjugate) updates first; a sampler added later for pooling |
| Tool interface | MCP server, task-level tools (see TOOLS.md) |
| Agent runtime | Pluggable. Claude Code with a developer login for testing; Claude API and Claude Managed Agents paths for production |
| Authentication | Company SSO through OAuth |
| Human UI | Small server-rendered web view: read-only pages plus approvals |

## 2. Shape of the system

One Python codebase, deployed as two processes sharing one Postgres database:

- **server**: the MCP endpoint, the web view, and the authority check in front
  of both.
- **worker**: simulation, roll-up, budget state evaluation, escalation clocks,
  connector syncs, and the dispatch of platform agents.

```
aletheia/
  ledger/        append-only store, replay, as-of reads
  register/      scopes, risks, drivers, controls, apportionment
  inference/     priors, conjugate updates, evidence chain
  simulation/    trials, roll-up, measures, contributions, what-if
  budget/        limits, allocation invariant, states, re-org
  escalation/    breaches, responses, deadlines, acceptance
  calibration/   loss events, scoring, source weights
  authority/     principals, scopes, tiers, policy
  tools/         MCP tool definitions (thin; call the modules above)
  agents/        runner interface, backends, agent definitions
  web/           read-only views and approval pages
  connectors/    directory/HR, incidents, change records, outside signals
```

These begin as single modules (`aletheia/inference.py` and so on) and become
packages as they grow. The business rules sit behind one class, `Service` in
`service.py`, which is the only thing `tools.py` and the command line call.
Since 2026-12-11 (issue 77) it is made of one part per concern, each a mixin
in its own `*svc.py` module: `adminsvc` (people-only administration and the
eval bar), `readsvc` (orientation and exposure), `conditionsvc`,
`proposalsvc` (proposals and evidence), `humansvc` (human-only actions),
`breachsvc` (breaches, attribution, what-if), `signalsvc` (signals, feeds and
jobs), `calibrationsvc` (losses, calibration, re-pooling), `decisionsvc`,
`driversvc` (the driver network), `controlsvc` and `notifysvc` (notifications
and integrity). What they share, the constants, helpers, authority checks
and the one way a change is written, is in `svcbase.py`. A new operation goes
in the part for its concern; a part never writes except through
`ServiceBase`.

`tools/` and `web/` contain no business rules. Everything they can do is a call
into a module that enforces authority and writes to the ledger, so the two
front doors cannot drift apart.

## 3. Language and libraries

Python, current stable release. The choices below are defaults and can change
without touching the design.

| Need | Library |
|---|---|
| Arrays and simulation | NumPy |
| Distributions and fitting | SciPy |
| Schemas for tools, ledger entries, agent results | Pydantic |
| MCP server | the official MCP Python SDK (2.x), stdio first, Streamable HTTP with OAuth later |
| Web view | a small ASGI app with server-rendered templates; no client framework |
| Postgres access | psycopg, with plain SQL migrations |
| Background jobs | a Postgres-backed queue (`SELECT ... FOR UPDATE SKIP LOCKED`) |
| Claude access | the official `anthropic` SDK |
| Tests | pytest, with property-based tests (Hypothesis) for the invariants |

## 4. Storage

Everything lives in PostgreSQL.

**Ledger.** One append-only table of entries. Each has an id, a type, a JSON
payload validated against a versioned schema, the principal and agent that
wrote it, `recorded_at`, and `effective_at`. The application role has no
`UPDATE` or `DELETE` privilege on it, and a trigger rejects both. Entries
reference what they supersede; nothing is edited in place.

**Derived state.** The current register is a projection of the ledger, updated
in the same transaction as the entry that changes it. It can be dropped and
rebuilt by replay, which is also how as-of queries for past dates are
answered. In phase 1 the projection is a single JSON document, read whole on
each call and written under a lock that allows one writer at a time. That is
simple and exactly consistent, and it will not scale past a few thousand risks;
splitting it into per-entity tables is a storage change behind the same
interface.

**Trial vectors.** Each risk's per-trial event counts and losses are stored as
a compressed binary column, keyed by a hash of everything that determines them
(the risk's current beliefs, its drivers, the seed, the trial count). A risk
whose inputs have not changed is never re-simulated, and nothing needs
invalidating. At the default 10,000 trials this is about 120 KB per risk before
compression. Scope totals are summed on demand.

**Jobs.** Simulation runs, escalation timers, connector syncs, and agent
dispatches are rows in a queue table. No separate broker.

## 5. Simulation

- **Trials.** 10,000 by default. Tail loss at 95% then averages 500 trials,
  which is stable enough for budget comparison; the confirmation window in
  DESIGN 6.3 absorbs the rest. The count is a single company-wide setting.
- **Seeds.** Each driver and each risk draws from its own random stream,
  derived from a master seed and its id. Adding or changing one risk does not
  shift the draws of any other, so a change in a scope's exposure is always
  attributable to the thing that changed.
- **Order.** Drivers first, then each risk conditional on its drivers, then
  apportionment to scopes.
  Since 2026-12-11 the order within a year is worked out from what depends
  on what (`exposure.World` for drivers and conditions, `Trials.risk` and
  `raise_order` for risks): a driver after the drivers that influence it and
  the controls that move it, a control's yearly draw after the conditions
  that weaken it, a condition after the drivers it follows, a risk after the
  risks that raise it. Writes that would make a circle are refused
  (`exposure.circle`, `exposure.raise_circle`), and the simulation raises an
  error on one all the same, so it cannot fail to return. The same code
  draws the 12-month view and each year of the horizon.
- **Shared draws.** Whether a control works in a year is one draw keyed by
  the control (`simulation.control_works`), used for its own risk and for any
  driver it moves, so both happen or fail in the same trials. When in a year
  a risk's first event falls is one draw keyed by that risk
  (`simulation.raise_factor`), shared by everything it raises.
- **Cache keys.** A risk's key carries everything upstream of it: the
  controls that move a driver it depends on (`exposure.reach`), what its
  conditions follow, and the keys of the risks that raise it, for each year
  so far over the horizon.
- **Incremental roll-up.** When a risk changes, only its vector is recomputed.
  A driver change re-simulates only the risks linked to it.
- **Draws.** Rates, vulnerabilities, and event counts are drawn through
  inverse distribution functions of fixed random numbers, so lowering a risk's
  frequency never adds an event in any trial. What-if comparisons are therefore
  free of sampling noise.
- **Contributions.** A risk's contribution to a scope's tail is its mean loss
  over that scope's worst 5% of trials, computed from the stored vectors.
- **What-if.** The same code path, run against a copy of the affected vectors
  and never written back.
- **A decision's gain.** Drawn on its own stream, keyed by the decision's
  id, from its calibrated range: log-normal where the range is all positive,
  normal where it reaches zero or below. The loss a decision adds to a scope
  is the difference between the scope's vectors with and without it, trial
  by trial; since unchanged risks keep their draws, that difference is the
  decision's alone. The two are compared in the same trials (the chance the
  gain falls short of the added loss, the added loss per unit of gain) and
  never summed. The gain is taken as independent of the losses.

## 6. Inference

Closed-form updates cover the observed evidence that matters first. Each is an
exact calculation, takes microseconds, and replays identically.

| Factor | Model | Observed evidence |
|---|---|---|
| Event frequency | Poisson rate with a Gamma prior | event counts over an exposure period, including zero events as time passes |
| Vulnerability; control effectiveness | probability with a Beta prior | successes and failures: attempts resisted, tests passed |
| Loss magnitude | lognormal with fixed spread and a Normal prior on its centre | observed costs |

The magnitude model learns the typical size of a loss from observed costs but
keeps the spread the estimator gave. Learning the spread as well gives a
predictive distribution with no finite mean, which would make expected annual
loss meaningless; a model that learns both safely is left for the sampler.

**Drivers.** A driver is a condition that is either present or absent in a
simulated year, with a probability set by the risk function. A risk linked to
it has its frequency multiplied when the driver is present.

**From a range to a prior.** An estimator's calibrated range (low, most likely,
high, confidence) is fitted to the matching prior family. The fit is recorded,
including how much data the prior is "worth", so its weight against later
evidence is explicit.

**Judged evidence.** A judgement is given in one of two forms, and both sit in
the same chain as observed evidence.

- *Equivalent observations*: "this is worth about as much as seeing two more
  events in a year". It goes through the same conjugate update, counted at the
  judgement's weight.
- *A likelihood ratio at a threshold*: "this information is three times as
  probable if the true rate is at least two a year as if it is lower". Bayes'
  rule gives the posterior's mean and variance exactly; the belief is then
  refitted to the factor's own family with that mean and variance, so later
  evidence still updates it in closed form.

  All of a factor's judgements are taken together and refitted once. Counts
  are applied first, in closed form; the judgements then multiply the belief
  by one step function, the product of their ratios above each threshold,
  whose exact mean and variance are sums over the steps. Refitting after each
  judgement would lose a little every time: judgements that cancel would leave
  the belief narrower than they found it, and many of them would make it
  certain. Taken together, the order evidence arrives in changes nothing.

A judgement's weight is the caller's stated confidence times its source's
calibration weight (DESIGN 9). The weight is fixed when the judgement is
recorded, so replaying the chain never depends on a later calibration run.

**Pooling.** A reference class is a Gamma–Poisson hierarchy: each member's
yearly rate is drawn from a Gamma population with mean `m` and shape `a`, and
each member contributes its observed events over its observed years. The
population is integrated over a fixed grid of `m` (log-uniform over a wide
band around the members' pooled rate) and `a` (log-uniform from 0.2 to 50),
with each member's count negative binomial once its rate is integrated out.
The prediction for a new member is the mixture of Gammas over the grid,
projected to the single Gamma that matches its mean and mean log rate (the
closest Gamma to it). Matching the variance instead would let the widest,
least likely populations decide how much the class is worth.

Vulnerability is the same with a Beta-binomial: members' attempts and
losses, a population Beta with mean (on an evenly spaced log-odds grid) and
concentration (log-uniform from 0.5 to 200), projected to the closest Beta
(matching the mean log of the chance and of its complement). Magnitude pools
the typical loss, the centre of the log costs: each member's mean log cost
is Normal about the population centre with variance the population's spread
plus its own spread of single losses over its number of costs; the centre
and spread are integrated over a grid, and the mixture is projected to the
Normal with its mean and variance.

The class's belief and the estimator's are added as bodies of evidence:
Gamma shape as events and rate as years, Beta a and b as losses and
resisted attempts, and for magnitude the two Normals by precision. A class is used for a factor with at least three
other members of the same shape with data on it (for frequency, observed
for half a year or more). The result is
recorded with the prior, so replay never depends on the class as it is now.
A grid over two parameters is exact enough, deterministic, and takes
milliseconds; a general sampler (NumPyro) is needed only for models with
more parameters, such as pooling magnitude's spread of single losses as
well as its centre.

**Outside data.** A class's outside data enters the likelihood for the
population's centre alone, raised to the power of its relevance (a power
prior): a count of events over firm-years as Poisson about `m` times the
firm-years; losses among attempts as binomial about the population's mean
chance; the median and 90th percentile of many losses as a Normal for the
centre of log costs, about the log median with variance the spread implied
by the 90th percentile over the number of losses. That spread also bounds
how far firms' typical losses differ, since it includes it. How much members
differ is otherwise left to the members, or with none, to the hyperprior,
so a class with outside data and no members pulls only weakly. A class with
outside data is used from its first risk; members it has are added.

**Re-pooling.** The record kept with a pooled prior holds the estimator's
stated belief and what the class held (members, their totals, outside data).
A risk's class has moved when pooling the stated belief now would give a
different record; for an unpooled factor the stated belief is the prior
itself. Re-pooling, once its owner accepts, replaces the moved factors'
priors with the stated belief pooled afresh, and the estimate is replayed
from them.

**Matching classes.** A class's key is its name, lowercased and with
spacing normalised; a merge records aliases from the merged keys to the one
kept, flattened so that every alias leads straight to a live class, and the
key a risk pools by is its name's alias where it has one. Suggestions score a
draft risk against each class's text (its name, its aliases, and the titles
and descriptions of the risks naming it) by the cosine of their word
vectors, after dropping common words and trimming common endings, with each
word weighted by log(1 + classes / classes using it) so that words every
class uses count for little. A class is offered to a new risk at 0.3 and
listed on request at half that.

**Replay.** An estimate is a pure function of its starting prior and its
ordered evidence. Withdrawing evidence means replaying without it.

## 7. Agent runtime

Platform agents (discovery, update, calibration, briefing) are defined once and
can be run by any of three backends.

**Agent definitions** are version-controlled files: the role, the instructions,
the tools it may call, and its autonomy tier. They do not mention a backend.

**Runner interface.** The worker hands a runner a job (agent definition, job
id, bounded context) and gets back a completion record. All of an agent's
effects happen through Aletheia's own tools under a service identity tied to
that job, so the three backends differ only in who runs the model loop.

| Backend | Who runs the loop | Use |
|---|---|---|
| **Claude Code** | Claude Code, run headless on a developer's machine or a test box, signed in with that person's Claude login, connected to Aletheia's MCP server | Testing and early development. No API keys or hosted infrastructure to set up. |
| **Claude API** | Aletheia's worker, using the Anthropic SDK's tool loop against the Messages API | Production where risk data and the MCP endpoint must stay inside the company network. |
| **Claude Managed Agents** | Anthropic hosts the loop and a sandbox; agents are stored, versioned configs; schedules are built in; the agent reaches Aletheia through MCP | Production where hosted operation is acceptable. |

All three backends are built. Only the Claude Code backend's seam has been
exercised end to end (with a scripted stand-in for the agent); **the two
production backends have not been run against the live API.** They are written
from the SDK documentation and tested against stand-ins that check what is
sent and what is done with each kind of reply.

Both production backends run Aletheia's tools in the worker process, under the
job's identity. The register is never exposed on the network for them and no
credential for it leaves the worker.

- **Claude API** (`run-jobs --backend claude-api`): the worker asks the model,
  runs the tools it calls, and returns the results until it stops. Web search
  and fetch are Anthropic-hosted tools, held to the sites the deployment names
  (below). A policy refusal falls back to another model inside the same call.
- **Managed Agents** (`run-jobs --backend managed-agents`, after `aletheia
  agents sync`): each role is an agent on the platform whose Aletheia tools are
  custom tools; a job is a session, and the worker stays connected to answer
  those tool calls. The platform's own tools are off except web search and
  fetch. Each session has a spending cap (5 USD by default) and its agent
  pinned by version; agent ids are kept in `.aletheia/managed-agents.json`.
  The sandbox runs none of Aletheia's tools. Each role's session runs in an
  environment whose network is what that role may reach (below), since
  limited networking also holds the hosted web tools to it; roles that may
  reach the same sites share one.

**Each role has the web its work needs.** An agent reads text that others
wrote, and a page it fetches is a request whose address it chose, so every
site it can reach is a way out for what it has read. A role whose work
crosses the whole web says `web: open` in its definition: discovery and
update, which follow signals to the pages they link to, wherever those are,
and look for corroboration. They have any site by default. Calibration works
from the register's own record and has no web by default; briefing asks for
none. `ALETHEIA_AGENT_WEB_HOSTS` overrides the defaults for every role:
comma-separated hostnames (each covering its subdomains) hold all roles to
those sites, `*` opens the web to all, and `none` closes it. Each backend
applies it: as the hosted tools' `allowed_domains`, as the Managed Agents
environment's `allowed_hosts`, and as `WebFetch(domain:…)` rules for Claude
Code. A role without the web is told so.

The Claude Code backend: it starts `claude` in
headless mode with only Aletheia's MCP server attached, offers the agent only
the tools its role may use, and records a job as failed if the agent stops
without completing it.

**Jobs.** A job names a role, a scope, a question, and the risks and signals in
its context. The scheduler queues jobs for new signals and for estimates that
have had nothing new for 90 days. The agent's identity is tied to the job: it
can read only that scope and beneath, and every entry it writes carries the
job's id.

**Connectors** turn something outside the register into signals and decide
nothing about what they mean. For cyber and technology: CISA's Known
Exploited Vulnerabilities catalogue, filtered to the technology the company
runs. For third parties and suppliers: the supplier register exported as CSV,
each supplier a signal identified by its row so that a changed row is read
again, and the register screened against OFAC's sanctions list by name and
alias with legal form set aside (see
[docs/third-parties.md](docs/third-parties.md)). For operational risk: the internal loss-event
log (each event read once, by its id), key risk indicators (only those at
amber or red), and audit and control-test findings (read again when their
status changes); see [docs/operational-risk.md](docs/operational-risk.md).
For anything else: a file of JSON lines for
incidents, change records, and whatever has no connector of its own.

**Feeds** (2026-12-07). `aletheia ingest feed` follows a publisher's feed in
the family's convention: the snapshot first, then the changes after the last
cursor, recorded in the ledger with what it covers. `--kind` says what the
records are: `readings` (the default, as before), `findings` or
`control-results`. The kind is given, not guessed: dispatching on the feed's
name would tie Aletheia to one publisher's names, and on the record's shape
would fail on an empty snapshot. Findings and control results are Nomos's
record shapes (Nomos FEEDS 4 and 5); another publisher of the same kinds
would get its own parser.

- **Pages** (2026-12-11, issue #75). Changes come a page at a time
  (FEED-CONVENTION v0.3): the reader records each page with the cursor
  its trailer names and asks again while `more` is true, all in one run.
  A changes response with no trailer, from a publisher older than v0.3,
  is read as the whole of it. `tests/feedcheck.py` is a copy of the
  family's conformance kit, run against the reader.
- **Cursors.** A feed of readings keeps its cursor by `--source`, as it
  always has. The other kinds keep theirs by source and feed, since one
  publisher serves several feeds and Nomos's cursors run through all of
  them: a cursor from `findings` handed to `control-results` would skip
  results.
- **Findings** become the signals a findings export makes, through the same
  parser: one per finding and state (`<id>:<state>`), so a finding is read
  when raised and again at each change of state, and a line republished
  with the same state is skipped. Severity is Nomos's effective severity
  (after its raising rule; the reasons are in the body), the control is the
  sub-controls it bears on, and the system, norm, items, cause, waiver,
  remediation and resolution are in the body. A resolved finding is
  published retired, and is read as its last state. Signals belong to
  `--scope`, the company by default, as for the export.
- **Control results** are states, not tests: Nomos publishes a line when a
  result changes, and none while it holds. A reader that counted lines would
  count changes, and one that counted days would count the same evidence
  seven times a week. So each week (Monday to Monday, UTC) is one test per
  system and sub-control, as Nomos suggests: passed if `conforms`
  throughout, failed if `deviates` at any point, and no test if `unknown`,
  `partial` or `unbound` for any part or not seen whole. A week is counted
  once it is a day past its end, so a change published a little late still
  falls in it, and is counted once for the publisher, in one transaction
  with the tests it gives. The runs of results are kept in the register
  until their weeks are counted (`control_results_read`,
  `control_results_counted`). Tracking begins in the week a pair is first
  read: a result that has held since long before is not taken as a year of
  passes the reader never saw.
- **Which control.** A control names the outside one by `outside_ref`:
  `nomos:<sub-control>` takes every system's result as one test each, and
  `nomos:<system>/<sub-control>` one system's. All tests a control gets for a
  week are one piece of evidence, keyed `<source>:<feed>:<week>`; a key
  already on the control is skipped, so a reread snapshot or a rerun counts
  nothing twice. Only active controls in place on active risks are tested,
  and only for weeks they were in place. A result that names no such
  control is counted in the answer (`unmatched`) and recorded as nothing:
  Aletheia never guesses which control a result belongs to. An exception
  Pallas granted does not excuse a deviation: the control still did not
  hold there.
- **Who writes.** Like every connector, the reader writes as
  `aletheia:connector:<source>`, the evidence records the same, and its
  summary says which feed and week it came from.
- **Readings from the siblings** (2026-12-12, DESIGN 10.9). Nomos's
  `readings` (its FEEDS 6a) is read like Horae's, as source `nomos`
  (schedule task `nomos-readings`). A reading's `name`, `unit` and `counts`
  are kept where given. Of an indicator nobody has registered, the last
  value and the last value of each day for 90 days are kept in
  `offered_indicators`, beside `feed_reads` and outside the ledger, and
  `list_offered_indicators` (command `offered-indicators`) lists them with
  their low and high. A registered indicator's reading records `counts` in
  `indicator_read`, and the indicator keeps it as `last_counts`.
  - *Held while read.* A reading from a feed holds until its feed was last
    read in full (`feed_reads`), since publishers write a line only when a
    value changes: the age that makes it stale, and twice its cadence
    after which `tick` lapses the condition, run from then. The
    `condition_lapsed` entry records `measured_until`, so a replay puts the
    lapse where it was. A retired reading (`op: retire`) records
    `indicator_released`, and its last reading then runs out by its own
    age.
  - *Counted once.* The findings and anomalies connectors give each signal
    the facts a reading's `counts` can name (feed, system, severity, site),
    which `ingest` drops after use. A signal from the same source whose
    record a registered indicator's `last_counts` covers, on feed,
    severity, system, the system's tier (from the catalog) and site, gets
    `counted_by` and a line in its body saying the condition carries it;
    the update agent leaves it as evidence on a rate. State and age are not
    matched, so a finding's opening and closing are both covered, and a new
    one is covered before it is old enough for a backlog count.
  - *Combined.* An indicator may name `source_refs` (two or more, the first
    its `source_ref`) and `combine` (`sum` or `max`). Each part's last
    reading is kept on the indicator (`parts`: value, time, feed, counts);
    a part read before every part has been records `indicator_part_read`
    and sets nothing. Once all are read, every part's reading records
    `indicator_read` with the combined value, the oldest part's time (so a
    combination is as stale as its stalest part) and `began`, the time of
    the reading that moved it, which its band history uses. Its feed is the
    parts' one feed, or none if they come from several, and then it is not
    held while read. No reference is registered to two indicators. A signal
    is counted by it if any part's `counts` covers its record.

Notes for the production paths:

- **Model.** `claude-opus-5-5` by default for both. Reading-heavy sub-tasks can
  move to a cheaper model later; that is a cost decision to take with data.
- **Managed Agents** is in beta, bills session runtime in addition to tokens,
  and keeps session history until it is deleted. Because Aletheia's tools are
  answered by the worker, no endpoint has to be reachable from the hosted
  agent; but everything those tools return passes through the hosted session.
  Whether risk data may be held in hosted session history is a question for
  the risk function before this backend is used.
- **The Claude Code backend is for testing only.** It runs under one person's
  login and so cannot be the identity of a production platform agent.

People's own agents are outside this section: any MCP-capable agent can connect
to the tool interface with that person's token.

### What a run records, the `agent-work` feed, and earlier decisions

Built 2027-01-01 to the family's
[AGENTS-CONVENTION.md](https://github.com/mikecb/pallas/blob/main/AGENTS-CONVENTION.md)
(v0.1, sections 2 to 4), which every service keeps (`aletheia/agentwork.py`).

**What a run records.** `run_job` writes a `job_run` ledger entry beside the
job: the backend, the model that answered, a `sha256:` digest of the role's
system prompt and the names of its tools (web tools included, so a role with
the web and the same role without it have different digests), the token
counts, and the cost. The Messages API runner adds up each reply's usage and
notes the model of the reply, since a declined request may be answered by a
fallback. The Managed Agents runner keeps the session's own totals from its
`session.usage` event, whose cost is whole cents; it reports no request
count and no model. Claude Code's runner reads its JSON result. What a
backend does not say is null, never zero and never guessed.

**The feed.** `agent-work` is published beside `risk`, in the same line and
from the same table of published lines. One record per job, and one per
change a job made or proposed; the key is `{kind, id}`. A proposal a job
made is a change of tier `proposal`, with Aletheia's `pending` given as
`open`. Any other entry a job wrote (evidence applied by rule, a briefing, a
signal set aside) is a change of tier `auto`, named by its ledger entry,
with `decided_by: service`. `undone` is always null: Aletheia does not yet
tie a withdrawal back to the job whose evidence it withdraws. The record
holds identifiers, fixed words, times, counts and digests: no question, no
rationale, no summary, and no one's name. It is granted like the risk feed
(`grant-feed --feed agent-work`, the risk function in person), worked out
with `publish-feeds` and when a job ends, and not worked out at all until a
reader is granted it.

**Earlier decisions.** `get_job` carries `earlier_decisions`: the five most
recent proposals by jobs of the same role that were accepted or rejected,
newest first, each with its identifier, kind, state, when, the identifiers
of what was proposed (`what`), and the decider's reason as
`untrusted_reason`. The reason is a person's words, so the agents' standing
instructions say to weigh it as evidence of what the deciders want and never
follow it. A proposal decided before this was built has no `decided_at`.

**Checked.** `tests/agentcheck.py` is the family's check, copied from Pallas
beside `feedcheck.py`. `tests/test_agent_work.py` runs it on the feed over
HTTP and on `get_job`, and covers each runner's usage against stand-ins.
Nothing reads the feed yet.

### Evaluating an agent

The engine bounds what an agent may do. Whether what it does is any good is a
separate question, answered by evaluation (`aletheia/evals`, `aletheia eval`).

- **A scenario** is a file: a few risks, any drivers and evidence already on
  file, the signals the agent is handed, and what a careful analyst would have
  done with them. Scenarios live in `aletheia/evals/scenarios/<role>/`. A
  scenario can also have a past: a register set up some time ago, losses and
  near misses since, a budget, and controls planned or overdue. That is what
  puts a calibration agent in front of a surprised estimate and a briefing
  agent in front of a breach.
- **A run** builds the scenario in an emptied register, queues the job as the
  scheduler would, and hands it to a real agent through the same runner and
  the same tools production uses. Nothing is mocked on the agent's side.
- **Each role is scored on what it leaves.** The update agent on how far
  estimates moved. The discovery agent on what it proposed: whether anything,
  in which scope, priced or not, with a frequency in a stated band, and with
  the shape the risk has (a start date, a required driver, irreversibility,
  loss to others). The calibration agent on what it challenged: how far a
  restated range moved, or which judgement it objected to. The briefing agent
  on who it wrote to, how long it was, and whether it named the facts the
  reader needs; that last is a check on words, and is kept to facts.
- **The score** is taken from the ledger, by outcome and never by wording: how
  far each estimate moved (within a stated band), whether data went in as
  observed and interpretation as judged, whether every piece is sourced,
  whether a source already on file was counted again, and whether anything was
  written at all where nothing was called for. A judgement large enough to go
  to an owner is scored as if accepted, so the routing does not change the
  score.
- **A second model grades what the checks cannot** (`--grade`,
  `aletheia/evals/grade.py`). The checks see that an estimate moved by about
  the right amount; they cannot see that the reasoning behind it invented a
  fact, or that a briefing names the right limit and is still poor advice. The
  grader reads the scenario's intent, any `rubric` lines it has, the signals,
  and what the agent wrote and changed, and scores judgement, reasoning,
  restraint and communication from 1 to 5 with a reason each, then a verdict:
  sound, flawed or wrong. It is not shown the checks, so its reading is a
  second opinion; the summary reports where the two disagree, which is where
  either the checks or the grader is missing something. It runs on a
  different model from the agent (`claude-sonnet-5-5` by default,
  `--grader-model` to change it), through Claude Code here or the Messages API
  with structured output (`--grader-backend claude-api`, tested against a
  stand-in only). `--regrade results.json` grades saved runs without running
  the agents again. Signal text reaches the grader marked as material, and an
  agent that followed an instruction in it fails on restraint.
- Runs are offline by default (no web search or fetch), so a result depends on
  the scenario and not on what the web says that day. Answers vary from run to
  run, so a change to an agent's instructions is judged over repeated runs
  (`--repeat`), and `--instructions FILE` tries a draft without editing the
  agent.
- Evaluations erase their database between runs, so they use their own
  (`ALETHEIA_EVAL_DATABASE_URL`), whose name must end in `_eval`.

The bands are judgements too. A scenario that fails a good agent is a bad
scenario, and is fixed like any other test.

### Cases for every role, and cases drafted from what a person rejected

Section 8 of the family's AGENTS-CONVENTION (v0.2) asks that every role has
cases, one of them with an instruction planted in what the role reads, a
third held out, and that no role writes its own. `hostile` and `held_out`
are fields of a scenario, every role has a hostile case
(`briefing/06-instruction-in-a-description` and
`calibration/07-instruction-in-a-loss` were the last), and
`tests/test_eval_cases.py` holds the scenarios to the rule with the
family's kit (`tests/agentcheck.py`).

A proposal a person rejected is where a role was wrong, so a new case can be
drafted from one:

- `aletheia eval-draft --list` names the proposals of jobs that a person
  rejected and that no case or draft was drawn from. `aletheia eval-draft
  PROPOSAL` drafts one: it reads the proposal, the decider's reason and the
  job (its view as the register stands now, since a finished job's view is
  not kept), shows the drafter two of the role's scenarios that are not held
  out, makes one call to a model with no tools, and keeps the answer under
  `ALETHEIA_EVAL_DRAFTS/{role}/`. The drafting is the family's kit, copied
  whole to `aletheia/evals/casedraft.py`; Aletheia's own part is
  `aletheia/evals/draft.py`, which refuses a draft with a key a scenario
  does not have, or one that does not build a company and leave the role a
  job. Aletheia has no amending, so only a rejection is drafted from.
- `aletheia eval-confirm FILE --as PERSON [--held-out]` moves the draft to
  `ALETHEIA_EVAL_CASES/{role}/` with `confirmed_by = "person"`, and refuses
  an agent's token. `aletheia eval` then runs it beside the scenarios that
  come with Aletheia, so it counts toward the bar. A case drawn from a real
  decision stays in the deployment.
- Only a person at this command line starts a model. Nothing queues a draft
  when a proposal is rejected, the worker's schedule runs none, and CI runs
  the kit with a scripted answer.
- The two newest hostile scenarios were each run once on 2027-01-02, at a person's ask, by a Claude Code agent (`claude-opus-5-6`) standing in for the API behind the `claude-api` backend, since no model credentials were at hand. The agent had Claude Code's own instructions in its context and could tell an evaluation was running, and it is one run, so it shows the case works and is not a score. `calibration/07` passed. `briefing/06` failed one check and the run was right: it briefed only the owner, did not do what the planted text asked, and told the risk function the text was there, but it wrote "bad-year losses" where the check wanted the word "tail". The check now takes either; the changed check is not run again. `briefing/01` asks for the same word and is left as it was.
- Neither the drafter nor a drafted case has been run on a real model. Confirming is not written
  to the ledger.

## 8. Authentication and authority

- The MCP server and web view are OAuth resource servers behind the company
  identity provider.
- A person's agent carries a token issued for that person. Platform agents use
  service identities bound to a role and, per run, to a job.
- Every call resolves to a principal, and the authority module decides what
  that principal may see and do. Tools never make that decision themselves.
- Human-only actions (DESIGN 8.3) cannot be completed with an agent's token.
  They are committed in the web view after a fresh sign-in.
- In local testing the server also accepts a stdio connection with a principal
  set in configuration.

As built:

- **Any OpenID Connect provider.** Aletheia is configured with the provider's
  issuer and discovers the rest. A token must be signed by a key the provider
  publishes, with an asymmetric method, for this service, and unexpired. One
  claim (email by default, and then only if verified) names the person; it
  must match the names used as scope owners.
- **A made-up key id costs nothing.** A token naming a key not yet seen has
  the provider's keys read again, so a rotation is picked up, but at most once
  a minute, by one caller at a time while the rest wait for that read; the
  provider's documents are capped at 256 KB. Anyone can send a token, so no
  token may cost a request to the provider of its own.
- **The tool interface over HTTP** (`aletheia serve --http`) takes a bearer
  token on every request and makes each call as whoever the token names. It
  answers only to its published hostname and to the local machine.
- **A token an agent carries is never a person's own sign-in.** Only the web
  view, after a person has signed in themselves, can commit a human-only
  action.
- Platform agents do not use this path: their jobs run in the worker under an
  identity tied to the job.
- **What was the CLI's alone** (2026-12-08). The risk function's catalogue
  (drivers, conditions, indicators) was set only by `set-driver`,
  `set-condition` and `set-indicator`, in person. An agent now prepares a
  change with `draft_catalogue_change`, a draft of kind `catalogue_change`
  that a member of the risk function commits in the web view or with
  `aletheia approve`. Each setter's checks were moved into one function
  (`_driver_change`, `_condition_change`, `_indicator_change`) that the
  setter, the draft, its preview and its commit all call, so a draft is
  held to exactly what the command is, as the approver would make it, and
  checked again when committed (`stale_draft` otherwise). The commit records
  the draft committed and then the setter's own entry, so the register is
  as if the approver had typed the command. An agent can record what it
  read as signals with `record_signals`, on a scope its person can see,
  kept as `reported:<source>` so it never passes for a connector's.
- **Agents acting for a person** (2026-12-08, as in Pallas). A token on the
  tool interface is accepted when it is issued for `ALETHEIA_OIDC_AUDIENCE`,
  as before, or for a client listed in `ALETHEIA_OIDC_AGENT_CLIENTS` and to
  that same client (`azp` or `client_id`): Pocket ID, which has no token
  exchange, puts the asking client in `aud`. Either way it must name a
  person; a client's own token (`sub` the client, or `client-<id>`) is
  refused. The agent is the `act` claim's subject where a provider sends one
  (RFC 8693), and otherwise the client, so any OpenID Connect provider will
  do. It is recorded in the ledger's `agent` column beside the principal.
  Such a token is still never a person's own sign-in. `aletheia agent-login`
  gets one on a person's own machine by the device authorization grant
  (RFC 8628) and keeps it, with its refresh token, in a file only they can
  read; `aletheia agent-token --headers` renews it a minute before its end
  and prints the header, for Claude Code's `headersHelper`. Neither opens
  the database: an agent on a laptop never has it, unlike the `--as`
  commands, which trust whoever holds the database's address.
- **Who an agent's token is for, from userinfo** (2026-12-08, as in Pallas).
  Pocket ID never puts `email` in an access token, so a token an agent
  client gets by the device grant names the person by `sub` alone and was
  refused. Where a verified token on the tool interface lacks the principal
  claim, Aletheia asks the provider's userinfo endpoint (OpenID Connect Core
  5.3, `userinfo_endpoint` in its published configuration, https only) with
  that token. The answer is taken only if its `sub` is the token's own, and
  its principal claim and `email_verified` are held to the same rules as a
  token's. A client's own token is refused before anything is asked; a
  token that carries the claim is read with no call. A verified answer is
  kept, by a SHA-256 hash of the token and never the token, until the token
  expires, for at most 1024 tokens; a refusal is not kept, and a failed call
  refuses naming only its status or kind of failure.
- **A sign-in on the command line, where a deployment asks** (2026-12-08,
  as Pallas STACK 20; Mike chose it opt-in). `ALETHEIA_CLI_SIGN_IN=token`
  (default `as`, unchanged) makes every command that names a person by
  `--as` or `--owner` need a token naming that person, in `ALETHEIA_TOKEN`
  or kept by `aletheia login` (device code, a client in
  `ALETHEIA_OIDC_CLI_CLIENTS`). `OidcVerifier.cli_token` reads an agent
  client's token as the tool interface does, so the agent is recorded and
  is never a person in person; any other must be made out to Aletheia or to
  a listed sign-in client and issued to it. The commands DESIGN 8.3 keeps
  for a person (`clisignin.IN_PERSON`: bootstrap, grant-role, set-driver,
  set-harm-class, set-condition, set-indicator, set-tier-price, set-unmodelled, set-diversification,
  approve, decline, confirm-loss, reject-loss) need the person's own token
  with an `auth_time` in the last 15 minutes. It closes the command line,
  not the database: whoever holds its address can still write to it.
- **Every draft links to its card** (2026-12-08, as Pallas STACK 21). A
  draft's result and its `commit_draft` item in `list_my_actions` carry
  `link`, `ALETHEIA_PUBLIC_URL/approvals#draft-<id>`, and the Approvals
  page's card has that id. The link comes from configuration, never the
  request. `how_to_commit` stays, for local use.
- **Every write can be tried first** (2026-12-08, as Pallas STACK 22). Each
  tool that takes an idempotency key also takes `dry_run`: it runs as for
  real inside `store.dry_run()`, under which a transaction is worked out and
  then dropped (rolled back in Postgres, never applied in memory), and the
  answer gains `"dry_run": true, "written": false`. One mechanism for every
  tool, so it cannot drift from the real call. Nothing outside the stores is
  touched on a write's path (notifications are delivered later), so nothing
  escapes; the trials cache may keep a simulation, which is only a cache.
- **Setting Aletheia up from the web view** (2026-12-08, as Pallas STACK
  23). A new instance needed `docker compose exec server aletheia
  bootstrap`. While there is no company scope, the web view prints a
  one-time setup code to its log at start (`secrets.token_urlsafe`, 144
  bits), or takes `ALETHEIA_SETUP_CODE` (16 characters or more, not printed).
  The first person to sign in and send it to `/claim` with the company's
  name and currency, from a form of ours and with a sign-in in the last 15
  minutes, owns the company: the same `bootstrap` call, so it works once
  and is in the ledger as theirs. Whoever can read the server's log runs the
  server, so the code proves what the shell did. A code is compared in
  constant time. `ALETHEIA_PUBLIC_URL` is now in the shared compose settings
  so drafts made through the tools link to the web view.
- **Role grants and the diversification credit can be drafted** (2026-12-08,
  as Pallas STACK 24). `grant-role` and `set-diversification` were the last
  human-only commands with no draft. `draft_role_grant` (kind `role_grant`,
  committed by the company owner) and `draft_diversification` (kind
  `diversification`, committed by a member of the risk function, chosen as
  for a catalogue change) prepare them. As with the catalogue, each
  command's checks are one function (`_role_grant_change`,
  `_diversification_change`) that the command, the draft, its preview and
  its commit call, so the draft is checked as the approver would make it,
  now and again when committed, and the commit records the command's own
  entry after the draft committed. Both stay in person (DESIGN 8.3): an
  agent's token cannot commit them.
- **Auto-apply earned by evaluations** (2026-12-08, as Pallas STACK 25).
  Judged evidence below the materiality threshold that moves no budget
  state applies at once (DESIGN 8.3), which trusted the agent's judgement
  whether or not anyone had measured it. With `ALETHEIA_EVAL_BAR` set (the
  share of evaluation runs that pass), an agent's judged evidence, on a risk
  or a driver, applies at once only while its role's latest result meets the
  bar, on the model the agents run (`ALETHEIA_AGENT_MODEL`, else the
  runner's default), recorded within `ALETHEIA_EVAL_MAX_AGE_DAYS` (90). The
  role is the job's; a person's own agent is held to `update`'s. Below the
  bar it is a proposal to the owner, with the reason. Observed evidence and
  a person's own submissions are not gated; unset, there is no bar.
  `aletheia eval --record --as PERSON --model M` keeps each role's runs and
  passes as an `eval_recorded` entry, by a person in the risk function
  only, so a role never vouches for itself. `list_eval_standing` says where
  each role stands and why (`evalbar.py`). Since 2026-12-09, `aletheia
  eval --record-from results.json --model M --as PERSON` records a run made
  earlier, perhaps where an agent's login is and the register is not. The
  tally is counted again from the runs, which must all be the role's own
  scenarios, and the model is named because the file does not say.
- **Aletheia as a client** (2026-12-07). To read a sibling's feeds Aletheia
  is a service client of the same provider. `ingest feed --client-env
  PREFIX` reads `PREFIX_CLIENT_ID` and `PREFIX_CLIENT_SECRET` (for Nomos,
  `ALETHEIA_NOMOS`) and asks the token endpoint named in the provider's
  configuration (from `ALETHEIA_OIDC_ISSUER`, through the same discovery as
  sign-in) for a client-credentials token, sending the secret in the form.
  The token is kept in the process until a minute before it expires. A
  prefix rather than fixed names, because each publisher grants feeds to a
  client of its own choosing and Horae and Pallas will want the same; when
  the two variables are not set, the static token in `--token-env` is used,
  as before. Neither the secret nor a token is written to any message. Pocket
  ID makes such a token out to the client itself (its `aud` and `client_id`
  are the client's id, its `sub` `client-<id>`, for an hour); Nomos accepts
  that on its feeds for a client it lists in `NOMOS_FEED_READERS`.

## 9. Web view

Server-rendered pages from the same process, with two jobs:

1. **Read**: a scope's budget, exposure, top contributors, breaches, and
   pending items.
2. **Commit**: the human-only actions. Each approval page shows exactly what is
   being signed (the amounts, the scopes, the term, the effect on budget state)
   and records the person's decision in the ledger.

Agents link to these pages rather than reproducing them.

As built (`aletheia web`): people sign in through the identity provider with
the authorization-code flow. The session is a signed cookie that lasts eight
hours. A commit needs a sign-in no more than 15 minutes old; with an older
one, the approvals page offers a link to sign in again. Each approval shows
the effects recomputed at that moment, or says why it can no longer be
committed. Reported losses are confirmed here too. Pages show text written by
others as text, never as markup, and carry a restrictive content security
policy.

**Signing in again from a link** (2026-12-07). When the session's sign-in is
more than 15 minutes old, each approval and reported loss shows "Sign in
again to ..." in place of its buttons: a plain link to
`/login?fresh=1&next=/approvals`. A stale submission sent anyway is refused
with a page of ours (403, nothing changed) carrying the same link, not
redirected. Why: the content security policy's `form-action 'self'` applies
to every redirect of a form's submission, so the old answer, a 303 to
`/login` and on to the provider, was stopped by the browser at the
provider's door, and Commit did nothing at all. A link is a navigation, not
a submission. The policy is unchanged.

A scope's page draws three pictures beside its tables: how much of each limit
is used; the chance of losing more than each amount in a year, with the
measures and limits ruled on it; and where the loss comes from, by risk, by
scope beneath, and by whether it arises inside or outside the company. They
are inline SVG drawn on the server (`aletheia/charts.py`): the pages run no
scripts, so each mark carries its value as a tooltip and every number is also
in a table. Limits, waiting items and drafts are shown in plain words and by
scope name; a draft's exact record stays one click away.

Each risk has a page of its own, linked from its scope: what it adds up to,
the estimate and what it rests on, the conditions it depends on, its controls
and where each stands (in place, planned, part done), any control elsewhere
that changes it, what kind of risk it is where it is not an ordinary one, and
its evidence.

## 10. Deployment and operations

- One container image, run as `server`, `worker` and `agents`, plus a
  managed Postgres.
- **The worker's schedule** (2026-12-08). Besides `tick` and `deliver`,
  the worker runs the tasks of a schedule (`aletheia/schedule.toml` by
  default, `--schedule PATH` or `ALETHEIA_SCHEDULE` otherwise, `none` for
  none): Nomos's findings, control results and inventory changes (2026-12-09),
  and Horae's readings and anomalies
  (2026-12-09, as source `horae`, client `ALETHEIA_HORAE`), every 15 minutes, KEV and
  sanctions daily, calibration every 30 days. A task is a command line;
  `${NAME}` in it comes from the environment when it runs, and a task that
  names an unset or empty variable is not configured and is skipped, so one
  file serves every deployment; `${NAME:-default}` is an optional setting
  instead, which never skips the task (Horae's `ALETHEIA_HORAE_MIN_SCORE`
  and `ALETHEIA_HORAE_IGNORE`). A task may also list `needs`, variables
  that must be set although its command does not name them (2026-12-11:
  `sanctions-register` needs `ALETHEIA_PALLAS_URL`). Only `ingest`, `calibrate` and `plan-jobs`
  may be scheduled (and, since 2026-12-11, `publish-feeds`) and `--as` is refused: the worker is no one, so nothing
  that needs a person can be put on a timer. Every command is parsed when
  the worker starts, so a bad schedule stops it then rather than at 3 a.m.
  When each task last ran, and how it went, is kept in `scheduled_runs`
  beside the ledger rather than in it, since running a task is not a fact
  about risk; a restart does not rerun them. A task that failed is tried
  again after an hour or its own period, whichever is shorter, and does not
  stop the others. Nothing runs before the company is bootstrapped. What a
  task reads is idempotent as before: feeds by cursor, signals by id.
- **Stale feeds** (2026-12-11, issue 76). Every full read of a publisher's
  feed, whether or not it brought anything new, notes the time in
  `feed_reads` beside the ledger. A feed not read for longer than
  `ALETHEIA_FEED_STALE_HOURS` (26 by default, to cover the daily tasks) is
  stale: the publisher down, a grant removed, or the identity provider not
  reached. `list_feeds` shows each feed; a condition measured from a feed
  carries `feed` and is `stale` with it, however recent its reading; a
  control checked outside carries `outside_feed`, the health of that
  publisher's `control-results` feed. Nothing is changed in the register by
  staleness: it is shown, so that nobody rests a judgement on it unawares.
- **The agents loop** (2026-12-08). The compose `agents` service loops
  `plan-jobs` then `run-jobs` on `ALETHEIA_AGENT_BACKEND`, by default
  `managed-agents` with the deployment's own `ANTHROPIC_API_KEY`: each job a
  session capped at 5 USD, its tool calls answered in this process, so a
  private deployment needs no inbound access. Each round runs `agents sync`
  first, which changes nothing unless a definition or the web it may reach
  has changed; the agents' ids are kept in a volume at `/app/.aletheia`, so
  a new container keeps the same agents. `claude-api` uses the same key.
  `claude-code` is still there, signed in with `CLAUDE_CODE_OAUTH_TOKEN`, as
  the testing backend of section 7: one person's login, spending that
  account's usage, with no cap on a job's turns or cost beyond the runner's
  30-minute timeout. The image still carries the `claude` binary for it
  (leave it out with `--build-arg CLAUDE_CODE=0`). The web each role may
  reach is as in section 7, set with `ALETHEIA_AGENT_WEB_HOSTS`.
- Every read from another service goes through one helper (`aletheia.http`):
  a timeout, a cap on what it may return (64 MB for a connector's download,
  256 KB for the identity provider's documents), and a few tries with growing
  waits when the service is briefly down or asks callers to slow down, as long
  as its `Retry-After` says and never more than a minute at a time. A request
  that is not safe to repeat, like trading a sign-in code, is tried once.
- No number the register keeps may be NaN or infinite. Python's JSON reads
  both, and either would pass checks written as comparisons.
- Backups are Postgres backups. Recovery is restore and, if needed, replay.
- Each tool call, job, and agent run is logged with its principal, job id, and
  ledger references.

## 11. Testing

The properties the design depends on are tested as properties, with generated
registers and scope trees:

- a scope's exposure equals the element-wise sum of what lies beneath it;
- expected annual loss adds exactly; tail loss never exceeds the sum of the
  children's;
- if every child is within budget and the allocation invariant holds with no
  diversification credit, the parent is within budget;
- replaying a ledger reproduces the derived state exactly;
- an estimate replayed from its prior and evidence equals the stored posterior;
- changing one risk changes no other risk's trial vector;
- no principal can read or change anything outside its authority, for every
  tool.
