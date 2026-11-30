# Aletheia — Stack

Status: draft v0.1 · 2026-11-30 · companion to [DESIGN.md](DESIGN.md) and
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
| MCP server | the official MCP Python SDK, Streamable HTTP transport |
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

**Derived state.** Current-state tables (risks, estimates, budgets, breach
status, pending proposals) are projections of the ledger, updated in the same
transaction as the entry that changes them. They can be dropped and rebuilt by
replay, which is also how as-of queries for past dates are answered.

**Trial vectors.** Each risk's per-trial losses are stored as a compressed
`float32` array in a binary column, keyed by risk and simulation version. At
the default 10,000 trials this is about 40 KB per risk before compression, so a
register of 10,000 risks is well under a gigabyte. Scope totals are stored the
same way.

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
- **Incremental roll-up.** When a risk changes, only its vector is recomputed;
  each ancestor's total is adjusted by the difference. A full re-run is needed
  only when a driver, the master seed, or the trial count changes.
- **Contributions.** A risk's contribution to a scope's tail is its mean loss
  over that scope's worst 5% of trials, computed from the stored vectors.
- **What-if.** The same code path, run against a copy of the affected vectors
  and never written back.

## 6. Inference

Closed-form updates cover the observed evidence that matters first. Each is an
exact calculation, takes microseconds, and replays identically.

| Factor | Model | Observed evidence |
|---|---|---|
| Event frequency | Poisson rate with a Gamma prior | event counts over an exposure period, including zero events as time passes |
| Vulnerability; control effectiveness | probability with a Beta prior | successes and failures: attempts resisted, tests passed |
| Loss magnitude | lognormal with a conjugate prior on its parameters | observed costs |

**From a range to a prior.** An estimator's calibrated range (low, most likely,
high, confidence) is fitted to the matching prior family. The fit is recorded,
including how much data the prior is "worth", so its weight against later
evidence is explicit.

**Judged evidence.** A judgement is expressed as a likelihood ratio or as
equivalent observations ("this is worth about as much as seeing two more
events in a year"), scaled by the source's calibration weight, and then applied
through the same conjugate update. This keeps judged and observed evidence in
one chain.

**Pooling.** Until a sampler is added, pooling is done by fitting each
reference class's prior from its members and outside data, and starting new
risks from that prior. Full hierarchical models (NumPyro is the intended tool)
come later, behind the same interface, when the register is large enough to
need them.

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

Order of work: the Claude Code backend first, then the Claude API backend,
then Managed Agents.

Notes for the production paths:

- **Model.** `claude-opus-5-5` by default for both. Reading-heavy sub-tasks can
  move to a cheaper model later; that is a cost decision to take with data.
- **Managed Agents** is in beta, bills session runtime in addition to tokens,
  and keeps session history until it is deleted. Aletheia's MCP endpoint must
  be reachable from the hosted agent, and its credentials are held in a vault
  rather than in the agent's sandbox. Whether risk data may be held in hosted
  session history is a question for the risk function before this backend is
  used.
- **The Claude Code backend is for testing only.** It runs under one person's
  login and so cannot be the identity of a production platform agent.

People's own agents are outside this section: any MCP-capable agent can connect
to the tool interface with that person's token.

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

## 9. Web view

Server-rendered pages from the same process, with two jobs:

1. **Read**: a scope's budget, exposure, top contributors, breaches, and
   pending items.
2. **Commit**: the human-only actions. Each approval page shows exactly what is
   being signed (the amounts, the scopes, the term, the effect on budget state)
   and records the person's decision in the ledger.

Agents link to these pages rather than reproducing them.

## 10. Deployment and operations

- One container image, run as `server` and `worker`, plus a managed Postgres.
- Backups are Postgres backups. Recovery is restore and, if needed, replay.
- Each tool call, job, and agent run is logged with its principal, job id, and
  ledger references.

## 11. Testing

The properties the design depends on are tested as properties, with generated
registers and scope trees:

- a scope's exposure equals the element-wise sum of what lies beneath it;
- expected annual loss adds exactly; tail loss never exceeds the sum of the
  children's;
- if every child is within budget and the allocation invariant holds, the
  parent is within budget;
- replaying a ledger reproduces the derived state exactly;
- an estimate replayed from its prior and evidence equals the stored posterior;
- changing one risk changes no other risk's trial vector;
- no principal can read or change anything outside its authority, for every
  tool.
