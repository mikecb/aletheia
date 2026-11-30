# Aletheia — Risk Engine Design

Status: draft v0.4 · 2026-11-30

## 1. Summary

Aletheia is a risk engine for a single company. It keeps a quantified, current
picture of the risks inside each business owner's authority, compares that
exposure to a risk budget the owner is accountable for, and escalates when a
budget is breached. Risks and budgets both roll up the organisation, so the same
comparison holds at every level from a team to the board.

The platform is agent-first. Most people reach it through an agent, and the
platform itself calls agents to discover risks, keep them current, and calibrate
the estimates. The risk model is the first of several models; decision and world
models are expected to follow on the same core.

## 2. Goals and non-goals

Goals

1. **Inform.** Every owner can see the risks within their authority, what drives
   them, and how they have changed.
2. **Hold accountable.** Every owner has a budget in money, and their exposure is
   measured against it continuously.
3. **Escalate.** A breach demands a response from the owner and moves up the
   hierarchy when it is not resolved within their authority.
4. **Aggregate.** Exposure and budgets roll up consistently at every level.
5. **Stay honest.** Estimates are scored against what actually happens, and
   sources that are poorly calibrated carry less weight.

Non-goals (for now)

- Blocking business actions. The engine informs and escalates; it does not gate
  deploys, spend, or contracts.
- Compliance management: control attestations, audit checklists, policy
  libraries. Controls appear only as things that change a risk estimate.
- Multi-tenancy. One company, deployed internally.
- Trading-book market risk or regulatory capital calculation.

## 3. Principles

- **Money, as a distribution.** Every risk is a loss distribution in the
  company's reporting currency over a rolling 12-month horizon. Ordinal scores
  and heat maps are not used, because they cannot be summed against a budget.
  The one exception is intangible risk (5.4), which is limited by probability
  rather than priced.
- **One accountable owner per risk.** Shared concern is modelled as apportioned
  loss, not shared accountability.
- **Authority bounds everything.** An owner, and any agent acting for them, can
  only see and change what lies within their scope.
- **Evidence or it did not happen.** Every estimate change carries its evidence,
  its author (human or agent), and a rationale.
- **Nothing is overwritten.** The record is append-only, so the engine can
  always answer "what did we believe when that decision was made?"
- **Agents propose; authority decides.** Agents may apply small, well-evidenced
  updates. Anything material, and every acceptance of risk, is a human decision.

## 4. Core concepts

| Concept | Meaning |
|---|---|
| **Scope** | A node in the company's scope tree: company, division, function, product, team. The unit that holds a budget. |
| **Owner** | The person accountable for a scope. Exactly one per scope. |
| **Risk** | A loss scenario: something of value, something that can harm it, and the resulting loss. Owned by one scope. |
| **Origin** | *Endogenous* (arises from the company's own conditions or decisions) or *exogenous* (arises outside it). |
| **Intangible risk** | A risk whose central harm the company will not price, such as loss of life or loss of licence. Limited by probability, not money. |
| **Driver** | A shared uncertain factor that several risks depend on, e.g. a recession, a regional outage, a regulatory change. |
| **Estimate** | The current quantified belief about a risk's frequency and magnitude, with its evidence. |
| **Control** | Something that reduces a risk's frequency or magnitude. |
| **Exposure** | The loss distribution of a scope: all risks it owns plus all risks in its descendant scopes. |
| **Budget** | The limits on a scope's exposure, set by the parent scope's owner. |
| **Response** | What the owner does about a risk: treat, transfer, avoid, or accept. |
| **Loss event** | Something that actually happened (or nearly did), recorded with its real cost. |
| **Proposal** | A suggested change to the register awaiting an owner's decision. |

### 4.1 Scope tree

Aletheia keeps its own scope tree. It is seeded from the HR system or directory
and then edited, because the tree that matters for risk is not always the
reporting chart: products, legal entities, and shared services often need their
own nodes. The tree is strictly a tree (one parent per scope), which is what
makes aggregation unambiguous.

A risk that affects several scopes still has one owning scope. Its loss may be
*apportioned* across scopes by fixed shares that sum to 1 (for example a
platform outage owned by Infrastructure, with loss apportioned to the product
lines that lose revenue). Apportioned loss counts against the receiving scope's
exposure; accountability for treating the risk stays with the owner.

### 4.2 Endogenous and exogenous risk

Both origins count against the budget. The distinction matters in three places:

- **Discovery.** Endogenous risks are found by looking inward at decisions,
  changes, and conditions (a launch, a re-org, a dependency, a backlog of
  unpatched systems). Exogenous risks are found by watching outside signals.
- **Levers.** For an exogenous risk the owner usually cannot change how often
  the threat arises, only the company's susceptibility and the size of the loss.
- **Accountability.** When exposure moves, the engine attributes the movement
  to its cause: the owner's own decisions, a change in the outside world, or a
  revised estimate. A breach caused by an outside shift is still a breach, but
  it is a different conversation from one caused by the owner's choices.

Endogenous risks link to the decision or condition that produced them.
Exogenous risks link to one or more drivers.

## 5. Quantification

### 5.1 Risk model

The model follows the Open FAIR taxonomy, generalised beyond information risk:

```
Risk
├── Loss event frequency
│   ├── Threat event frequency   (how often the threat acts)
│   └── Vulnerability            (probability an attempt becomes a loss)
└── Loss magnitude
    ├── Primary loss             (direct: response, replacement, lost output)
    └── Secondary loss           (others' reactions: fines, claims, lost customers)
```

Each factor is a distribution, not a point. Estimators give a calibrated range
(low, most likely, high, with a stated confidence) and the engine fits a
distribution to it. An estimate may be given at any level of the tree: frequency
directly where loss data exists, or the deeper factors where it does not.

Controls act on named factors: a preventive control lowers vulnerability, a
detective or responsive control lowers magnitude. A control's effect is itself
an estimate with evidence, so a control that has stopped working shows up as
rising exposure.

Non-financial harm that the company is willing to price (most reputational and
regulatory harm) is translated to money through secondary loss. Harm it will
not price is handled as intangible risk (5.4).

### 5.2 Simulation

Exposure is computed by Monte Carlo simulation. Each trial is one possible next
12 months:

1. Sample every driver once for the trial.
2. For each risk, sample frequency and magnitude conditional on its drivers,
   giving that risk's loss in that trial.
3. Apportion the loss to scopes.

Every risk therefore yields a vector of per-trial losses, and all vectors share
the same trials. This is the central design choice for aggregation: **the
exposure of any scope is the element-wise sum of the vectors beneath it.**
Dependence between risks comes from shared drivers rather than from a
correlation matrix nobody can estimate, and it is preserved automatically at
every level of the roll-up.

Trials use fixed seeds so that a re-run with unchanged inputs gives an unchanged
answer, and a changed input changes only what depends on it.

### 5.3 Measures

Two measures are taken from each scope's exposure:

- **Expected annual loss (EAL)**: the mean. It adds exactly up the tree.
- **Tail loss**: expected shortfall at 95%, i.e. the average loss in the worst
  1-in-20 years. The level is the same for every scope, which aggregation
  requires.

Expected shortfall is used rather than value-at-risk because it is subadditive:
a parent's tail loss is never more than the sum of its children's. Value-at-risk
lacks this property, which would let a scope appear to reduce risk by splitting
it across children.

For any scope the engine also reports each risk's *contribution* to the tail
(its average loss in the scope's worst years). Contributions sum to the scope's
tail loss, so an owner can see exactly which risks are consuming the budget.

### 5.4 Intangible risk

Some harms should not be traded against money: a death or serious injury, loss
of a licence to operate, a grave ethical or legal breach. Pricing them would let
an owner offset them with savings elsewhere in the budget, which is the wrong
incentive. These are modelled as **intangible risks**.

- **Classes.** There are three to start with:
  - *Life and safety*: death or serious injury to employees, customers, or the
    public.
  - *Licence to operate*: loss or suspension of a licence, certification, or
    regulatory permission the business cannot run without.
  - *Integrity*: a serious legal or ethical breach by the company itself, such
    as fraud, corruption, or deliberate deception of customers or regulators.

  The risk function maintains the list and keeps it small; anything that can
  reasonably be priced should be. Large-scale exposure of personal data was
  considered and left out: it is priced through secondary loss.
- **Estimate.** An intangible risk has a frequency estimate, built from the same
  factors and evidence as any other risk, and a harm class in place of a loss
  magnitude.
- **Measure.** For each scope and class, the engine reports the probability of
  at least one such event in the next 12 months. It is read from the same
  trials as everything else (the share of trials in which any event of that
  class occurs in the scope's subtree), so shared drivers are respected.
- **Aggregation.** The probability of at least one event in a parent is never
  more than the sum of its children's probabilities, so intangible limits roll
  up under the same invariant as money budgets (6.2).
- **No offsetting.** Intangible limits are separate from the money limits and
  from each other. Headroom in one cannot be spent in another.
- **Money still counts.** The priceable consequences of the same event (fines,
  claims, lost revenue, response cost) are modelled as ordinary loss and count
  against the money budget.

## 6. Budgets

### 6.1 Shape

A budget belongs to a scope for a year and is set with the annual plan. It is
reviewed formally each quarter and may be reallocated at any time under the
rules in 6.2. Exposure always looks forward 12 months, whatever the date.

A budget has these limits:

- an **EAL limit**,
- a **tail limit**,
- a **single-risk limit**: the largest tail loss any one risk may carry within
  the owner's authority. A risk above it is escalated even if the scope is
  within budget overall, and
- an **intangible limit** per harm class: the highest acceptable probability of
  at least one event of that class in the period. A scope with no business
  reason to carry a class has a limit of zero, so any such risk found there is
  escalated at once.

### 6.2 Allocation

Budgets are set top-down. The board or CEO sets the company budget, grounded in
risk appetite and bounded by risk capacity (what the company could absorb and
survive). Each owner allocates their budget across child scopes and may hold a
**reserve** for risks they own directly and for later reallocation.

Invariant, for the EAL, tail, and intangible limits:

```
sum(child budgets) + reserve  <=  parent budget
```

Because EAL is additive and tail loss is subadditive, this guarantees that if
every child is within budget, the parent is too. For the tail this is
conservative: diversification means the parent usually has headroom the
children cannot see. That headroom is the parent's to reallocate.

A parent may not allocate more than it holds on the strength of expected
diversification. That would rest on the engine's estimate of how independent
the child scopes are, which is the least trusted part of the model early on.
The rule is to be revisited once the world model (10.4) supplies dependence
between scopes that is measured from data rather than assumed.

Moving budget between sibling scopes requires the approval of their common
parent's owner. An owner can always reallocate among their own children.

### 6.3 States

| State | Condition (any limit) | Effect |
|---|---|---|
| Within | below warning threshold | none |
| Warning | at or above 80% of a limit | owner informed |
| Breached | above 100% | response required, escalation clock starts |

A change of state on a money limit must persist for 3 days before it takes
effect, so that sampling noise and minor estimate churn do not make budgets
flap. A breach of an intangible limit takes effect immediately.

### 6.4 Re-organisation

When scopes are moved, split, or merged mid-year, budget follows the risks:
each risk carries budget to its new scope in proportion to its contribution to
the old scope's measures. Open breaches and accepted excesses transfer to the
new owner, who must reconfirm the response within the normal deadline. History
stays attached to the risks, so it survives any change to the tree.

### 6.5 Default thresholds

These are starting values; the risk function may tune them.

| Setting | Money limits | Intangible limits |
|---|---|---|
| Warning level | 80% of limit | 80% of limit |
| Confirmation before a state change | 3 days | none |
| Owner's response deadline | 10 business days | 2 business days |
| Parent informed | on escalation | immediately |
| Agent auto-apply (8.3) | change moves a scope's measures by under 2% | never; always a proposal |

## 7. Breach and escalation

When a scope is breached, the engine opens a breach record and notifies the
owner with the cause: which risks moved, by how much, and whether the movement
came from a decision, an outside change, or a revised estimate.

The owner must respond within the deadline in 6.5. The available responses are:

- **Treat**: commit to controls or changes, with a date and an expected effect.
  The breach stays open, in a "remediating" state, until exposure returns within
  budget.
- **Transfer**: insure or contract the risk away.
- **Avoid**: stop the activity.
- **Request budget**: ask the parent for reallocation or reserve.
- **Request acceptance**: ask the parent to accept the excess for a fixed term.

An owner cannot accept their own breach. Acceptance above a budget always comes
from the level above, always expires, and is recorded with the accepting
person's name. Acceptance above an intangible limit is reserved to the CEO, for
a fixed term, and every such acceptance is reported to the board.

Escalation to the parent owner happens when:

- the owner does not respond by the deadline,
- the owner requests budget or acceptance,
- a remediation plan misses its date, or
- a single risk exceeds the single-risk limit.

Escalation then repeats at each level. Separately, a breach low in the tree
raises the exposure of every ancestor, so a large enough breach will trip
ancestor budgets directly without waiting for the clock.

The engine itself never blocks anything. Its force comes from the required
response, the named acceptance, and the permanent record.

## 8. Agents

### 8.1 Two directions

**Agents call the platform.** Every capability is exposed as a typed tool
interface (Model Context Protocol is the intended carrier) and there is no
feature that only a human UI can reach. A person's agent can ask "what is in my
budget, what changed this week, what do I owe a response on?", file a risk, or
draft a breach response.

**The platform calls agents.** The engine runs agents as jobs, on a schedule or
in response to events:

| Role | Triggered by | Produces |
|---|---|---|
| **Discovery** | schedules; new decisions, changes, vendors, incidents; outside signals | proposed new risks |
| **Update** | new evidence; stale estimates; control status changes; driver movement | revised estimates |
| **Calibration** | loss events; period close | scores for each estimator; adjusted source weights; flagged estimates |
| **Briefing** | state changes; breach deadlines; an owner's question | explanations and notifications for people |

### 8.2 Contract

A platform-invoked agent receives a bounded context (the scope, the relevant
risks, the evidence, the question) and returns a structured result: proposed
changes, the evidence for each, and a stated confidence. It does not write to
the register directly. The engine validates the result and then routes it.

### 8.3 Autonomy tiers

| Tier | Applies when | Handling |
|---|---|---|
| **Auto-apply** | an existing priced risk's estimate changes, evidence is attached, the effect on the scope's measures is below the materiality threshold (6.5), and no budget state changes | applied at once, logged, visible in the owner's digest, reversible |
| **Proposal** | a new risk, a retired risk, any change to an intangible risk, a change above the materiality threshold, or any change that would move a budget state | waits for the owner to accept, amend, or reject |
| **Human only** | accepting risk, setting or moving budgets, changing the scope tree, changing thresholds | agents may draft; only a person with authority may commit |

Many small auto-applied changes in one direction are summed over a window and
treated as one change, so the threshold cannot be passed in slices.

Proposals that sit unanswered are themselves reported, and a stale estimate is
marked as such wherever it is shown.

### 8.4 Identity and safety

- Every agent has its own identity and acts on behalf of a principal: a person,
  or the platform in a named role. It can never do more than its principal.
- Evidence gathered from documents, tickets, and the web is untrusted data. It
  can support an estimate but is never treated as an instruction.
- Every agent action records the agent, its principal, its inputs, and its
  output, so any number in the register can be traced to how it was produced.

## 9. Calibration

An estimate is a forecast, and forecasts can be scored.

- **Loss events** and near misses are recorded against the risks they belong
  to, with actual cost. An event that matches no risk is a discovery failure and
  is reported as one.
- **Scoring.** Frequency forecasts are scored with a proper scoring rule
  against what occurred. Ranges are scored for coverage: a 90% range should
  contain the outcome about 90% of the time.
- **Per-source weights.** Each estimator, human or agent, accumulates a
  calibration record. Poorly calibrated sources are weighted down when estimates
  are combined, and consistently overconfident ranges are widened.
- **Sparse data.** Most individual risks never occur in a given year, so
  calibration pools across similar risks and leans on near misses, leading
  indicators, and outside loss data rather than waiting for each risk to happen.
- **Model checks.** At the scope level, realised annual loss is compared with
  the predicted distribution over time.

Calibration results are visible alongside the estimates they concern, so that a
budget number comes with an indication of how far it can be trusted.

## 10. Record and architecture

### 10.1 The ledger

All state changes are appended to a ledger: risks, estimates, evidence,
budgets, responses, breaches, proposals, agent runs, loss events. Each entry
has the time it was recorded and the time it is effective from. Current state is
derived from the ledger, and any past state can be reconstructed.

This gives audit a complete trail, lets accountability be judged against what
was known at the time, and gives calibration the forecasts it needs to score.

### 10.2 Components

```
            people's agents          platform-invoked agents
                   │                          ▲   │
                   ▼                          │   ▼
            ┌───────────────────────────────────────────┐
            │      Tool interface  ·  authority check    │
            └───────────────────────────────────────────┘
                   │                          │
     ┌─────────────┼──────────────┬───────────┼────────────┐
     ▼             ▼              ▼           ▼            ▼
  Register     Simulation      Budget     Escalation    Agent
  (scopes,     (trials,        (limits,   (breaches,    orchestrator
   risks,       roll-up,        states)    deadlines,   (jobs, routing,
   estimates)   contributions)             routing)      autonomy tiers)
     └─────────────┴──────────────┴───────────┴────────────┘
                              │
                           Ledger
                              │
              connectors: directory/HR, incidents,
              change and decision records, outside signals
```

The design is stack-neutral; implementation choices are deferred to a later
document.

### 10.3 Roles

The familiar three lines map directly:

1. **Owners** hold budgets and respond to breaches.
2. **The risk function** owns method: the taxonomy, thresholds, confidence
   level, driver catalogue, and oversight of calibration. It can challenge any
   estimate but does not own the risks.
3. **Audit** has read access to the whole ledger.

### 10.4 Extension to other models

The risk model is one consumer of the core (scope tree, authority, ledger,
agents, drivers). Two seams are kept deliberately open:

- **Drivers** are the join with a future **world model**: today they are
  estimated distributions; later a world model can supply them, with the risk
  model unchanged. Better-grounded drivers also mean better-measured
  dependence between scopes, which is the precondition for allowing
  diversification credit in budget allocation (6.2).
- **What-if evaluation** is the join with a future **decision model**: the
  simulation can already evaluate a hypothetical change to the register, which
  is what a decision model needs in order to show a decision's marginal effect
  on exposure and budget before it is taken.

## 11. Phasing

1. **Core.** Scope tree, register, ledger, simulation, roll-up, budgets and
   states, tool interface. Risks entered by hand or by a person's agent.
2. **Accountability.** Breach records, responses, escalation, acceptance,
   attribution of exposure changes.
3. **Platform agents in one pilot domain.** Discovery and update agents with
   connectors for that domain; autonomy tiers. The pilot domain is cyber and
   technology, since FAIR practice and loss data are most mature there.
4. **Calibration.** Loss events, scoring, source weights.
5. **Breadth.** Further domains; decision and world models.

## 12. Decisions taken

| Question | Decision |
|---|---|
| Budget unit | Money, as a loss distribution |
| First-version coverage | Domain-agnostic core; pilot domain is cyber and technology |
| Unpriceable harm | Intangible risk category, limited by probability per harm class |
| Intangible harm classes | Life and safety; licence to operate; integrity |
| Acceptance above an intangible limit | CEO only, fixed term, reported to the board |
| Intangible breaches | Immediate effect, 2-business-day response, parent informed at once |
| Tail confidence level | 95% expected shortfall |
| Upside | Out of scope; budgets are loss-only until the decision model |
| Budget period | Annual, reviewed quarterly, forward-looking 12-month exposure |
| Re-orgs | Budget follows the risks; breaches and acceptances transfer and are reconfirmed |
| Default thresholds | Moderate (see 6.5) |
| Force on breach | Inform and escalate; never block |
| Agent autonomy | Tiered by materiality |
| Deployment | One company, internal |
| Org model | Own scope tree, seeded by sync |
| Budget setting | Top-down; parent approves reallocation |
| Diversification credit | Not allowed for now; child budgets plus reserve never exceed the parent's. Revisit once the world model gives measured cross-scope dependence |
| Stack | Not chosen in this document |

## 13. Open questions

None outstanding at the design level. Upside and return are deferred to the
decision model; diversification credit is deferred until the world model
supplies measured dependence between scopes. The next document should choose
the implementation stack and specify the tool interface.

## 14. References

- The Open Group, *Open FAIR*: Risk Taxonomy (O-RT) and Risk Analysis (O-RA)
  standards. Source of the frequency and magnitude decomposition.
- FAIR Institute, *FAIR-CAM* (Controls Analytics Model). How controls act on
  risk factors.
- ISO 31000:2018, *Risk management — Guidelines*; ISO Guide 73. Process and
  the treat / transfer / avoid / accept vocabulary.
- COSO, *Enterprise Risk Management — Integrating with Strategy and
  Performance* (2017). Risk appetite, tolerance, and capacity.
- IIA, *Three Lines Model* (2020).
- D. Hubbard and R. Seiersen, *How to Measure Anything in Cybersecurity Risk*.
  Calibrated estimation and the case against ordinal scoring.
- D. Tasche, "Capital Allocation to Business Units and Sub-Portfolios: the
  Euler Principle" (arXiv:0708.2542); C. Acerbi and D. Tasche, "Expected
  Shortfall: a natural coherent alternative to Value at Risk"
  (arXiv:cond-mat/0105191). Subadditivity and tail contributions.
