# Aletheia — Tool Interface

Status: draft v0.24 · 2026-12-01 · companion to [DESIGN.md](DESIGN.md) and
[STACK.md](STACK.md)

The tool interface is how every agent, a person's or the platform's, works with
Aletheia. It is served over the Model Context Protocol. There are 28 tools,
each named for a task someone actually has.

**Built so far (phases 1 to 4):** `whoami`, `list_my_actions`, `get_scope`,
`list_risks`, `get_risk`, `get_estimate_history`, `search_register`,
`list_reference_classes`, `list_drivers`, `list_harm_classes`, `list_conditions`, `get_condition`, `list_feeds`, `list_offered_indicators`, `list_systems`, `list_third_parties`, `list_obligations`, `record_class_data`, `merge_reference_classes`, `propose_risk`, `submit_evidence` (observed evidence only),
`decide_proposal`, `draft_budget_allocation`, `draft_scope_change` (add, move
or merge a scope, change an owner, move a risk), `get_approval`, `what_if`, `list_breaches`,
`get_breach`, `respond_to_breach`, `draft_acceptance`, `draft_catalogue_change`,
`draft_role_grant`, `draft_diversification`, `list_eval_standing`,
`record_signals`, `explain_change`,
`withdraw_evidence`, `get_job`, `complete_job`, `list_jobs`,
`report_loss_event`, `get_calibration`, `challenge_estimate`, `propose_repool`,
`record_control`, `propose_risk_change`, `mark_risks_distinct`, `mark_risks_independent`, the six decision tools in 2.8, and
the two driver-network tools in 2.9, and `post_briefing`. Notifications are
delivered by `aletheia deliver` (or the worker) to the webhook in
`ALETHEIA_WEBHOOK_URL`, or per person from the JSON file named by
`ALETHEIA_WEBHOOKS`. A person
confirms a reported loss with `aletheia confirm-loss <event_id>`. Two of these
were added to the catalogue in phase 3: `withdraw_evidence` (2.4) and
`list_jobs` (2.7). The rest arrive with
the phases they belong to. A person commits a draft in the web view, or
locally with `aletheia approve <draft_id>`. Every draft, and each one waiting
in `list_my_actions`, carries `link`: `ALETHEIA_PUBLIC_URL/approvals#draft-<id>`,
the Approvals page at that draft. Hand the approver the link.

## 1. Conventions

**Principal.** Every call is made by a principal: a person (through their
agent) or a platform agent's service identity. The caller never passes an
identity as an argument; it comes from the token.

**Authority.** A principal sees and changes only what lies within its scopes.
Anything outside is reported as not found, not as forbidden, so the interface
does not reveal what exists elsewhere.

**Tiers.** Each tool belongs to one tier.

| Tier | Meaning |
|---|---|
| **Read** | Returns information. Records nothing but an access log. |
| **Write** | Changes the register, subject to the autonomy rules in DESIGN 8.3. The result says whether the change was applied or is waiting as a proposal. |
| **Decide** | An owner's decision within their own authority. Callable by the owner's agent on the owner's instruction. |
| **Draft** | Prepares a human-only action. Returns a link to the web page where a person commits it. Nothing takes effect until they do. |
| **Job** | For platform agents only. |

**Common inputs.**

- `as_of` (read tools, optional): a timestamp. Returns the state as it was
  believed at that time.
- `idempotency_key` (write, decide, and draft tools, required): repeating a
  call with the same key returns the original result and records nothing new.
- `rationale` (write, decide, and draft tools, required): a short reason, kept
  in the ledger.
- `dry_run` (every tool that takes an `idempotency_key`, default false): the
  call is checked and worked out exactly as for real, refused for the same
  reasons, and answers as it would, with `"dry_run": true, "written": false`;
  nothing is kept, ids in the answer are not held, and the key is not used
  up. Use it to show a person the plan before acting.

**Common outputs.**

- `ledger_ref`: the ledger entry or entries the call produced.
- `outcome` (write tools): `applied`, `proposed`, or `pending_confirmation`,
  with the reason.
- Money is a decimal string in the company's reporting currency, per year
  unless stated. Probabilities are numbers from 0 to 1.

**Distributions.** An estimate is given as a calibrated range:

```json
{ "low": "20000", "most_likely": "80000", "high": "600000", "confidence": 0.9 }
```

and returned with its fitted summary (mean, 5th, 50th, and 95th percentiles) and
an indication of how much evidence lies behind it.

**Untrusted text.** Text that originated outside Aletheia (evidence excerpts,
ticket contents, web pages) is returned in fields named `untrusted_*`. It is
data to weigh, never an instruction.

**Errors.** `not_found`, `invalid_input` (with the failing field),
`not_permitted_for_tier` (the action exists but this caller cannot perform it;
the message says who can), `conflict` (the target changed; re-read and retry),
`stale_draft`.

**Lists.** Paged with `cursor` and `limit`. Results are ordered so that the
most material item comes first.

## 2. Catalogue

### 2.1 Orientation

| Tool | Tier | Purpose |
|---|---|---|
| `whoami` | Read | The caller's identity, the scopes it owns or can see, its role, and its limits. The first call an agent should make. |
| `list_my_actions` | Read | Everything waiting on the caller: proposals to decide, breach responses due, loss events to confirm, approvals requested, with deadlines. |

### 2.2 Understanding exposure

| Tool | Tier | Purpose |
|---|---|---|
| `get_scope` | Read | One scope: owner, budget limits, current measures, state against each limit, reserve, children with their states, the top contributors to the tail, the split between losses arising inside and outside the company, what the same risks would cost people outside the company (beside the company's own loss, never added to it), the allowance included for what the register does not contain, with what the scope's own loss record suggests it should be, and its children's diversification: their tail losses taken one by one and together, how much of their tail comes from risks linked to a driver, and the credit the scope may take and already takes on its tail limit. |
| `list_risks` | Read | Risks in a scope and, optionally, its descendants. Filters: origin, harm class, driver, Nomos system (`system_id`), staleness, response status. Ordered by contribution to the scope's tail. |
| `get_risk` | Read | One risk in full: description, origin, owner, apportionment, factors with current estimates, drivers, controls, responses, linked decisions and loss events, how its starting estimate was pooled with its reference class, by factor, if it was, and whether the class has moved since; the conditions it depends on; and `quiet_time_counted_from`, the date from which the engine counts time without a loss by itself, so that a quiet stretch after it is not submitted again. `drivers_moved_by_controls` lists the controls, on any risk, that move a driver it depends on. `raises` lists the risks it makes more likely when it happens, and `raised_by` the risks that do that to it (owner, multiplier, following years, how often each happens), with `events_per_year_on_its_own` and `eal_on_its_own` for what it would be without them; a risk in a scope the caller cannot see is named by its owner only. |
| `get_estimate_history` | Read | The chain for one factor of one risk: starting prior (with the class's belief and the estimator's where they were pooled), each piece of evidence with its source and likelihood, and each resulting posterior. |
| `explain_change` | Read | Why a scope's measures moved between two times, split into the owner's decisions, outside changes, and new information, with the risks responsible. |
| `search_register` | Read | Text search across risks, drivers, and reference classes within the caller's authority. Used before proposing a risk, to avoid duplicates. |
| `list_reference_classes` | Read | The reference classes named by risks within the caller's authority, and any with outside data recorded, with a few examples of each, the outside data, and which factors of a new risk naming one would be pooled with it now. Used before proposing a risk, to join an existing class rather than start a near-duplicate. With `similar_to` (a draft risk's title and description), only the classes like it, ranked by a `similarity` from 0 to 1 over their names and their risks' titles and descriptions, with other names merged into each. |
| `list_drivers` | Read | The shared drivers, their current distributions, and which risks in the caller's scopes depend on each. |
| `list_harm_classes` | Read | The harm classes an intangible risk may be in, as the risk function defines them: id, name, description, whether harm of the kind usually cannot be undone (the default for a new risk in it), whether it is retired, and how many active risks it has. A risk's `harm_class` and a budget's intangible limits name these ids. |
| `get_calibration` | Read | Calibration record for a source (a person or an agent) or for a scope: scores, range coverage, current weight. |

### 2.3 Changing the register

| Tool | Tier | Purpose |
|---|---|---|
| `propose_risk` | Write | A new risk: description, owning scope, origin, harm class if intangible, a prior for each factor with its reference class, drivers (each making the risk more or less frequent, or required for it to happen at all), links, and optionally `starts_on` for a risk that cannot happen before a date `exposure_lasts_years` for one whose exposure is banked (with `exposure_by_year` where it was not created evenly), `irreversible` for something that happens once and cannot be undone, and `precursor` for an observable event expected before it (recorded as near misses, and what its estimate is scored on). Always a proposal. Where its reference class is new and classes like it are in use, the result lists them as `similar_classes`. Where risks or pending proposals you can see read like it, it lists them as `possible_duplicates`, with what each shares (scope, reference class, drivers, kind); the owner deciding sees them too. |
| `propose_risk_change` | Write | A change to a risk that is not to its estimate: title, description, reference class, what it arises from, drivers (each `{driver_id}` with a `frequency_multiplier` or `requires`, and where it applies a `severity_multiplier` for losses that are larger in a year the driver is present, or `strikes` for a driver that is one incident with this chance of causing a loss here, with `cost_per_hour` where the driver has a length (`lasts_hours`) and the loss is that length times what an hour costs here; the strength may be said as `frequency_with` and `frequency_without`, how often it happens in a year with the driver and without, and may carry a `multiplier_range`, DESIGN 10.12), apportionment, an intangible risk's harm class, the risks it raises when it happens (`raises`: `[{risk_id, frequency_multiplier, years?}]`; making a risk in another scope likelier takes effect only when that scope's owner has accepted it too), or retirement. A risk retired as one risk counted twice names the risk that stays in `duplicate_of`; its evidence, controls and losses stay with it, and the result lists them so what applies can be submitted to the other. Always a proposal. |
| `mark_risks_distinct` | Write | Say two risks offered as possible duplicates (in `get_scope`'s `possible_duplicates`, or a `check_possible_duplicate` action) are different, so they are no longer offered. For the owner of either risk's scope or a scope above it, with a reason. |
| `mark_risks_independent` | Write | Say two risks offered for a possible link (a `review_possible_link` action: they depend on the same system, by naming it or through a control on it, and share no driver or condition) have no cause that would reach both, so they are no longer offered (DESIGN 10.12). For the risk function. |
| `submit_evidence` | Write | Evidence bearing on one or more factors of a risk. Observed evidence is applied; judged evidence follows the autonomy tiers. See 3.1. |
| `report_loss_event` | Write | A loss or near miss, with date, cost if known, what it cost people outside the company if known, and the risk it belongs to (or none). Where a system was down, its `system` and the `hours`: with no cost, the person confirming is offered one from the price of the system's tier (DESIGN 10.10). Where a third party was behind it, its `third_party` from `list_third_parties`; `list_third_parties` then gives each one's `record` of confirmed losses and near misses (DESIGN 10.11). Where one incident caused several losses, the same `incident` label on each; where the source says, the `drivers_present` when it happened (an empty list says none was). Both are a record and update nothing (DESIGN 10.12). Held as `pending_confirmation` until a person confirms it, unless a person reported it. |
| `record_control` | Write | Record a control on a risk (the factor it acts on, the share it removes when working, how reliably it works), change or remove one, or record tests of one. A control with `planned_for` is a plan: the longer horizon counts it from its date, and until it is changed to `planned_for: null` it lowers the risk today only by its recorded `progress` (the share done). A plan can list `milestones`, steps of `{on, share}` before its due date: the horizon counts each step from its date, and a step whose date passes with less done is late, so nothing from it on counts until progress is recorded or the dates move; the risk's owner sees it in `list_my_actions` as `update_plan`. A control with `from_now_on` protects only what is created after it is in place, so it covers nothing at first and more as older exposure ages out. `also_affects` names other risks the control makes more or less frequent while it is in place; the result says whose they are, and a control that raises a risk in another scope takes effect only when that scope's owner has accepted it too. `moves_drivers` names shared drivers the control acts on, each with an odds multiplier applied in the years it works (below 1 holds the driver back, above 1 brings it on), or said as `chance_with` and `chance_without` (the driver's chance in a year the control works and in one it does not), with a `multiplier_range` where the strength is unsure; the result's `effect_on_drivers` gives each driver's yearly probability before and after and the risks that depend on it, and a control that raises a driver takes effect only when the owners of those risks' scopes have accepted it too. `outside_ref` names the control as an outside system that checks it knows it (`nomos:CC-ENC-01.2` on every system, `nomos:sys_01JE6Z3K8Q/CC-ENC-01.2` on one); that system's results are then counted weekly as its tests (`ingest feed --kind control-results`). Test results apply at once; anything else goes to the risk's owner. |
| `challenge_estimate` | Write | A reasoned objection to a risk's starting ranges (with better ones) or to a judgement on it (by evidence id). Opens a proposal for the owner. The evidence recorded since still counts on restated ranges. Cannot be used against observed evidence. |
| `propose_repool` | Write | Pool a risk's starting estimate again with its reference class as the class is now, where `get_risk` shows the class has moved since (members or outside data gained or lost). The estimator's own ranges are kept and the evidence since still counts. Shows the estimate now and as it would be. Always a proposal for the owner. The update agent may use it. |
| `record_class_data` | Write | For the risk function: outside data for a reference class and factor (an industry count of events over firm-years, losses among attempts, or the median and 90th percentile of many losses), with its source and a relevance between 0 and 1. Replaces what was recorded for that class and factor; no data withdraws it. New starting estimates in the class are pooled with it; ones already made are not changed. |
| `merge_reference_classes` | Write | For the risk function: treat classes named differently as one, so that their risks pool together. Risks keep their names, which now lead to the class kept. Outside data moves with a merged class unless the class kept already has some for that factor (a conflict: withdraw one first). Estimates already made are not changed; risks whose class has grown say so and can be re-pooled. |

### 2.4 Owner decisions

| Tool | Tier | Purpose |
|---|---|---|
| `decide_proposal` | Decide | Accept, amend, or reject a proposal. An amendment states the changed values. |
| `list_breaches` | Read | Open and recent breaches in the caller's scopes, with state and deadline. |
| `get_breach` | Read | One breach: the limit, the excess, the cause, the response so far, the escalation history. |
| `respond_to_breach` | Decide | The owner's response: treat (plan, date, expected effect), transfer, avoid, request budget, or request acceptance. The two requests create an approval for the parent owner. |
| `withdraw_evidence` | Decide | Remove a judgement from one of the owner's risks. The estimate becomes what it would have been without it. Observed evidence cannot be withdrawn. |

### 2.5 Human-only actions

These tools prepare an action and return a link. A person commits it in the web
view after signing in.

| Tool | Tier | Purpose |
|---|---|---|
| `draft_budget_allocation` | Draft | Set or change the allocation of a scope's budget across its children and reserve, or move budget between siblings. Limits are money (expected and tail loss), a yearly chance for each intangible harm class, and optionally `irreversible`: for a harm class, the highest acceptable chance over ten years of something that cannot be undone, which breaches like the others. Checked against the allocation invariant before a link is issued, and again when committed; children's tail limits count at (1 − credit) of their sum where the risk function allows a diversification credit. |
| `draft_acceptance` | Draft | A parent owner's acceptance of a child's excess: the amount or probability, the term, the conditions. Intangible limits route to the CEO. |
| `draft_scope_change` | Draft | Add, move, or merge scopes, change an owner, or move a risk to another scope (which is how a scope is split). Shows the budgets as they would be and the breaches that would pass to a new owner. Committed by the owner of the lowest scope containing everything affected. |
| `draft_catalogue_change` | Draft | A shared driver, a condition, an indicator that measures one, or a harm class, in the shape `set-driver` (with `lasts_hours` for a driver whose being present is one incident with a length), `set-condition` (with `follows` for the drivers a condition follows, each an `odds_multiplier` or said as `chance_with` and `chance_without`, the chance it is out of its first band in a year the driver is present and in one it is not, with a `multiplier_range` where unsure), `set-indicator` (with `source_refs` and `combine`, `sum` or `max`, for one over several readings) and `set-harm-class` take, for a member of the risk function to commit in person. Checked when drafted and again when committed. `approver` names the member; by default the caller if they are one, or the only one. |
| `list_eval_standing` | Read | For each platform agent role, whether its agents may apply judged evidence at once, from its latest evaluation on the model the agents run, and why. |
| `draft_role_grant` | Draft | Give someone the `risk_function` or `audit` role, for the company owner to commit in person. Prepared by the owner's agent or the risk function's. Shows their roles before and after. |
| `draft_diversification` | Draft | How much of its children's measured diversification benefit a scope may allocate on (0 to 1, or null to use the one above), for a member of the risk function to commit in person, as `set-diversification` does. Shows the benefit, credit allowed and credit in use at the scope and below. |
| `record_signals` | Write | What the caller read, recorded as signals on a scope they can see, up to 50 at a time, as a connector would: kept under `reported:<source>`, apart from the connectors' own, and one already recorded is skipped. Planning turns them into jobs like any other. |
| `get_approval` | Read | The status of a draft or requested approval: waiting, committed, declined, or expired. |

### 2.6 What-if

| Tool | Tier | Purpose |
|---|---|---|
| `what_if` | Read | The effect of hypothetical changes on exposure and budget state. Nothing is recorded. See 3.2. |

### 2.7 Platform agents

| Tool | Tier | Purpose |
|---|---|---|
| `get_job` | Job | The agent's assignment: role, question, scope, the risks and evidence in its bounded context, its deadline, and `earlier_decisions`: what became of its role's five most recent decided proposals, with the decider's reason as `untrusted_reason` (STACK 7). |
| `complete_job` | Job | Closes the job with a summary, what was examined, what was found, and stated confidence. Required even when nothing was proposed. |
| `post_briefing` | Job | A briefing agent's explanation to a person concerned with its job (the scope's owner, an owner above, or whoever holds its breach), with links to the items concerned. Recorded in the outbox and delivered to that person's webhook. |
| `list_jobs` | Read | Platform agent runs: role, scope, status, the agent's report, and the ledger entries written under each. For the risk function and audit. |

### 2.8 Decisions

Added with the decision model (DESIGN 10.5).

| Tool | Tier | Purpose |
|---|---|---|
| `propose_decision` | Write | Record a decision a scope is considering: what it does to the scope's own risks (add, retire, change an estimate) and, optionally, its expected gain as a range. Returns its effect at that scope and every scope above, with warnings where a budget would be strained. With an expected gain, each scope's effect carries a `weighing` from the same simulated years: expected gain, gain in a poor year, the chance the gain falls short of the loss added, and the added loss per unit of gain. Never netted. |
| `decide_decision` | Decide | The scope's owner takes or declines it. Taking it applies the changes and records the effect expected at that moment. Not blocked by a budget. |
| `get_decision` | Read | What it changes, its expected gain, the effect expected when proposed and when taken, and since then the losses on its risks and the gain it brought. |
| `list_decisions` | Read | Decisions in the caller's scopes, newest first. |
| `compare_decisions` | Read | Two to six decisions side by side, each with its expected gain and its effect (and `weighing`) at its scope and above. One not yet taken is evaluated against the register now; one taken, as when taken. Nothing is netted or ranked. |
| `record_decision_outcome` | Decide | The owner records the gain a decision actually brought. Scored against the expected gain at the next calibration. |

### 2.9 The driver network

Added with the driver network (DESIGN 10.6).

| Tool | Tier | Purpose |
|---|---|---|
| `get_horizon` | Read | The longer view of a scope: over 1, 5 and 10 years, the chance of each kind of intangible harm beside what the yearly limit would allow; the expected and tail loss in each of those years beside the yearly money limits, and the running total; the loss to people outside the company in each of those years; for each priced risk the chance it has happened by then; and the drivers involved, whether each is persistent, and how likely each is in each year. It lists the dated changes it counts: risks with a start date, and planned controls with the year each counts from or that it is overdue. Informs only; breaches stay on the 12-month measure. `consequences` lists the scope's risks that another risk raises when it happens, and by what. |
| `get_dependence` | Read | How much of a scope's tail rests on what is said to move together (DESIGN 10.12). `views`: the expected loss and tail with `nothing_shared`, `as_specified`, `with_unnamed_cause` and `all_together`, each also at a further tail (99%). `tail_from_sharing` is the share of the tail that shared causes account for. `causes` ranks each driver and condition two or more risks share by what it `adds` to the tail, with the `record` of confirmed events that say whether it was present. `pairs`, `sharing_nothing` and `incidents` show what moved together in the simulation, what is assumed independent, and what did on the record. Changes nothing; `unnamed_probability` and `unnamed_multiplier` try another unnamed cause. |
| `get_driver` | Read | One driver: its probability in a year, what influences it and what it influences, the risks that depend on it, and the evidence behind its belief step by step. Where controls move it: `moved_by_controls` and `probability_in_a_year_without_them`; where conditions follow it: `conditions_following_it`. |
| `submit_driver_evidence` | Write | Evidence about how likely a driver is. Observed (`{years, occurred}`) applies at once; an observation of one calendar year may give `year`, and those years are the record the driver's links and its staying are scored against (`record` on a risk's link in `get_risk`; `years_on_record` and `stays_record` in `get_driver`; `review_driver_link` and `review_driver_stays` in the risk function's actions). Judged (a likelihood ratio at a threshold probability, or the observations it is worth) applies at once if small and sourced, and otherwise goes to the risk function. The result's `probability_moves` gives the driver's yearly probability before and after (mean, p5, p50, p95); a caller's second proposal from a source while its first waits is refused. `what_if` can try it first. The update agent may use it. |

`list_drivers` now shows, for each driver, whether it is held as a belief, its
influences, and its probability in a year with those influences included.

### 2.10 Conditions inside the company

Added with the first part of phase 6 (DESIGN 10.7). Conditions and their
indicators are set by the risk function in person (`aletheia set-condition`,
`aletheia set-indicator`); readings arrive through `aletheia ingest kris` or
`aletheia ingest readings`, or from a sibling's `readings` feed, whose
offers `list_offered_indicators` shows. A risk links to a condition through its
`conditions` field (`propose_risk`, `propose_risk_change`): what each band
after the first multiplies its frequency by. A control links to a condition
through its `conditions` field (`record_control`): in each band after the
first, the odds it works in a year are multiplied by the condition's shared
figure (`control_odds`, set with `--control-odds`), or by the control's own
where its owner gives one. Tests recorded while a linked condition is
measured in a worse band count their failures at that band's figure, so they
describe the control in the usual band; each records the bands it was run in.

A decision sets a condition with a `set_condition` change (see `what_if`). A
confirmed loss records the band each linked condition was in (`in_bands` in
loss views). Calibration learns each condition's links from losses and tests
in each band and scores them: `get_condition` gives the `learning`, risk and
control rows give the figures `in_use` beside those stated, and a side that
has predicted no better than no link is flagged to the risk function as
`review_condition_links` in `list_my_actions`. Unmet obligations
(`meet_obligations`) are listed for the most critical tier first, and a
system of the first tier that no active risk names is an action for the risk
function (`name_risks_for_system`, DESIGN 10.10). So is a third party in
use that no active risk reaches (`name_risks_for_third_party`), and one
reached by risks in several scopes that share no driver
(`model_third_party_as_driver`, DESIGN 10.11, which carries what the driver
should say). Once a third party's failure is a driver (`third_party`,
`event` and `tolerance` on the driver, DESIGN 10.12), each risk that reaches
it and is not linked is listed for the risk function with what it is linked
to now (`link_risks_to_third_party_driver`); `list_third_parties` gives each
one's `drivers` and `get_driver` whose failure a driver is. A system whose confirmed
outages cost what another tier's price says is `review_system_tier` for the
risk function, and its owner is told; `list_systems` gives the
`tier_evidence`. Each calibration scores every tier's price against what
its systems' outages cost an hour; one whose range has held less often than
it claims is `review_tier_price` for the risk function, and `list_systems`
gives each price's `record`. Readings can be followed from a
publisher's feed by cursor with `aletheia ingest feed`.

| Tool | Tier | Purpose |
|---|---|---|
| `list_conditions` | Read | Conditions in scopes the caller can see, and the band each is measured in now; `stale` when the last reading is older than expected, or its feed has not been read for longer than `ALETHEIA_FEED_STALE_HOURS` (`feed`). |
| `list_feeds` | Read | Each publisher's feed the register reads, when it was last read in full, and whether it is stale. A control's `outside_feed` and a condition's `feed` say the same for what came from one. |
| `list_offered_indicators` | Read | Readings the siblings publish (Nomos's counts of findings, coverage and inventory changes; Horae's anomalies and objectives) that no indicator is registered for: each one's `source_ref`, name, unit, what it `counts`, its last value and time, and its low and high over 90 days. `source` and `match` (a pattern on the identifier) narrow it. For drafting an indicator that names a reading that exists, with thresholds where its values have been (DESIGN 10.9). |
| `list_third_parties` | Read | Pallas's third parties, from its register: id, legal facts, the systems that depend on each, and the active risks the caller can see that reach it, by naming it (`named`), by naming a system that depends on it (`system`), or by reaching a third party that belongs to it (`subsidiary`) (DESIGN 10.11). Each also carries `readings`: what publishers measure about it (Nomos's third-party counts, by `source_ref`), with the indicator registered for each, if any. Ended ones only with `include_ended`. A risk names third parties by these ids in `third_parties`; `list_risks` takes `third_party`. Anyone may read the list. |
| `list_systems` | Read | Nomos's systems, from its catalog feed: id, name, owner, criticality tier, and the active risks and controls the caller can see that name each (DESIGN 10.8). Retired ones only with `include_retired`. A risk (`propose_risk`, `propose_risk_change`) or control (`record_control`) names systems by these ids in `systems`; anyone may read the list. |
| `list_obligations` | Read | Pallas's expected controls (DESIGN 10.8), optionally for one system or only those no control in place meets: statement, frameworks, owner, exception, the latest published result, gaps (missing, deviating, excepted), and the visible controls that meet each. A control names what it meets with `record_control` (`meets`). |
| `get_condition` | Read | One condition: its bands, the band measured now, its indicator and where each band begins, the risks that depend on it with their multipliers, its shared `control_odds` and the controls it weakens, its scope's 12-month measures with the condition held in each band, and `red_line`, the first band (and reading) at which the scope's budget state would change. Where it follows drivers: `follows` (each driver, its odds multiplier, how likely it is this year, and the condition's chances in a year it is present) and `chances_this_year`, with those drivers drawn in the same simulated years. |

A platform agent makes its changes with the write tools above, under a service
identity tied to its job. Every such call is validated and routed by the same
rules as any other, so a platform agent never writes to the register except
through them. The job's ledger record lists every call made under it.

## 3. Selected tools in detail

### 3.1 `submit_evidence`

Input

```json
{
  "risk_id": "risk_8f2c",
  "kind": "judged",
  "summary": "Vendor disclosed a breach of its build system on 12 Nov.",
  "source": {
    "type": "url",
    "ref": "https://vendor.example/advisory-2026-11",
    "observed_at": "2026-11-12"
  },
  "effects": [
    {
      "factor": "frequency",
      "likelihood_ratio": 3.0,
      "threshold": 2.0,
      "reasoning": "A compromised build system raises the chance of a supply-chain attempt reaching us."
    }
  ],
  "confidence": 0.7,
  "rationale": "Bears directly on the supplier-compromise risk.",
  "idempotency_key": "job_41a7:ev:1"
}
```

A likelihood ratio reads: this information is `likelihood_ratio` times as
probable if the factor is at or above `threshold` as if it is below. The
threshold is in the factor's own units: events per year for frequency, a
probability for vulnerability, a typical loss per event for magnitude. A
judged effect may instead say what it is worth:

```json
{ "factor": "frequency", "reasoning": "...",
  "equivalent_observations": { "events": 2, "years": 1 } }
```

For `kind: "observed"`, `effects` carries data the engine can use directly, and
`confidence` is not used:

```json
{ "factor": "vulnerability", "observations": { "trials": 40, "losses": 1 } }
```

Output

```json
{
  "outcome": "proposed",
  "reason": "Moves the scope's tail loss by 3.4%, above the 2% threshold.",
  "proposal_id": "prop_77d1",
  "estimate_moves": {
    "frequency": {
      "unit": "events per year",
      "from": { "mean": 1.9, "p5": 0.6, "p50": 1.6, "p95": 4.1 },
      "to":   { "mean": 2.3, "p5": 0.8, "p50": 2.0, "p95": 4.8 },
      "mean_times": 1.21
    }
  },
  "effect": {
    "scope_id": "scope_platform",
    "eal":  { "before": "1210000", "after": "1236000" },
    "tail": { "before": "6400000", "after": "6618000" },
    "budget_state": { "before": "warning", "after": "warning" }
  },
  "ledger_ref": ["led_0193a"]
}
```

Rules

- Observed evidence returns `applied` at any size.
- Judged evidence returns `applied` only if it is below the materiality
  threshold, changes no budget state, and does not concern an intangible risk.
  Otherwise it returns `proposed`.
- Evidence already recorded from the same source for the same risk is rejected
  as a duplicate. Evidence that shares an origin with earlier evidence must say
  so in `source.derived_from`; it is then not counted as independent.
- The caller's `confidence` (required for judged evidence) scales how far a
  judged effect moves the estimate, and so will the source's calibration weight
  once it exists.
- Everything applied without the owner in the last 30 days counts toward the
  threshold together.

### 3.2 `what_if`

Input

```json
{
  "scope_id": "scope_platform",
  "changes": [
    { "type": "add_control", "risk_id": "risk_8f2c",
      "factor": "vulnerability",
      "effect": { "low": 0.3, "most_likely": 0.5, "high": 0.7, "confidence": 0.9 } },
    { "type": "retire_risk", "risk_id": "risk_1b90" },
    { "type": "move_budget", "from": "scope_data", "to": "scope_platform",
      "tail": "500000" }
  ]
}
```

Change types: `add_risk`, `change_estimate`, `add_evidence`, `driver_evidence`, `retire_risk`,
`add_control`, `remove_control`, `set_condition`, `set_driver`, `set_link`, `remove_link`,
`move_budget`, and `move_risk`. A
decision may use `add_risk`, `change_estimate`, `retire_risk`, `add_control`,
`remove_control` and `set_condition`.

A `set_condition` change (`condition_id`, `band`, `months`, `starts_on`?)
holds a condition inside the company in at least that band for that many
months, from `starts_on` or from when the decision is taken. A decision may
set a condition held by its own scope or one below it. The condition's band
in a simulated year is never lower than a setting that overlaps that year;
after the setting ends the band holds or moves on as the condition's `stays`
says. `get_condition` and `get_risk` list the decisions holding a condition
(`held_by_decisions`).

An `add_evidence` change takes observations, or a judgement in the shape
`submit_evidence` takes (`likelihood_ratio` and `threshold`, or
`equivalent_observations`, with `confidence`), weighed as it would be. A
`driver_evidence` change takes a judgement or observations about a driver
as `submit_driver_evidence` does (`driver_id`, `kind` defaulting to judged,
`likelihood_ratio` and `threshold` or `observations`, `confidence`).

A `set_driver` change (`driver_id`, `probability`) holds a driver at that
chance of being present in a year, whatever is believed of it and whatever
influences it: 1 for the year it happens, 0 for a world without it. A
`set_link` change (`risk_id`, `driver_id`, `link`) puts a link in place of
the risk's own to that driver, or adds one, given as `propose_risk` takes a
link and checked as one is; `remove_link` (`risk_id`, `driver_id`) drops
one. An exogenous risk keeps at least one link, so give its last a
`frequency_multiplier` of 1 to see it without. Under `drivers`, a driver
held shows the share of simulated years it is `present_in_a_year`, before
and after.

Output: for the named scope and each ancestor, the measures and budget state
before and after, and the contributors whose share changed most; and, under
`estimates`, how far each risk given evidence or new ranges moves its own
estimate (as in `submit_evidence`'s `estimate_moves`), and under `drivers`
how far each driver given evidence moves its yearly probability, with how
many risks depend on it. The result is marked
hypothetical and has no `ledger_ref`.

### 3.3 `respond_to_breach`

Input

```json
{
  "breach_id": "br_204",
  "response": "treat",
  "plan": {
    "actions": ["Move build signing to hardware-backed keys"],
    "complete_by": "2027-02-15",
    "expected_effect": { "tail": "-900000" }
  },
  "rationale": "Removes the largest contributor to the excess.",
  "idempotency_key": "br_204:resp:1"
}
```

Output: the breach's new state (`remediating`), the date on which a missed plan
would escalate, and, for `request_budget` or `request_acceptance`, the approval
id and the person it was sent to.

Only the owner of the breached scope, or their agent, may call this. A response
of `request_acceptance` on an intangible limit is addressed to the CEO whatever
the scope's position in the tree.

## 4. Who may call what

| | Read | Write | Decide | Draft | Job |
|---|---|---|---|---|---|
| Owner's agent | own scopes and below | yes | own scopes | yes; the owner commits | no |
| Other employee's agent | scopes they can see | propose and report only | no | no | no |
| Risk function's agent | all | yes | no | thresholds and method only | no |
| Audit's agent | all, including `as_of` | no | no | no | no |
| Discovery agent | job context | `propose_risk`, `search_register` | no | no | yes |
| Update agent | job context | `submit_evidence`, `record_control`, `propose_risk_change`, `report_loss_event` | no | no | yes |
| Calibration agent | job context | `report_loss_event`, `challenge_estimate` | no | no | yes |
| Briefing agent | job context, breaches, explain_change | `post_briefing` | no | no | yes |

Anyone in the company may report a loss event or propose a risk for a scope
they can see; it reaches the owner as a proposal.

## 5. Typical sequences

**An owner's weekly check-in.** `whoami` → `list_my_actions` → `get_scope` →
`explain_change` for the week → `decide_proposal` for each waiting item.

**An update agent's run.** `get_job` → `get_risk` and `get_estimate_history`
for the risks in context → gather evidence from its sources → `submit_evidence`
per finding → `complete_job`.

**A breach.** The briefing agent calls `post_briefing` to the owner. The
owner's agent calls `get_breach`, then `what_if` on candidate treatments, then
`respond_to_breach`. If the response is a request, the parent owner's agent
sees it in `list_my_actions`, calls `draft_acceptance` or
`draft_budget_allocation`, and the parent commits it in the web view.

## 6. Not in this version

- Bulk import. The first register is loaded by a one-off script, not a tool.
- Changing thresholds, harm classes, drivers, and reference classes. These
  belong to the risk function and are edited through the web view for now.
- Subscriptions. Agents poll `list_my_actions`; people are told by
  notifications delivered to their webhook.
