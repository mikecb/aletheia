# Aletheia — Risk Engine Design

Status: draft v0.29 · 2026-12-01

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
  The one exception is intangible risk (5.5), which is limited by probability
  rather than priced.
- **Beliefs, updated by evidence.** Every estimate is a belief held with stated
  uncertainty. It starts as a prior and is updated by Bayes' rule whenever new
  information or an actual loss arrives, at any time, not on a review cycle.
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
| **Driver** | A shared uncertain condition that several risks depend on. It may be outside the company (a recession, a regional outage, a regulatory change) or inside it (a major migration in flight, a team below strength). |
| **Indicator** | A key risk indicator: a measurement of a condition inside the company, read regularly, that sets the condition's current state. |
| **Estimate** | The current belief about a risk's frequency and magnitude: a prior, updated by each piece of evidence since. |
| **Evidence** | An observation that bears on an estimate: a loss, a near miss, a control test, an outside signal, a quiet period. |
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
  to its cause: the owner's own decisions, a change in the outside world, or new
  information about a risk that was already there. A breach caused by an outside shift is still a breach, but
  it is a different conversation from one caused by the owner's choices.

Endogenous risks link to the decision or condition that produced them.
Exogenous risks link to one or more drivers. A condition inside the company
that several risks share is held as a driver too (10.7), and a movement it
causes is attributed to the scope that owns it, not to the outside world.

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
distribution to it, which serves as the prior (5.2). An estimate may be given at any level of the tree: frequency
directly where loss data exists, or the deeper factors where it does not.

Controls act on named factors: a preventive control lowers frequency or
vulnerability, a detective or responsive control lowers magnitude. A control's
effect is itself an estimate with evidence, so a control that has stopped
working shows up as rising exposure.

A control carries two beliefs: how much of its factor it removes when it
works, and how reliably it works. Tests of the control update the second. In
each simulated year the control either works or does not.

- A control that is **new** lowers the risk from the day its owner accepts it.
- A control that was **already in place** when the risk was estimated is in
  the estimate already. Recording it changes nothing until its reliability
  moves away from where it started; then exposure rises or falls with it.
- Observations are made with controls in place, so they are scaled before they
  update the risk itself: a quiet year behind a control that halves the rate
  is worth half a year of evidence about the rate, and a loss that got through
  a control on its size was a larger loss without it.
- A stated reliability counts for at most 20 tests, so that real test results
  soon outweigh a confident claim.
- Recording, changing, or removing a control goes to the risk's owner. Test
  results are observations and apply at once.
- A control can be **checked outside the register**. Where a system such as
  Nomos evaluates a control continuously, the control names it there
  (`outside_ref`), and that system's results are counted as its tests. A
  result is a state that holds until it changes, not a test, so one test is
  counted per system and week: passed if the control conformed throughout,
  failed if it deviated at any point, and none if it could not be evaluated
  for any part of the week. Naming it is a change to the control, and goes
  to the risk's owner like any other.
- A control can **affect another risk** while it is in place: a defence
  against one thing can make another more likely. It names the risks it
  affects and by how much; the effect applies as far as the control is in
  place, and comes and goes with it. Whoever proposes the control is shown
  whose risk it changes, and that risk's owner sees the control named on
  their risk. A control that **raises** a risk in another scope needs that
  scope's owner to accept it as well: it takes effect only when every owner
  it affects has accepted, and any one of them can refuse. If they disagree,
  the owner of the lowest scope above them all can settle it either way.

Non-financial harm that the company is willing to price (most reputational and
regulatory harm) is translated to money through secondary loss. Harm it will
not price is handled as intangible risk (5.5).

### 5.2 Belief and updating

Estimates are Bayesian. Each factor of each risk carries a distribution that
expresses what is currently believed about it and how firmly.

**Priors.** A new risk starts from a prior. In order of preference it comes
from a reference class (outside loss data, industry base rates, similar risks
already in the register), adjusted by a calibrated range from an estimator. A
prior with little behind it is wide, and says so.

**Updating.** Evidence updates the prior to a posterior, which becomes the prior
for whatever arrives next. Updates happen when the evidence arrives. Evidence
includes:

- an actual loss, with its cost;
- a near miss, which informs threat frequency and vulnerability separately;
- a control test or failure;
- movement in a driver or another outside signal;
- outside loss data for the same reference class; and
- the passage of time without a loss, which is evidence too and is applied
  automatically.

**Two kinds of update.**

- *Observed* evidence has a likelihood the engine can compute directly: counts
  of events over a period update a frequency, observed costs update a
  magnitude, test results update a control's effect. The arithmetic is
  mechanical.
- *Judged* evidence (a threat report, a vendor's financial trouble, a new
  regulation in draft, a penetration test, whose attempts are not
  independent trials) has no ready-made likelihood. Someone must judge how much
  more probable the evidence is under one state of the world than another. This
  is the judgement agents are mostly called on to make, and it is recorded with
  its rationale.

Each source's judgements are weighted by its calibration record (section 9).

**Pooling.** Most risks have little data of their own. Similar risks share
strength: a risk's estimate is drawn toward its reference class when its own
evidence is thin and moves away as its own evidence accumulates.

- A reference class is the risks that name it and have the same shape: a
  frequency of attempts or of losses, a rate that needs a driver or not.
- Only what was observed on the other members counts: events over years for
  frequency, attempts and losses for vulnerability, costs for magnitude. A
  judgement on one risk is not evidence about another.
- The members' rates are taken to come from one population. The class pulls
  as hard as its members agree: members with very different records leave it
  weak, many that agree make it strong.
- The class's belief and the estimator's ranges are combined as two bodies of
  evidence, so the starting frequency rests on both. Evidence on the risk
  itself then accumulates on top, and the class matters less and less.
- It happens when a starting prior is set (a new risk, or a restated
  range, for the factors restated) and is recorded with the prior, so an estimate is still a pure
  function of its prior and its evidence: a later change to the class does
  not reach back by itself. A risk is never pooled with its own record.
- When the class has changed since (members gained or lost, a member's
  record grown, outside data recorded or withdrawn), the risk says so, and
  anyone who can see it may propose **re-pooling**. Its owner decides. The
  estimator's own stated belief is kept and pooled with the class as it is
  when the owner accepts; the risk's evidence then counts on top as before.
  The estimate stays the estimator's.
- Each factor pools on its own: a class whose members have recorded costs
  but no counts informs the typical loss and not how often. For magnitude
  the class informs the typical loss; the spread of a single loss stays the
  estimator's.
- A class may also carry **outside data**, recorded by the risk function:
  an industry count of events over many firm-years, of losses among
  attempts, or the median and 90th percentile of many firms' losses, with
  its source and a relevance between 0 and 1 for how far the firms counted
  are like this company. A figure pooled across many firms says where the
  class's centre is, not how much firms differ, so it moves the centre only
  (weighted by its relevance) and leaves how alike members are to the
  members. A class with outside data pools from its first risk; with no
  members of its own it pulls only weakly, since nothing yet says how far
  this company may sit from the industry. A count over all years applies
  only to risks that need no driver, and only if it counts what their
  frequency counts. Recording or withdrawing it changes new starting
  estimates, never ones already made.
- Classes are matched by name, so the same population can be split by
  wording ("ransomware" and "ransomware attacks on file servers"). The
  register **suggests** classes by similarity: asked with a draft risk, it
  ranks the classes in use by how alike their names and members' titles and
  descriptions are to it, and a proposed risk whose class is new is told of
  any that are close. Similarity only suggests; the class a risk names is
  still the estimator's choice and the owner's to amend.
- The risk function may **merge** classes found to be one population. A
  merged name leads to the class it was merged into, for risks already
  naming it and ones that name it later, and its outside data moves with it
  unless the class kept already has some for that factor. Like any change to
  a class, a merge does not reach back by itself: risks whose class has grown
  say so and can be re-pooled.
- The same matching finds **risks that may be counted twice**. A scenario
  described twice, in different words or by different people, adds its loss
  to the scope twice. A proposed risk is told of the risks and pending
  proposals its proposer can see whose title and description read like it,
  and the owner deciding is shown the same from where they stand. Among
  risks already accepted, pairs that read alike are listed on the scope and
  put to the owner of either. Two answers are possible: retire one as a
  duplicate of the other, which records which risk stays and leaves the
  retired risk's evidence, controls and losses with it to be submitted again
  where they apply, since moving them silently could count them twice in
  turn; or say they are different, which is recorded with the reason and
  stops the pair being offered. Words alone decide what is offered, so
  nothing is merged or retired by the engine.

**Uncertainty counts as exposure.** The simulation draws from the full
posterior, so not knowing is itself part of the loss distribution. A thinly
evidenced risk has a fatter tail and uses more budget than the same risk well
understood. Gathering evidence is therefore a legitimate way to bring exposure
down, and the engine can show an owner where it would help most.

**Discipline.**

- Each piece of evidence is applied once. The ledger records the prior, the
  evidence, the likelihood used, and the posterior, so any estimate can be
  replayed from its starting prior.
- Evidence from sources that share an origin is not counted as independent.
- Evidence that is later corrected or withdrawn is reversed by replaying the
  chain without it, not by a compensating guess.
- An owner can challenge a prior or a judged likelihood, but cannot decline an
  observed update. An owner may withdraw a judgement from one of their risks
  at any time, whoever made it and whether or not it was applied without them;
  the estimate becomes what it would have been without it.

### 5.3 Simulation

Exposure is computed by Monte Carlo simulation. Each trial is one possible next
12 months:

1. Sample every driver once for the trial.
2. For each risk, draw its factors from current belief, then sample frequency
   and magnitude conditional on its drivers, giving that risk's loss in that
   trial.
3. Apportion the loss to scopes.

Every risk therefore yields a vector of per-trial losses, and all vectors share
the same trials. This is the central design choice for aggregation: **the
exposure of any scope is the element-wise sum of the vectors beneath it.**
Dependence between risks comes from shared drivers rather than from a
correlation matrix nobody can estimate, and it is preserved automatically at
every level of the roll-up.

Trials use fixed seeds so that a re-run with unchanged inputs gives an unchanged
answer, and a changed input changes only what depends on it.

*Built since (2026-12-11):* dependence also runs from one risk to another.
Many risks follow others: a breach brings regulatory action, an outage brings
customer loss, labour displacement brings backlash. Folding the consequence
into the first risk's magnitude loses its owner, its controls and its harm
class, so it stays a risk of its own and the first risk says it raises it
(`raises`: the other risk, a frequency multiplier, and how many following
years it lasts).

- **In the trials where it happens.** A risk is simulated after the risks
  that raise it. In a trial where a cause happens, the consequence's
  frequency is multiplied for the rest of that simulated year: the first of
  the cause's events falls at a moment drawn for it, and the multiplier
  applies to the share of the year left. In a trial where the cause does not
  happen, the consequence is exactly as it was. Over the horizon it stays
  raised, for whole years, for as many following years as the link states.
  A cause that is irreversible, or has not started, raises nothing in the
  years it cannot happen.
- **No circles.** Nothing may, through the risks it raises, raise itself;
  such a link is refused when proposed and again when decided.
- **Whose decision.** The link is part of the cause, so it is changed like
  any other part of that risk, by its owner. Making another owner's risk
  likelier needs that owner's acceptance too, as a control's side effect
  does; lowering or ending it does not.
- **What each owner sees.** The consequence's owner sees what raises it, who
  owns that, how often it happens, and what their risk would be on its own
  (`get_risk`: `raised_by`, `events_per_year_on_its_own`), without being
  shown a risk in a scope they cannot see. The horizon lists the
  consequences among a scope's risks.
- **Not yet.** A quiet year on a consequence is not scaled for whether its
  cause happened, as it is for controls and conditions, and the multiplier
  is stated, not learned from the record.

The order of a simulated year is now: the drivers, each after the drivers
that influence it and the controls that move it (10.6); the conditions inside
the company, each after the drivers it follows (10.7); then the risks, each
after the risks that raise it.

### 5.4 Measures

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

**What the register does not contain.** A register describes the risks
someone thought of. So that the absence of a risk is not read as its absence,
a scope carries an allowance: a share added to its money measures and to its
intangible probabilities, set by the risk function for the company or for a
scope, and inherited downward. It counts against budgets like the rest. It is
shown apart and belongs to no risk, so what the risks contribute falls short
of the whole by exactly the allowance. The scope's own record suggests a
figure, the loss that matched no risk against the loss that matched one, and
says of itself that it counts surprises of kinds already met and cannot size
what has never happened.

**Loss to others.** A company's register counts the company's losses. Harm to
people outside it appears only as far as it comes back, as a fine or lost
business, and most of it does not. A risk can therefore state what one event
costs others. It is simulated for the same events as the company's own loss,
rolled up the scope tree in the same way, and shown beside it: "this costs us
this much, and others this much". It is never added to the company's loss and
no limit applies to it. The engine shows it to owners and to whoever sets
budgets; what the company does about it is not the engine's to decide. A loss
can be recorded with what it cost others as well as what it cost the company,
and once a person confirms it, that updates what the risk is believed to cost
them, as the company's own costs update its own. The longer horizon carries
it too: the loss to others in each of years 1, 5 and 10, and in total.

### 5.5 Intangible risk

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

  *Built:* the list is the risk function's to change. A class has an id, a
  name, a description, and whether harm of its kind usually cannot be undone,
  which is the default for a new risk in it (the stress test in
  `docs/ai-risk-test.md` needed a class for loss of freedom). A member defines
  or revises one in person (`aletheia set-harm-class`), or commits one an
  agent prepared (`draft_catalogue_change`). A risk may name, and a budget
  may hold a limit for, only a class that is defined. A class is retired only
  when no active risk is in it and no budget holds a limit for it: its risks
  are moved first (`propose_risk_change` sets `harm_class`, decided by the
  owner), so no measure or breach changes meaning under its owner.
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

### 5.6 The longer horizon

Every measure above is about the next 12 months. Some dangers build over
years: a technology that will exist sooner or later, a law making its way
through a legislature, a slow loss of the licence to operate. For these the
12-month figure is correct and misleading at once, because the chance of the
thing ever happening is much larger than the chance of it happening this year.

The horizon view reports what a scope's position adds up to over **1, 5 and 10
years**: for each intangible harm class, the chance of at least one event by
then; for money, the loss in each of those years and in total.

- **A year at a time.** The simulation is carried forward one year after
  another. What is believed about a rate or a probability is drawn once per
  trial and holds for all its years, so being wrong about a rate is wrong every
  year. What happens in each year is drawn afresh.
- **Persistent drivers.** A driver can be marked as one that stays once it is
  present. Its probability is then the chance of it arriving in a year in which
  it has not yet. Nothing about the next 12 months changes; over ten years the
  risks that depend on it spend most of their time in the raised state.
- **A chance that changes by year.** Some conditions are unlikely now and
  likelier later. A driver can carry a table of its yearly chance from each
  later year on, or, if it is persistent, the curve a survey would publish:
  the chance it has arrived within five years, within ten. Evidence on the
  driver moves the later years with the first, by the same change in odds.
- **Dated changes.** Two things can carry a date. A risk can have a start
  date, for something that cannot happen before a rule takes effect or a
  deadline passes: it is in the register from the day it is accepted, counts
  in the horizon from the year its date falls in, and joins the 12-month
  measures when the date comes, which the engine records. A control can be
  planned for a date: it lowers nothing today, the horizon counts it from the
  first full year after its date, and its owner records it as in place when it
  is. A plan can be recorded as part done: that share lowers the risk today,
  in the 12-month measures too, and the rest counts when the plan is due. A
  plan whose date has passed without being recorded as in place is overdue:
  what was done still counts, the rest does not, and the horizon says so. A
  plan can be delivered in steps, each a date and the share to be done by
  then: the horizon counts each step from the first full year after its
  date, as it does the plan's own date. A step whose date passes with less
  done than it promised is late, and is treated as the plan's due date would
  be: what was done still counts, nothing from that step on does, and the
  risk's owner is asked to record progress or move the dates. A slipped step
  is the earliest sign a plan's later dates are doubtful too, so it is not
  left to flatter the years after it. Both are placed so as not to flatter, the risk at
  the earlier edge of its year and the control at the later.
- **Banked exposure.** For some risks the thing at risk is created before the
  event and stays exposed for years: traffic recorded now and read later. Such
  a risk says how long its exposure lasts. A control marked as protecting only
  what comes after it then covers nothing on the day it is in place, and more
  as older exposure ages out: a control two years old on exposure that lasts
  six covers a third. Exposure is taken to be created evenly unless the risk
  says how much each calendar year created relative to an ordinary one, in
  which case a year that created three times as much counts three times. This holds in the
  12-month measures as well as the horizon. Its effect is that the date such a
  control goes in matters more than its strength.
- **What cannot be undone.** A risk can be marked irreversible, for something
  that happens once and stays happened. It is counted at most once; over a
  horizon it does not recur in a trial after it has happened; and time
  without it is not counted as evidence, because had it happened nobody
  would be counting. The horizon reports, for each kind of harm, how much of
  the chance is of something irreversible. A budget can hold a second limit
  for it: the highest acceptable chance, over ten years, of something in that
  harm class that cannot be undone. Whoever sets budgets decides the figure;
  the engine adds no weight of its own.
- **Beside the limit.** A yearly limit kept every year still allows more as
  the years add up (a limit of p allows 1 - (1 - p)^n over n years). The view
  shows the chance beside what the limit allows, and marks where the chance is
  past it. A scope can be inside its limit this year and well past what that
  limit allows over ten.
- **It informs; with one exception it does not breach.** Breaches stay on the
  12-month measures, and the horizon is for the owner and whoever sets the
  limit. The exception is the ten-year limit on what cannot be undone: for a
  harm that leaves no later year in which to put things right, a yearly
  measure is the wrong test. It opens at once and escalates like any
  intangible breach. It is set scope by scope and is not part of the rule
  that children's limits must fit within the parent's, since each scope's
  measure already includes everything beneath it.
- **It assumes today, and the plan.** Estimates are held as they are now, and
  defences as they are now or are planned to be. It is what the current
  position and its plans add up to, not a forecast of what else will change.
- **Money too.** For priced risks the view gives the expected and tail loss
  in each of those years, held to the yearly money limits as each year comes,
  the running total, and for each risk the chance it has happened by then.
  A money limit is a yearly budget, so a later year is compared with the same
  limit, not with a multiple of it.

The first year of the horizon is the 12-month simulation, trial for trial, so
the two views agree where they overlap.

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
every child is within budget, the parent is too (unless the parent takes the
diversification credit below). For the tail this is
conservative: diversification means the parent usually has headroom the
children cannot see. That headroom is the parent's to reallocate.

**Diversification credit.** A parent may allocate more tail budget than it
holds on the strength of its children not all having their worst years at
once, as far as the risk function allows:

```
sum(child tail budgets) × (1 − credit) + reserve  <=  parent tail budget
```

- **What is measured.** The children's tail losses taken one by one and
  together, from the shared trials (5.3). The benefit is one minus the second
  over the first. All dependence between scopes comes from shared drivers
  (10.6), so the benefit is the driver network's measure of it.
- **What is assumed.** Risks with no driver are simulated as independent of
  everything else. That is an assumption, not a measurement, and it is where
  a benefit is most likely overstated. Beside the benefit the engine shows
  how much of the children's tail comes from risks linked to a driver.
- **Who decides.** The risk function sets, for a scope and those below it, the
  share of the measured benefit that may be allocated on: none, by default,
  which is the rule above unchanged. The credit is that share of the benefit
  as the register stands when an allocation is drafted and when it is
  committed.
- **Tail only.** Expected loss adds exactly, so there is nothing to credit.
  Intangible and irreversible limits get none either: a probability of harm
  to life or to the licence to operate is not to be lent against.
- **What is given up.** With a credit, a parent can breach while every child
  is within its own limit: the children's bad years came together more than
  the model expected. That breach is the parent's, which is right, since it
  is the parent that allocated on the strength of the model. The benefit is
  measured afresh every time; a credit allowed today is not kept if the
  register later says less. Nothing already allocated is undone when the
  credit falls, but the scope shows that its allocations rest on more than is
  allowed, and the next change to them must fit.

Moving budget between sibling scopes requires the approval of their common
parent's owner. An owner can always reallocate among their own children.

### 6.3 States

| State | Condition (any limit) | Effect |
|---|---|---|
| Within | below warning threshold | none |
| Warning | at or above 80% of a limit | owner informed |
| Breached | above 100% | response required, escalation clock starts |

The state shown for a scope is always the current comparison of measure and
limit. A *breach record*, which is what starts the response clock, is more
deliberate: a money limit must stay exceeded for 3 days before a breach opens,
and exposure must stay back within it for 3 days before the breach closes, so
that sampling noise and minor estimate churn do not make breaches flap. A
breach of an intangible limit opens and closes immediately. A decision is not
noise: when a limit is raised above the measure, the breach closes at once.

### 6.4 Re-organisation

When scopes are moved, split, or merged mid-year, budget follows the risks.
Whatever moves takes its budget with it, and every scope between the old place
and the new one is adjusted by the same amount, so the allocation invariant
holds throughout and the company's own budget is untouched.

- **Moving a scope** takes its whole budget, and everything beneath it, to the
  new parent.
- **Moving a risk** takes budget in proportion to the risk's contribution to
  its old scope's measures, but no more than that scope holds in reserve for
  the risks it owns directly. A scope is split by adding a scope and moving
  risks to it.
- **Merging a scope** into another hands over its risks, its child scopes, its
  budget, and its records.
- **The ten-year limit on what cannot be undone follows too.** A scope that
  moves takes its limit with it, and each scope above the old place and the
  new is adjusted where it holds such a limit. An irreversible risk that moves
  takes its share of its old scope's limit, in proportion to its part of that
  scope's ten-year chance. This limit has no reserve, so the share is not
  capped by one. A scope that holds no ten-year limit is never given one by a
  move: it is for whoever sets budgets to decide that it should have one.
- **Open breaches** go with the scope they concern. A new owner must confirm
  the response within the normal deadline; what the previous owner promised
  stays on the record. An accepted excess stays accepted.
- **Who decides.** The owner of the lowest scope that contains both the old
  place and the new one, in person.

History stays attached to the risks, so it survives any change to the tree,
and the tree as it was can still be read as of any earlier time.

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
came from a decision, an outside change, or new information.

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

Escalation then repeats at each level: whoever it reaches has the same
response deadline, and if they do nothing it goes to the level above them.

The company scope has nobody above it. An excess there cannot be accepted or
referred upward; its owner must treat it or re-set the company budget, and an
unanswered breach at the top is recorded as exactly that.

Accepting a child's excess does not excuse the parent. If the same exposure
puts the parent over its own limit, the parent has its own breach to answer
for. Separately, a breach low in the tree
raises the exposure of every ancestor, so a large enough breach will trip
ancestor budgets directly without waiting for the clock.

The engine itself never blocks anything. Its force comes from the required
response, the named acceptance, and the permanent record.

### 7.1 Telling people

People are told when something needs them: a limit passing its warning level
(once, until it has cleared), a breach opening, an escalation reaching them, a
request for budget or acceptance, an acceptance granted or lapsed, a breach
passing to them, and anything waiting for their decision or for them to commit
in person. Nobody is told about what they did themselves.

What the engine tells people is decided by a pure function of the ledger and
recorded in an outbox before it is delivered, so who was told what, and when,
is part of the record. Delivery posts each notification to a webhook: a
person's own if one is configured, otherwise a default. A failed delivery is
retried a few times and then marked as failed; a notification with nowhere to
go waits.

A notification is one line. When a breach opens, a **briefing agent** is also
asked to explain it to the owner: what moved and why, and what each response
would achieve. It may write only to the owners concerned with its job.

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
| **Discovery** | schedules; new decisions, changes, vendors, incidents; outside signals | proposed new risks, each with a prior and its reference class |
| **Update** | new evidence; stale estimates; control status changes; driver movement | evidence with a judged likelihood and rationale; the resulting posterior |
| **Calibration** | loss events; period close | scores for each estimator; adjusted source weights; flagged estimates |
| **Briefing** | state changes; breach deadlines; an owner's question | explanations and notifications for people |

### 8.2 Contract

A platform-invoked agent receives a bounded context (the scope, the relevant
risks, the evidence, the question) and returns a structured result: proposed
changes, the evidence for each, and a stated confidence. It does not write to
the register directly. It makes its proposals through the same tools as any
other agent (see [TOOLS.md](TOOLS.md)), under an identity tied to its job, and
the engine validates and routes each one.

### 8.3 Autonomy tiers

| Tier | Applies when | Handling |
|---|---|---|
| **Auto-apply** | an existing priced risk's estimate changes, evidence is attached, the effect on the scope's measures is below the materiality threshold (6.5), and no budget state changes | applied at once, logged, visible in the owner's digest, reversible |
| **Proposal** | a new risk, a retired risk, any change to an intangible risk, a change above the materiality threshold, or any change that would move a budget state | waits for the owner to accept, amend, or reject |
| **Human only** | accepting risk, setting or moving budgets, changing the scope tree, changing thresholds | agents may draft; only a person with authority may commit |

The tiers govern *judged* updates, where an agent has decided what a piece of
evidence means. *Observed* updates (5.2) are applied automatically whatever
their size: once a loss or a test result is recorded, the arithmetic is not a
matter of opinion, and an owner should not be able to delay bad news by leaving
a proposal unanswered. If an observed update moves a budget state, the owner is
told at once. The point of human control is the recording of the observation
itself: a loss event entered by an agent is confirmed by a person before it
updates anything.

Agents matter most here. Evidence arrives continuously and from many places,
and no owner can read it all and weigh it. Agents watch the sources, decide
what bears on which risk, judge how strongly, and keep beliefs current between
the moments a person looks.

Everything applied without the owner within a 30-day window is counted as one
change when the threshold is tested, so it cannot be passed in slices.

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

Bayesian updating keeps beliefs consistent with the evidence, but it cannot
tell whether the priors and judged likelihoods were any good to begin with.
Calibration checks that against outcomes. An estimate is a forecast, and
forecasts can be scored.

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
  An indicator is scored through the links of the condition it measures
  (10.7).
- **Model checks.** At the scope level, realised annual loss is compared with
  the predicted distribution over time.

Calibration results are visible alongside the estimates they concern, so that a
budget number comes with an indication of how far it can be trusted.

As built:

- **Quiet time** is counted monthly: each risk's frequency is updated with zero
  events over the period. A confirmed loss adds one event with no time, so the
  two together are the full record. This is only right if losses are being
  reported; an organisation that does not report them will watch its estimates
  drift down.
- **A source** is a person, or an agent role taken as a whole (every run of
  the update agent is one source).
- **Ranges** are scored by coverage: did the event count over the period fall
  inside the interval the source's range implied, and did each loss fall
  inside its stated magnitude range. A source whose ranges contain the outcome
  less often than claimed has the stated confidence of its next ranges scaled
  down, which widens them. The scaling is never below one half.
- **Judgements** are scored by replay: outcomes after a judgement are
  predicted once with it and once without it, and the difference in log
  probability is what it was worth. A source whose judgements have made
  predictions worse has its next judgements counted for less, never below one
  fifth. A judgement is not scored until 30 days have passed.
- A record must accumulate before it moves a weight far; a new source starts
  at full weight.
- **Flags.** An estimate is flagged when what happened to its risk had less
  than a 5% chance under its starting estimate. Flagged estimates go to a
  calibration agent, which may challenge the starting ranges; the owner
  decides, and the evidence recorded since still counts on the new ranges.
- **The scope check** compares the last 12 months of confirmed losses with the
  distribution the engine predicted for that scope a year earlier.

### Risks that can happen at most once

Scoring needs outcomes, and a risk that happens once or never gives none
until it is too late to learn from. Three things stand in.

- **Precursors.** Such a risk can name something observable that would be
  expected before it, and how often. Each is recorded as a near miss on the
  risk. The source is scored on the precursors as it would be on events:
  whether the count fell in the stated range, and a flag when there were far
  more than the estimate allowed.
- **Drivers.** What is observed of a driver, in how many years it was present,
  is scored against the range it was given and counts toward the range record
  of whoever gave it.
- **Unconfirmed moves.** An irreversible risk whose estimate judgement alone
  has moved by half or more, either way, is flagged for a second look. This checks consistency, not accuracy, and says so.

None of this scores the estimate of the event itself. It scores the things
near it that can be seen.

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

This document is stack-neutral; implementation choices are in
[STACK.md](STACK.md).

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

- **Drivers** are the join with the **driver network** (10.6), which supplies
  them with the risk model unchanged. Better-grounded drivers also mean better-measured
  dependence between scopes, which is what diversification credit in budget
  allocation rests on (6.2).
- **What-if evaluation** is the join with the **decision model** (10.5): the
  simulation evaluates a hypothetical change to the register, which is what
  shows a decision's marginal effect on exposure and budget before it is
  taken.

### 10.5 The decision model

Endogenous risk comes from the company's own decisions, so decisions are
recorded as such.

- **A decision** belongs to one scope and lists what it does to that scope's
  own risks: the risks it creates, retires, or changes. It may carry an
  **expected gain** over the next 12 months, as a calibrated range.
- **Before it is taken**, the engine shows its effect at the deciding scope and
  at every scope above: added expected loss, added tail loss, and the state of
  each budget before and after. Expected loss adds straight up the tree; the
  added tail shrinks on the way up, by diversification, so the same decision
  costs the company less tail than it costs the team.
- **Gain and risk are shown side by side and never netted.** Budgets remain
  limits on loss. Whether the gain is worth the risk is the owner's judgement,
  made with both numbers in front of them. To help that judgement, the gain
  is simulated alongside the loss the decision adds, in the same years, at
  each scope: the expected gain, the gain in a poor year (1 in 20 is worse),
  the chance the gain falls short of the loss added, and the loss added for
  each unit of gain. These are comparisons, not a net figure. The chance
  alone can mislead, since a rare risk adds nothing in most years and even a
  small gain covers it then; it is read with the loss per unit of gain and
  the added tail.
- **Alternatives are compared on the same footing.** Several decisions,
  such as different answers to one problem, can be shown side by side, each
  not yet taken evaluated against the register as it is now. Nothing is
  ranked: the choice is the owner's.
- **The engine warns; it does not block.** A decision that would strain a
  budget says so, the owner may still take it, and any breach then runs its
  usual course. An owner above is told only when their own scope's state would
  change.
- **Taking it** is the scope owner's act. It is evaluated afresh at that
  moment, since the register may have moved, and both evaluations are kept: what
  was expected when it was proposed and when it was taken.
- **Afterwards** the decision shows the losses on the risks it created and the
  gain it actually brought. The gain estimate is scored like any other range
  and counts toward its source's calibration.
- A taken decision is attributed by name when exposure changes are explained,
  and prompts a discovery agent to look for the risks nobody listed.

### 10.6 The driver network

Exogenous risk comes from conditions outside the company, and several risks
usually share the same one. The driver network is the company's beliefs about
those conditions. Conditions inside the company are held the same way, with
the differences set out in 10.7.

*Not a world model.* This section was called "the world model" until
2027-01-01. The name was dropped because it now means a learned model of
how an environment behaves (JEPA and its kin), which this is not: the
driver network is built by hand, from calibrated ranges, and every number
in it can be argued with (`docs/driver-network-review.md`). Horae, the
platform's anomaly engine, does have a world model in that sense: a learned
model of one site's physical dynamics that predicts what a change to the
site would do, for planning a schedule. The two have nothing in common.
The driver network holds beliefs about drivers of risk, on the
scale of years, and feeds the risk simulation; Horae's predicts readings, on
the scale of hours, and feeds Horae's planner. Neither reads the other, and an
agent given context from both should not carry a driver into Horae or a
Horae prediction into a driver. What Horae observes reaches Aletheia only as
readings and anomalies on its feeds (Aletheia #78).

- **A driver is a belief.** The risk function gives a driver a calibrated range
  for how likely it is in a year. That becomes a prior, updated by evidence
  exactly as a risk's factors are: observed (in how many of the last so many
  years the condition was present) or judged (what a forecast or a signal says
  about its probability). A driver may still be held as a fixed number.
- **Uncertainty about the world is part of exposure.** Each simulated year
  draws the driver's probability from the belief, so every risk linked to a
  poorly understood driver carries a wider distribution.
- **Drivers move together.** A driver can be influenced by others: when a
  recession is present in a simulated year, vendor failure becomes more likely
  in that same year. This is how dependence that runs through several steps
  reaches the tail, at every level of the roll-up. Influence may not run in a
  circle.
- **A risk may need its driver.** Usually a driver makes a risk more or less
  frequent. Some risks cannot happen at all without one: nobody forges a
  signature with a machine that does not exist. Such a link is marked as
  required, and the risk's frequency is then its rate in a year when the
  driver is present. Quiet time is not counted as evidence for such a risk,
  because it is quiet whenever the driver is absent.
- **One update reaches everything.** Evidence about a driver moves every risk
  linked to it, directly or through another driver, without anyone repeating
  the judgement risk by risk.
- **Who decides.** The driver catalogue belongs to the risk function. Observed
  evidence applies at once. A judgement about a driver applies at once only if
  it is sourced, moves the company's measures by less than the materiality
  threshold, and changes no budget's state anywhere; otherwise it is a
  proposal for the risk function, not for any scope's owner.
- A driver's belief is about its own likelihood in a year when nothing that
  influences it is present. The probability shown for it includes its
  influences.
- **A control can move a driver** (2026-12-11). Some defences act on the
  shared condition itself, not on one risk: pacing frontier development slows
  the arrival of powerful AI, a programme lowers the chance of a
  recession-like condition, diversifying suppliers lowers a regional-outage
  driver. A control lists the drivers it moves (`moves_drivers`, each with an
  odds multiplier). In a simulated year the control works, the driver's odds
  are multiplied (for a driver that stays once present, the odds it arrives
  that year), after the drivers that influence it; in a year it fails, or
  before a plan is in place, they are not. Whether it works is the control's
  own yearly draw, so its effect on its risk and on the driver happen or fail
  together, the conditions that weaken it weaken both, and a control that
  covers only part (a plan part done) moves the driver by that part. Every
  risk linked to the driver, to a driver it influences, or to a condition
  that follows one moves with it, with nothing entered risk by risk. A
  control marked as already in the estimate is measured against the
  reliability it was recorded with, so recording it changes no driver until
  its tests move. Below 1 the control holds the driver back; above 1 it
  brings it on, which is the cost of a defence, and such a control takes
  effect only when the owners of every scope with a risk that depends on the
  driver have accepted it, as for `also_affects`. Nothing may depend on
  itself: a control may not move a driver that, through a condition it
  follows, weakens that same control; such a change is refused where it is
  made. The driver's belief stays what it would be with no such control; the
  probability shown includes them, and `get_driver` shows both, with the
  controls. `get_risk` lists the controls that move anything the risk
  depends on.

### 10.7 Conditions inside the company, and indicators

Much internal risk is shared the same way outside risk is. A major migration,
a run of reorganisation, a team below strength or a backlog nobody is
clearing raises the chance of many risks at once, and often weakens the
defences against them at the same moment. These conditions are drivers. They
differ from conditions outside in four ways, and each changes how one is held.

- **It belongs to a scope.** An inside condition names the scope it describes.
  That scope's owner answers for it, and exposure it moves is attributed to
  that scope. The catalogue and its structure stay with the risk function.
- **Its state is observed, not drawn.** Whether a migration is in flight is
  known. The 12-month measures use the condition's present state as measured.
  Over the longer horizon it moves by a stated persistence: the chance its
  band holds from one year to the next (`stays`, a number or a range held
  as a belief, 10.12); where it does not hold, the band is drawn from the
  condition's chances. A
  condition with no current measurement is drawn from its belief, as an
  outside driver is, and every view that uses it says it is unmeasured.
- **It can have levels.** A condition may have a few ordered states rather
  than present or absent: normal, stretched, critical. Each state carries its
  own effect on the risks and defences linked to it. Levels are bands, a
  handful at most, not a continuous effect: each band's effect is a range
  someone must give and the record must later score, and a continuous curve
  would be fitted to data nobody has.
- **It can act on defences.** A condition can be linked to controls as well as
  to risks. While it is present, those controls work less reliably, by a
  stated change in the odds that each works in a year. Without this, each
  control works or fails independently of every other, which understates the
  tail where one cause takes out several defences together, as an
  understaffed monitoring team misses everything at once. The condition is
  drawn once in each simulated year and shared, so the controls it touches
  fail together in the same trials.
- **One effect, with departures.** A condition states one change in odds for
  each band, and every control linked to it starts from that. A change in
  odds takes more from a weak control than a strong one and never takes a
  reliability below zero. A control's owner may give it a range of its own
  where they know better, as for an automated control that staffing barely
  touches; otherwise it inherits the condition's. Each control's effect then
  departs from the shared one only as far as its own tests in that band show,
  and the tests of every linked control inform the shared effect, as a
  reference class pools its members. A condition with three bands needs three
  ranges to start, not three for every control it touches.
- **A decision can set it.** A decision may say which conditions it starts or
  changes, and for how long: a migration sets "major change in flight" for
  eighteen months. Its evaluation then reaches every risk and control linked
  to those conditions, and attribution names it.

#### Indicators

- **An indicator measures a condition.** A key risk indicator is a metric with
  a source (a connector, or a person), an expected cadence, and the bands that
  map its value onto the condition's states. It is not a measure of risk in
  its own right. Metrics that already have a home keep it: a count of
  precursors is near misses, and a control's test results are tests. An
  indicator is only for a condition that reaches risks through links.
- **A reading is an observation.** It sets the condition's current state and
  applies at once, as observed evidence does. It is not also submitted as
  evidence on the risks the condition touches. A linked risk's rate is its
  base rate times the effect of the condition's state, and confirmed losses
  update the base rate given the state when they happened. The indicator and
  the losses it predicts are not counted twice.
- **Where red begins is worked out.** For each indicator the engine shows what
  the scope's measures would be with its condition in each band, and marks
  the lowest band that would change the scope's budget state. That is the
  indicator's red line, derived from the budget rather than chosen. The bands
  themselves are a judgement: changing them is a proposal to the risk
  function.
- **A reading goes stale.** One older than its cadence allows is marked stale.
  Past twice its cadence, the condition is treated as unmeasured and drawn
  from its belief.
- **Readings arrive by feed.** Aletheia reads indicators in the family's feed
  shape (snapshot and changes, by cursor, as in Pallas's feed convention),
  from any publisher. A line is one reading: the indicator, the value, the
  time or period it describes, its unit, and the publisher's own identifier
  for the indicator. The publisher says nothing about bands or conditions;
  which condition an indicator measures, and the bands that map its values
  onto the condition's states, are held in Aletheia and decided there. A
  file in the same shape stands in for a feed, so one reader serves both. A
  publisher that only counts or measures (an observability stack, a ticket
  system, Horae once it publishes in the convention) needs to know nothing
  about risk.
- **The indicators read before this.** The existing indicator connector reads
  a value with amber and red thresholds chosen by hand, and turns amber and
  red readings into signals that the update agent weighs as judgement on
  risks. That is the double counting this section rules out. It changes in
  two steps. An indicator that measures no registered condition keeps the
  old path, so nothing already in use stops working. Once an indicator is
  registered as measuring a condition, its thresholds become that
  condition's band boundaries (green, amber and red become three bands),
  its readings set the condition's state, and it no longer produces signals.
  The update agent is told to leave such an indicator alone.

#### Learning the links

- **Losses record conditions.** When a loss is confirmed, the state of every
  condition linked to its risk at the time is recorded with it, from the
  readings then current.
- **A link is a belief.** Its effect has a stated range and is updated by how
  often losses occurred in each state against the time spent in it, pooled
  across the risks that share the condition, as reference classes pool. A link
  to controls is updated by the tests that failed in each state.
- **A link is scored.** Outcomes are predicted with the link and without it,
  as judgements are scored by replay. A link that has not made predictions
  better is counted for less, down to a floor, and flagged to the risk
  function. This is also how an indicator that people have learned to manage,
  rather than the condition it measured, stops counting.
- **Start small.** Every link is a range someone has to give. The catalogue
  begins with a few conditions that touch many risks, not a causal graph of
  the company. Agents may propose conditions, indicators and links; owners
  and the risk function accept them.

#### As built

The first part of phase 6:

- A condition is held beside the drivers rather than as one: its bands,
  their chances when not measured, the chance a band holds from one year to
  the next, and the band measured now. The risk function sets conditions and
  indicators in person. A risk's link to a condition is part of the risk and
  goes to its owner like any other change.
- An indicator measures one condition, and a condition has one indicator.
  Readings come from an indicator export (`ingest kris`) or from a file in
  the feed shape (`ingest readings`); a reader that follows a publisher's
  feed by cursor is not built. A reading for the same period, or older than
  the last, is skipped.
- What is observed of a risk while its conditions are measured in a worse
  band is scaled to the usual band, as it is scaled for controls: a quiet
  month at three times the usual rate is worth three months of evidence about
  that rate. An unmeasured condition scales nothing.
- The engine stops taking a condition as measured when its reading is
  older than twice its indicator's cadence, and records that it did.
- `get_condition` holds the condition in each band in turn, measures its
  scope, and gives the first band whose budget state differs from the usual
  band's, with the reading it begins at.

The second part, links to controls:

- A condition gives one odds multiplier for each band after the first,
  shared by the controls linked to it. A control's link is part of the
  control and goes to the risk's owner like any other change to it; it may
  give the control's own figure for a band, which then replaces the shared
  one. In each simulated year a control's reliability, drawn from its belief,
  has its odds multiplied by the figure for the band its conditions are in,
  and the bands are shared, so the controls a condition weakens fail in the
  same trials.
- A control's reliability belief describes it in the usual bands. A test
  run while a linked condition is measured in a worse band counts each
  failure at that band's figure: a failure at a quarter of the usual odds is
  a quarter of a failure. The passes and scaled failures then estimate the
  odds in the usual band. Each test records the bands it was run in, for
  learning the links later. The views show its reliability in the usual
  bands and, where they differ, in the bands measured now.
- A control's own figure is its owner's and the shared figure is the risk
  function's; both are then learned, as below.

The rest of phase 6:

- **Decisions.** A decision's `set_condition` change holds a condition of
  its scope, or one below, in at least a band for a number of months, from a
  date or from when it is taken. A setting is a floor, not a reading: a
  decision adds to whatever else is going on, so a reading in a better band
  does not lift it. A simulated year is never in a lower band than a setting
  that overlaps it, and after the setting ends the band holds or moves on by
  the condition's persistence. What is observed of a risk meanwhile is
  scaled for the band it is held in.
- **Band history.** Each condition keeps the bands it has been in: each
  reading, each lapse (dated from when the reading ran out, not when the
  engine noticed), and the decisions that held it.
- **Losses.** A confirmed loss records the band of every condition linked
  to its risk when it happened, from that history.
- **Learning.** Each calibration learns every condition's links and records
  what it learned in the ledger. For each band after the first, a shared
  correction is learned from all linked risks' losses in that band against
  what the stated multipliers predicted for the time spent there (a gamma
  posterior worth four events beforehand), and each risk departs from it
  only as far as its own losses show (its own posterior, worth four events,
  centred on the shared one). A risk's time in a band and its losses there
  are counted over the same window, from when the risk was registered: time
  before then held no record of its events, so none are expected of it.
  Controls are learned the same way from test failures in each band. The figures in use are the stated ones times the
  learned corrections.
- **Scoring.** Each side of a condition (risks, controls) is scored on the
  record with its stated figures and without them. For risks the comparison
  holds fixed the number of events the link expects in all, so it asks only
  whether the link put them in the right bands; for controls it is the
  binomial record of tests. From the log ratio, with even odds beforehand,
  the chance the link is the better account gives how far it is counted:
  in full at even odds or better, in proportion below, never under a
  quarter. The figures in use are raised to that power. A side counted for
  half or less is flagged to the risk function (`review_condition_links` in
  `list_my_actions`).
- **Feeds.** `aletheia ingest feed` follows a publisher's feed of readings
  in the family's shape: the snapshot first, then the changes after the
  trailer's cursor, and after that each time from the last cursor read. The
  cursor is recorded in the ledger with the readings it covers, so a failed
  run reads them again and a finished one never does. Changes are read a
  page at a time while the publisher's trailer says `more`
  (FEED-CONVENTION v0.3), each page recorded with its cursor, so a long
  absence is caught up in bounded pieces rather than one download that
  can pass the 64 MiB cap and fail for good. Lines may be the
  convention's envelope or the flat reading line a file uses.
- **Nomos's feeds.** The same reader follows Nomos's `findings` and
  `control-results` (`--kind`). A finding becomes the signal a findings
  export makes, once for each state it reaches. Control results are counted
  each week as tests of the controls that name them (section 5.1), each week
  once, so a reread or a rerun adds nothing; a result no control names is
  counted in the reader's answer and recorded as nothing. Aletheia reads as
  a service client of the identity provider, with a token it asks for
  itself, or with a static token.
- **The schedule.** The worker reads Nomos's feeds and Horae's readings
  every 15 minutes, KEV and sanctions daily, and calibrates every 30 days,
  each once its settings are there. Only commands that need no person can be
  scheduled (STACK 10).
- **Horae's readings.** Horae is the first publisher of readings: per site,
  open anomalies, anomalies opened in the last day, and each objective's
  standing and remaining allowance, under identifiers such as
  `horae:default:anomalies.open`. The worker reads one site as source
  `horae` with its own service client (`ALETHEIA_HORAE`); a reading counts
  once its indicator is registered with that identifier as its source
  reference. Its `anomalies` feed is read the same way, as signals: one when
  an anomaly opens and one when it closes (kind `anomaly`), each naming the
  Nomos system and host where Horae knows them and saying it is
  observational. The update agent weighs them like any other signal.
  An anomaly Horae ties to a change Nomos published names that change's
  event id, the id the same change has as an inventory signal, and the
  update agent weighs the two as one (Nomos #104, 2026-12-11).
  Two settings keep the noise out, since each signal costs an agent a look
  (2026-12-09): `ALETHEIA_HORAE_MIN_SCORE` drops anomalies whose peak is
  under that many standard deviations, and `ALETHEIA_HORAE_IGNORE` drops
  those whose entity, entity name or series matches one of its shell-style
  patterns. A close is judged on its final peak, so an anomaly that grew
  past the minimum while open arrives as its close.
- **Nomos's inventory changes** (2026-12-09). The same reader follows
  Nomos's `inventory-changes` (`--kind inventory-changes`): each event is
  a signal of kind `inventory`, once, keyed by the event. By default only
  the systems' own events are read (confirmed, retired, owner, attributes,
  composition, operator evidence); the events for each device or resource
  joining or leaving a system are read only when the reader names them
  (`--types`, or the worker's `ALETHEIA_NOMOS_CHANGE_TYPES`), since each
  signal costs an agent a look. Members a system already had when it was
  confirmed are never signals.
- **A condition can follow a driver** (2026-12-11). A condition's chances
  were its own fixed figures, so a defence could not fail exactly when it is
  needed: models gaming their evaluations once powerful AI exists, a team
  stretched in the year of a recession. A condition now names the drivers it
  follows (`follows`, each a driver and an odds multiplier, set with the
  condition by the risk function). Its chances are then for a year in which
  none of them is present; in a simulated year a driver is present, the odds
  of every band after the first are multiplied, and the band is drawn in
  that same year, after the driver. The draw is the same one against shifted
  chances, so a trial without the driver is exactly as before and a larger
  multiplier never moves a trial to a better band. Over the horizon a band
  still holds with the chance it stays and is otherwise drawn with that
  year's drivers, so a condition follows a driver that arrives and stays. A
  condition that is measured is in its measured band this year whatever the
  driver, and a decision's floor still holds. The reliability of every
  control linked to the condition, and the frequency of every risk linked to
  it, then move with the driver through the one shared figure; a control
  does not link to a driver directly. The link is stated, not yet learned
  from the record as the links to risks and controls are. `get_condition`
  shows what it follows, its chances when each is present and the chances
  that result this year; `get_driver` lists the conditions following it.

### 10.8 Systems, obligations and the risk feed

Status: designed (2026-12-11, issues 73 and 74). Step 1 built: the
`catalog` reader (`--kind catalog`, schedule task `nomos-catalog`), the
`systems_read` ledger entry, `systems` on risks and controls, and
`list_systems`. Step 2 built: the `expected-controls` reader (`--kind
expected-controls`, schedule task `pallas-expected-controls`, Pallas's
schema 2), the `obligations_read` entry, `meets` on controls (results for
an obligation count as tests of the controls meeting it, beside
`outside_ref`), `list_obligations`, the `meet_obligations` action (one per
system, naming up to 20), and `obligation` signals (excepted from Pallas;
deviating for `deviates`, missing for `unbound`, from Nomos's results).
Step 3 built: the `criticality-tiers` and `third-parties` readers
(`tiers_read`, `third_parties_read`; schedule tasks
`pallas-criticality-tiers`, `pallas-third-parties`), the tier's meaning and
third parties on `list_systems`, and `ingest sanctions` screening the
register when `--suppliers` is not given (task `sanctions-register`, run
once `ALETHEIA_PALLAS_URL` is set: a schedule task may now list `needs`).
Step 4 built in Aletheia: the `risk` feed (`riskfeed.py`, `feedsvc.py`),
served by the web view at `/feeds/v1/risk/*` to service clients granted
it (`grant-feed`, ledger entry `feed_granted`, risk function in person),
money figures only with `risk-figures`. It is worked out by the schedule
task `risk-feed` every 15 minutes rather than on every tick, since each
met obligation costs a what-if; lines are kept in `published_lines`, and
only the current view is held (no `as_of` before the last change). Its
place in Pallas's four-service test is a Pallas change. Mike chose the
four calls below by the platform's goal: one view of policy (Pallas),
current state (Nomos), risk (here) and anomalies (Horae), joined by Nomos's
system id.

**A system is something a risk or control names, never a scope.** Scopes
own budgets and are people's units (4.1); a system is a thing those people
run. A risk may name the systems it bears on (`systems`), and a control the
systems it protects. The names are Nomos system ids, read from Nomos's
`catalog` feed, which also gives each system's name, owner and criticality
tier. Naming a system is a change to the register like any other: proposed
by an agent or a person, decided by the scope's owner or the risk function.
Exposure can then be added up per system, across the scopes whose risks
name it, without giving a system a budget nobody set. A system that leaves
Nomos's catalog is shown as retired on the risks that name it, and nothing
is removed.

**An expected control is an obligation a control says it meets.** Aletheia
reads Pallas's `expected-controls` feed and keeps each record, keyed by
system and sub-control, as an obligation: its statement, owner, result,
exception and the framework behind it. A control may say which obligations
it meets (`meets: [{system, sub_control}]`). That replaces the hand-written
`outside_ref` (`nomos:<control>`): Nomos's `control-results` are keyed by the
same system and sub-control, so a control's tests come from the results of
the obligations it meets, and its view names the obligation and the
framework behind it when it explains exposure. `outside_ref` stays for a
control checked by anything else.

Gaps are signals, never automatic changes:

- An obligation no control meets is shown to the owners of the scopes whose
  risks name its system, and to the risk function where none does
  (`list_my_actions`), with what it would take: name a control as meeting
  it, or say why none on the register does.
- An obligation that Pallas or Nomos says is missing, deviating or excepted
  becomes a signal of kind `obligation` for the discovery and update
  agents, once for each state it reaches, as findings are.
- Nothing creates a risk or a control by itself. A person or an agent's
  proposal does, as now.

**The tiers.** Aletheia reads Pallas's `criticality-tiers` and the tier each
system has in Nomos's catalog, and shows them beside a system. Pricing an
outage by tier, and saying when outages show that a tier is wrong, is
designed in 10.10.

**Third parties.** Aletheia reads Pallas's `third-parties` feed. Sanctions
screening (`ingest sanctions`) screens the register's legal names, and a
third party with a supplier link names the systems it serves, so a hit
reaches the risks that name those systems. The supplier CSV
(`ALETHEIA_SUPPLIERS`) is kept only for a deployment with no Pallas.

**The risk feed.** Aletheia publishes one feed, `risk`, in the family's shape
(FEED-CONVENTION v0.3), read by Pallas (shown on an exception request, so an
approver sees what the gap costs) and by Nomos (to order findings by what is
at stake). Two kinds of record:

- per system (key `system_id`): how many active risks name it, the scopes
  they belong to, its exposure as a band, and any breach open on those
  scopes;
- per obligation (key `system_id`, `sub_control`): the band of what the
  system's exposure would become if the controls meeting it failed, worked
  out as a what-if (5.4) against the current register, and whether any
  control meets it at all.

A band is the system's 12-month expected loss as a share of the budgets of
the scopes whose risks name it: low under a tenth, medium under a half, high
under the whole, severe beyond. Money figures (expected loss, the 95%
expected shortfall, and the what-if's change) are carried only to a reader
granted `risk-figures` as well as `risk`, since they are the company's view
of its own losses. Grants are kept in the ledger and made by the risk
function, in person, as roles are; a reader signs in as a service client of
the identity provider, as Aletheia does with Nomos. The feed is recomputed
on the worker's tick and a line is published only when a record changes.

**Build order.** (1) Read Nomos's `catalog`; let risks and controls name
systems. (2) Read Pallas's `expected-controls`; obligations and `meets`;
Nomos results by obligation; the gap actions and signals. (3) Read
`criticality-tiers` and `third-parties`; sanctions from the register. (4)
Publish `risk`, with its grants, and add it to the four-service test in
Pallas (`platform/`). Each step is its own pull request.

### 10.9 Indicators from the siblings

Status: designed (2026-12-12). Step 2 built in Nomos (its FEEDS 6a). Step 3
built: the `nomos-readings` task, offers kept and listed
(`list_offered_indicators`), `counts` kept on the indicator, signals marked
`counted_by`, and readings held while their feed is read (STACK 7, feeds).
Step 4 built: `source_refs` and `combine` on an indicator. Step 5 built in
Horae (its `docs/feeds.md`).

Indicators were read from an export (`ingest kris`), from a file, and from
Horae's per-site `readings`. The siblings already know a good deal that
describes the state of the company rather than any one risk: how many of
Nomos's findings are open and how long they have stayed open, how much of
what Pallas expects Nomos cannot see, how fast the inventory is changing,
which systems Horae keeps finding anomalies on. This section turns those
into indicators of conditions (10.7), read through the same feeds as
everything else. Nothing in 10.7 changes: an indicator measures one
condition, its readings set the band, and the bands are Aletheia's.

- **The publisher counts; Aletheia decides what it means.** Nomos publishes
  a `readings` feed in the same line Horae's has (indicator, name, value,
  unit, at, ref). It says nothing about bands, conditions or risk. Which
  condition a reading measures, and where its bands begin, are set here by
  the risk function, as now.
- **What Nomos counts.** Each measure is published for the whole estate,
  for each criticality tier, and for each system, under the identifier
  `nomos:<where>:<measure>`, where `<where>` is `all`, a tier (`tier_1`) or a
  system (`sys_…`). The first measures:
  - `findings.open`: findings open, acknowledged or remediating (not waived
    or resolved);
  - `findings.open_high`: of those, effective severity high or critical;
  - `findings.open_high_over_30d`: of those, opened more than 30 days ago, a
    backlog nobody is clearing;
  - `findings.waived`: findings waived and still in force;
  - `coverage.unknown_share`: the share of expected (system, sub-control)
    results that are `unknown`, `partial` or `unbound`, what Nomos cannot
    see or does not check;
  - `inventory.changes_7d`: system and asset events in the last seven days,
    a change in flight.
  The share of results that fail is not published as a reading. A failing
  result is already a test of the controls that meet it (10.8), and 10.7
  keeps a control's tests as tests.
- **A reading says what it counts.** Each reading carries `counts`: the feed
  whose records it counts and the filter, e.g. `{"feed": "findings",
  "state": ["open", "acknowledged", "remediating"], "severity": ["high",
  "critical"], "system": "sys_…"}`. Horae's readings say the same of its
  anomalies. Aletheia keeps the last `counts` with the indicator.
- **Not counted twice.** Nomos's findings and Horae's anomalies also arrive as
  signals for the update agent. Once an indicator is registered, a signal for
  a record its `counts` covers is marked with the indicator and its
  condition, and the update agent leaves it as evidence on a risk's rate:
  the condition already carries it, through its links. The signal still
  arrives, so the discovery agent and people see the finding or anomaly
  itself. This is the rule 10.7 gives for the indicators read before, taken
  to the siblings' records.
- **What is on offer is shown.** A reading of an indicator nobody has
  registered is no longer only counted and dropped. Aletheia keeps, for each
  one a feed has offered, its name, unit, what it counts, its last value
  and the lowest and highest seen in the last 90 days. `list_offered_indicators`
  (tool and command) shows them, so the risk function, or an agent drafting
  an indicator with `draft_catalogue_change`, starts from what the siblings
  actually publish and the values they have taken. This is a cache of what
  was offered, kept beside the feed cursors, not register state: it moves no
  band.
- **One indicator, several readings.** A condition belongs to a scope, and a
  scope's risks may name several systems. An indicator may name several
  readings (`source_refs`) and how they combine: `sum` or `max`. Its value is
  worked out from the last reading of each, whenever any of them arrives; its
  time is the oldest of them, so a combination is as stale as its stalest
  part. One reading, as now, is the case of a single name.
- **An unchanged reading holds.** Horae and Nomos write a reading's line
  only when its value changes. A reading from a feed therefore holds until
  the feed says otherwise, and its age runs from the last time that feed was
  read without error, not from the reading's own time. Until now an
  indicator that kept one value stopped being taken as measured after twice
  its cadence, though nothing had changed. A feed that has not been read for
  long still makes its readings stale (10.7).
- **Horae per system.** Horae adds, beside its per-site readings, open
  anomalies and anomalies opened in the last day for each Nomos system it
  can attach an entity to (`horae:<site>:system.<sys>.anomalies.open`), so a
  condition of one system's operation can be measured, and a scope's systems
  combined. An anomaly Horae cannot attach to a system is counted only for
  the site.
- **Who decides.** As in 10.7: the risk function registers indicators in
  person; an agent may draft them. Nothing here lets a sibling move a band
  that a person has not tied to a condition.

**Build order.** (1) This design, and Nomos's `readings` in the feed
convention's table (Pallas). (2) Nomos publishes `readings`. (3) Aletheia
reads it on the schedule (`nomos-readings`), keeps and lists offered
indicators, keeps `counts`, and marks signals an indicator counts. (4) An
indicator over several readings. (5) Horae's per-system readings and
`counts`. Each step is its own pull request.

### 10.10 Outages priced by tier

Status: designed (2027-01-01). Step 1 built: `set-tier-price` (ledger entry
`tier_price_set`, the risk function in person), the price beside each
system on `list_systems`, `system` and `hours` on a loss event, the offered
cost on a pending loss and at confirmation (`confirm-loss --cost-from-tier`
or `--cost`, and on the approvals page), and the tier and length on an
anomaly's signal. A person reporting in their own name takes the offer with
`cost_from_tier`, since their report is confirmed as it is made. A cost
taken from the offer records the tier and price it came from (`cost_from`).
Step 2 built: `meet_obligations` actions are listed most critical tier
first and carry the tier, and `name_risks_for_system` is an action for the
risk function for each active system of the first tier that no active risk
names. Step 3 built in Aletheia (`tiercheck.py`): the catalog reader keeps
when the owner last asserted the tier (`tier_since`, from
`criticality.since`); a system's confirmed outages with a cost somebody
knew (never one taken from the offer) are scored against every priced
tier, each price read as a lognormal as a magnitude is; `review_system_tier`
in the risk function's actions; `tier_evidence` on `list_systems` and on
the risk feed's system record (`{asserted, suggests, outages, since}`, no
money, so under `risk` alone); and a `tier_flagged` ledger entry, written
when a loss is confirmed or a price set, that tells the owner (at the
catalog's email) and the risk function once for each assertion and
suggested tier. A tier with no price is neither checked nor suggested.
Showing it in Nomos and Pallas is asked of them (Nomos #128, Pallas #79).
Step 4 built: each calibration scores every priced tier for coverage
(`tier_prices` in the calibration record): how many of its systems'
outages cost an hour what the price says, how many less and more, and the
chance of so few inside if the range were as good as it claims. A tier is
flagged at under 5%, on three outages or more, as `review_tier_price` in
the risk function's actions, until the price is set again; `list_systems`
gives each price's `record`. The price is not yet learned from the record.

A system's tier says how much its failure matters (Pallas DESIGN 4.4), and
Aletheia reads it (10.8) and does nothing with it. An outage of the
payments platform and one of the wiki arrive as the same kind of signal, and
a reported loss that says only "down for three hours" gives whoever confirms
it nothing to work from (9), so the agent reporting it guesses a cost or
leaves it empty. This section gives a tier a price, uses the price where an
outage has no cost of its own, and lets the record of what outages did cost
say when a tier looks wrong.

- **A tier has a price here; its meaning stays with Pallas.** For each tier
  the risk function states what an hour of a system of that tier being down
  costs the company: a range in money for each hour, like any other range.
  Pallas words the tier and a system's owner asserts it in Nomos; neither
  says anything about money, and Aletheia changes neither. The price is set
  in person by the risk function, as conditions are, and kept in the ledger.
  A tier with no price prices nothing, and the views say so.
- **A loss can say what was down and for how long.** A reported loss or near
  miss may name a system and the hours it was down. Where it names a system
  with a priced tier and gives hours but no cost, the engine works out a
  range (the tier's price for an hour, times the hours) and shows it to the
  person confirming, with the tier and price it came from. It is an offer:
  the event still counts only once a person confirms it (9), and the cost
  that counts is the one they confirm, whether they take the middle of the
  range or put in a figure they know. A loss that comes with its own cost
  keeps it. A near miss is not priced.
- **Hours times a price is a start, not a model of an outage.** The first
  hour of an outage and the ninth do not cost the same, and a tier holds
  systems that differ. The range carries that for now. A price for each
  system, or a cost that grows with length, is added only if the record
  shows the range is too coarse, as bands are for conditions (10.7).
- **Horae's anomalies are not outages.** An anomaly is a departure from a
  forecast, and most are harmless. Nothing here prices one. An anomaly's
  signal carries its system's tier and, on its close, how long it lasted, so
  that the update agent can report an outage with its system and hours when
  the anomaly was one, and a person confirms it. The agent no longer works a
  cost out itself where a tier's price can.
- **A failed check is already priced.** What a deviating or unmet obligation
  costs is the what-if the risk feed works out: the system's exposure if the
  controls meeting it failed (10.8). That rests on the risks that name the
  system, which is better than a tier. The tier is used only where there is
  nothing else: obligations no control meets are listed for tier 1 first,
  and a system of tier 1 that no active risk names is an action for the risk
  function (`name_risks_for_system`), since a system whose failure would stop
  the company has no exposure on the register at all.
- **Outages check the tier.** Each confirmed outage with a system, hours and
  a cost gives what an hour cost. For each system, those figures are scored
  against its own tier's price and against each other tier's, by log
  probability, as links are scored (10.7). Where another tier's price is the
  better account by ten to one or more, on at least two outages, the system
  is flagged: `review_system_tier` in the risk function's `list_my_actions`,
  naming the system, the tier the record points to, and the outages behind
  it. The same goes on the system's record in the risk feed
  (`tier_evidence`), so that Nomos can show it to the owner where they
  assert the tier and Pallas's governance function can see it. The system's
  owner is also told directly, by notification, where the catalog gives
  their email (Mike, 2027-01-01): the flag is about their assertion, and
  they should not have to hear of it from the risk function. Aletheia
  never changes a tier: the owner asserts it in Nomos, which outranks
  anything inferred (Pallas 4.4). When the owner asserts a tier again, the
  flag is cleared and only later outages count toward a new one.
- **One outage is not counted twice.** An outage that checks the tier is
  also a confirmed loss on a risk, and updates that risk's frequency and
  magnitude as now. The tier's price is not evidence on any risk: it sets no
  magnitude and moves no exposure. A risk's magnitude is its owner's.
- **The price is a belief, and is scored.** Once enough outages are
  confirmed with costs of their own (not the ones taken from the offer,
  which would only confirm the price by itself), each calibration scores the
  tier's price for coverage, as ranges are (9), and the risk function is
  told when a tier's outages fall outside its range more often than the
  range claims. Learning the price from the record is left until there is a
  record to learn from.

**Build order.** (1) Tier prices: set by the risk function, shown beside a
system; `system` and `hours` on a loss event; the offered range shown at
confirmation; the update agent's instructions; tier and length on anomaly
signals. (2) The tier where nothing else orders: unmet obligations by tier,
and the action for a tier-1 system no risk names. (3) Outages check the
tier: the scoring, `review_system_tier`, the notification to the system's
owner, and `tier_evidence` on the risk feed (a line in the feed convention's table, and Nomos showing it, are
changes there). (4) The price scored at calibration. Each step is its own
pull request.

### 10.11 Third parties as the subjects of risk

Status: designed (2027-01-01). Step 1 built: `third_parties` on a risk,
checked against the register; `list_third_parties`; `list_risks` with
`third_party`, each risk saying how it reaches it (named, through a
system, or through a subsidiary); a sanctions match names
the third party to list by; and `review_ended_third_party` for the owner
of a risk that still names an ended one. Step 2 built: `third_party` on a
loss event (`report_loss_event`, `report-loss --third-party`), shown to
whoever confirms it, and each third party's `record` on
`list_third_parties`: confirmed losses, near misses, their cost and the
last, counting those that name its subsidiaries. Step 3 built: for the
risk function, `name_risks_for_third_party` (most critical system served
first) and `model_third_party_as_driver`. Step 4 built: the `third_party`
record on the risk feed (`{third_party}` as key; `active_risks`, `named`,
`through_systems`, `through_subsidiaries`, `subsidiaries`, `scopes`,
`band`, `breach_open`, and `figures` under `risk-figures`), retired when
the relationship ends. Reading and showing it is asked of Pallas (#80) and
Nomos (#129).

Pallas's register of third parties is read (10.8) and used for one thing:
sanctions screening. A supplier risk is otherwise a risk like any other,
with the supplier's name in its title, so nothing can say which risks a
supplier is behind, what it has cost, or which suppliers nobody has
thought about. This section makes a third party something a risk and a
loss can name, as a system is, and says what is at stake at each.

- **A risk names the third parties it is about.** Beside `systems`, a risk
  has `third_parties`: identifiers from Pallas's register. Each must be in
  the register, named once; one whose relationship has ended may stay named
  where it already was and is never newly named. A third party is never a
  scope: the risk belongs to whoever in the company relies on it.
- **A risk reaches a third party in two ways** (Mike, 2027-01-01): by
  naming it, or by naming a system the register says depends on it. Both
  count towards what is at stake at the third party, and every view says
  which way each risk reaches it. A risk on a large system therefore counts
  at each of that system's suppliers; the figure is what rides on systems
  the supplier serves, not a share of blame, and the views word it so.
- **A parent carries its subsidiaries** (Mike, 2027-01-01). Where the
  register says one third party belongs to another, every risk that
  reaches the subsidiary reaches the parent too, at any depth, marked as
  through that subsidiary. Each risk counts once at the parent. The
  subsidiary's own figure is unchanged, and an ended subsidiary carries
  nothing up.
- **A loss names the third party behind it.** A reported loss or near miss
  may name a third party, as it may name a system. The record of what a
  supplier has cost is then kept where the supplier is, and is there when
  its risks are estimated again and when its contract is renewed.
- **A third party nobody has thought about is an action.** A third party
  still in use that no active risk reaches, by either way, is listed for
  the risk function, those serving the most critical systems first (10.10).
  An ended third party still named by an active risk is an action for the
  risk's owner. One third party reached by risks in several scopes, with
  no driver linked from two of those scopes, is a shared condition nobody
  has modelled (10.6): the risk function is asked to make it a driver, and
  nothing is linked by itself. One driver shared across two of the scopes
  settles it; not every risk on a large system need be linked.
- **What is at stake is published.** The `risk` feed gains one record for
  each third party in use: how many active risks reach it, in which
  scopes, the band, whether a breach is open, and the money figures under
  the `risk-figures` grant, as for a system (10.8). Pallas can show it on
  the third party's record and where its contract is decided; Nomos beside
  its third-party inventory.
- **What Aletheia does not hold.** How secure a third party is. Pallas
  holds legal facts only, and Nomos's third-party posture is an idea there,
  not yet a feed. When Nomos publishes posture for each third party it is
  read as readings of a condition (10.9), keyed to the register's
  identifier (asked of Nomos: Nomos #130); nothing here waits for it.
  Nomos's first two counts for each third party (the systems recorded as
  depending on it, and reported connections to it that no record accounts
  for) are offered as indicators like its others and shown beside the
  third party on `list_third_parties` (`readings`).

Built in four steps, each its own change:

1. Risks name third parties: `third_parties` on a risk, checked against
   the register; `list_third_parties` (legal facts, the systems each
   serves, the risks that reach it and how); `list_risks` by third party;
   a sanctions match carries the third party so it is shown on the risks
   that reach it; an ended third party still named is an action.
2. Losses name a third party, and `list_third_parties` gives what each has
   cost in confirmed losses.
3. The risk function's actions: a third party in use that no risk reaches,
   and one reached from several scopes with no driver in common.
4. The third-party record on the risk feed, and the asks of Pallas and
   Nomos to show it.

### 10.12 A wider driver network

Designed 2027-01-01, from a review of the literature
(`docs/driver-network-review.md`; the sources and how each was read are in
`docs/research/driver-network/`). Status: all eight steps are built.

The review's finding is that the network's form is the one to keep.
Dependence built from named shared causes, each a judgement about one thing
given another, is what the actuarial profession recommends in place of
judging correlations, and nothing more elaborate can be identified from the
ranges a company can give. It also says what cannot be done at the number of
losses one company sees, and these are decided against: learning the
network's structure from losses, estimating a correlation or a contagion
model from losses that fell in the same year, and validating the dependence
with a statistical score. What takes their place is what a regulated insurer
does: show what the tail rests on, compare it with other views of what moves
together, and keep a record.

- **The dependence bracket** (step 1; `get_dependence`). A scope's expected
  loss and tail, four ways, from the same register:
  - *nothing shared:* every risk exactly as it is, in years of its own. Each
    risk's trials are put in an order of their own, so its distribution,
    with everything its drivers do to it, is untouched, and it shares no
    year with another.
  - *as specified:* the measures the scope is held to, before the allowance
    for what the register does not contain.
  - *with an unnamed cause:* see the next point.
  - *all together:* every risk's worst years in the same years, which is the
    sum of the risks' own tails and the most that sharing could do.

  The difference between the first two is the share of the tail that is
  there only because risks share causes (`tail_from_sharing`). Each driver
  and condition that two or more of the scope's risks are linked to is then
  ranked by what it adds: the register is simulated again with that one
  cause decoupled, each linked risk seeing it in as many years but in years
  of its own, and the cause `adds` the tail as specified less that tail.
  This is the measure of a link's weight, so it says which strengths are
  worth evidence, and it is why this step comes first. A condition counts
  for a risk it is linked to and for a risk whose working control it
  weakens. Only direct links are decoupled: what a cause does through
  another driver it influences stays shared. Every view is also given at a
  further tail (99%), because a shared cause rarer than one year in twenty
  lies wholly beyond the first and shows only there; that figure rests on a
  hundredth of the trials and is noisier, and the view says on how many.
  The risks that weigh most in the tail are paired, and a pair is shown
  where both have a loss in the same simulated year more often than chance
  and the number of trials would give. Risks that share no cause with
  another are listed with their part of the tail: they are simulated as
  independent of everything, which is an assumption (6.2).

  Nothing in the bracket is a measure anyone is held to, and it changes
  none. Money only: intangible risks are left out. A scope's page links to
  the same view ("What moves together"), on a page of its own because it
  simulates the register again for each shared cause.
- **A shared cause nobody named** (step 2). The causes in the network are the
  ones somebody thought of, and the error from the ones nobody did runs one
  way: too little clustering. The bracket's third view adds one: present in
  a share of years (`unnamed_cause_probability`, 0.1), it multiplies every
  risk's frequency (`unnamed_cause_multiplier`, 3), scaled so that each
  risk's expected frequency is what it was. It widens the tail and leaves
  expected loss alone. Its size cannot be grounded in data, which is why it
  is a view beside the measures and never part of them, why both numbers
  are settings, and why `get_dependence` takes others to try.
- **The record of what moved together** (step 3). A loss or near miss may say
  which `incident` it was part of, a label the records of one incident
  share, and which drivers were present when it happened
  (`drivers_present`; an empty list says none was, and saying nothing is not
  that). Both are kept and update nothing: no estimate, no driver's belief,
  no link. `get_dependence` shows them beside the simulation: for each
  shared driver, of the confirmed events on its risks that say, how many
  say it was present; and each incident that caused events on more than one
  risk, which nothing in the simulation can yet produce. They are recorded
  now because they cannot be rebuilt later, and read as a record, never as
  a test: too few years will ever be on it to prove or refute a link.

- **A third party's failure as a driver** (step 4). If an event at a
  supplier is recorded as separate incidents on each risk it reached, each
  risk's frequency can look right while the tail of the whole is
  understated. So a driver may be a third party's failure: it names the
  `third_party` (Pallas's identifier), the `event` (outage, breach or
  insolvency; one driver for each, since they differ in how likely they are
  and in what they reach) and the `tolerance`, which says what counts as
  the failure for this company: an outage longer than it can bear, not any
  outage. The probability is the chance of that, and a public figure for
  how often the supplier is down is not it. The rest is what every driver
  already is: a range held as a belief, evidence, influences (a parent's
  failure bringing on a subsidiary's), and links from risks with a
  multiplier or `requires`.

  Nothing is linked by itself. `model_third_party_as_driver` (10.11) now
  carries what the driver should say, and the failures of others in the
  third party's group already held as drivers. Once one exists,
  `link_risks_to_third_party_driver` shows the risk function each risk that
  reaches the third party and is not linked to it, nor proposed to be, with
  what the risk is linked to now. A link is a change to a risk and waits
  for the risk's owner like any other, because it changes what the risk's
  own frequency means: its rate in a year without the failure.
  `list_third_parties` gives each one's `drivers`, and the bracket then
  shows what the failure adds to the tail.

- **Size as well as frequency** (step 6). A driver that only multiplies
  rates leaves every loss it brings a separate event of unrelated size, and
  the literature's finding is that shared events and linked sizes move a
  tail more than shared rates do. A driver link may therefore say two more
  things, beside or instead of its frequency multiplier:
  - `severity_multiplier`: each of the risk's losses in a year the driver
    is present is that many times as large. The risk's magnitude then reads
    as the size of a loss in a year without the driver, as its frequency
    already does.
  - `strikes`: the driver being present in a year is one *incident*, and
    with this chance it causes one loss on this risk, beside the risk's
    other events. Every risk the incident strikes has its loss in the same
    simulated year, which is the shared incident with several losses. The
    loss is sized from the risk's own magnitude, and part of that draw is
    the incident's own, shared by every risk it strikes, so the losses are
    large or small together (`incident_size_dependence`, 0.5: the
    correlation between the logarithms of the sizes, each against what is
    usual for its risk). That number is an assumption nothing a company
    records could fix, so it is a setting.

  What makes a risk's events more or less frequent, its drivers aside (its
  controls on frequency, controls elsewhere, conditions, the risks that
  raise it), does the same to the chance it is struck; what acts on the
  size of its losses acts on this one. Something that cannot be undone
  still happens once. A driver that stays once present is a state and not
  an incident, so a link to one may not say `strikes`. The loss counts as
  an event of the risk for everything that follows from one: what the risk
  raises, the chance of an intangible harm, the loss to others.

  Decoupling a driver in the bracket parts its incidents too, so what an
  incident `adds` to the tail is measured like any other shared cause, and
  `incidents` on the record (step 3) now has something in the simulation
  to be read beside. Not yet: an incident with a duration of its own, from
  which the size of each loss would follow (an outage of so many hours
  against each system's price, 10.10). What is observed of a struck risk is
  still counted as that risk's events; whether a recorded loss was the
  incident's is on the record (`incident`, `drivers_present`) and updates
  nothing.

- **Memory from year to year** (step 7). A driver was either drawn afresh
  each year or, if `persistent`, there for good. Most outside conditions
  are neither: a recession or a supplier in distress lasts a while and
  ends, and bad years that come in runs are what several years add up to
  more than the same years scattered. So a driver may say it `stays`: where
  it was present in a year, the chance it is held over into the next
  whatever else happens; where it is not held, the next year is drawn as
  any year is. The chance is a number, or a range (`stays_range`) held as a
  belief: drawn once for a simulated future and kept for all its years, as
  the driver's own probability is. A condition's `stays` may be given as a
  range in the same way (`stays_range`), so that not knowing how long a bad
  band lasts is part of the horizon.

  Like `persistent`, this changes nothing about the next 12 months: the
  driver's probability is still its chance in the year ahead, and the
  measures budgets are held to do not move. It changes the horizon (10.6),
  where the driver is then present in more of the later years than its
  yearly chance: with a chance p and staying s, it settles at
  p / (1 - s(1 - p)). The belief about staying is stated and not updated:
  nothing yet scores it against how long the driver did last, which waits
  for a record of drivers by year.

- **Prompts for links that may be missing** (step 8). Risks that share no
  cause are simulated as having nothing to do with each other, and whether
  that is a judgement or an omission nobody can tell from the register. So
  the register is used to ask. Where two or more active risks depend on the
  same system, by naming it or through a working control that names it, and
  some pair of them shares no driver and no condition and neither raises
  the other, the risk function has an action (`review_possible_link`), one
  for each such system, listing the pairs. It is a question and never a
  finding: sharing a system is a reason to ask whether one cause would
  reach both, and no evidence of how strongly. Nothing is linked by itself
  and no strength is suggested. The risk function either models the cause
  (a condition on the system or the team behind it, or a driver, with the
  links proposed to the risks' owners as ever) or says there is none
  (`mark_risks_independent`, with the reason), and the pair is not offered
  again. A pair is offered once, under the first system it shares. Third
  parties are asked about in their own actions (step 4).

- **How a link is asked for** (step 5). A multiplier is hard to judge and
  easy to anchor on. What a person can judge is how often something
  happens in one kind of year and in another. So a link may be said that
  way, and the multiplier follows:
  - a risk's link to a driver as `frequency_with` and `frequency_without`:
    how often the risk happens in a year the driver is present, and in a
    year it is not. The multiplier is their ratio.
  - a driver's influence on another as `chance_with` and `chance_without`:
    the second driver's chance in a year the first is present, and in a
    year it is not. The multiplier is the ratio of their odds.

  Both figures are kept as said and shown with the link, so that a later
  reader sees the judgement and not only what was derived from it. Giving
  the multiplier outright still works; giving both is refused where they
  disagree.

  *What the links add up to is shown back.* Multipliers stack, and the
  product is a claim nobody was asked about. `get_risk` gives
  `with_every_driver_present`: how many times as frequent, and how many
  events a year, when every driver that makes the risk likelier is present
  at once. `get_driver` gives `chance_with_every_influence` likewise. Where
  that figure is absurd, a link is too strong, or the causes are not
  separate.

  *A range on the strength.* A link may carry a `multiplier_range`. The
  strength is then drawn once for a simulated future, around the stated
  multiplier and as wide as the range, and kept for all its years, as every
  other belief is. Being unsure how much a driver matters then widens the
  tail in the years the driver is present and changes nothing in the
  others. With a range and nothing else, the multiplier is the range's
  middle as a ratio. The drivers a condition follows and the drivers a
  control moves take the same forms: two chances and a range on the
  multiplier. For a condition they are the chance it is out of its first
  band in a year the driver is present and in one it is not, which is
  exactly what multiplying the odds of every later band does. For a
  control they are the driver's chance in a year the control works and in
  one it does not.
- **The years on record, and what was stated scored against them** (after
  the eight steps; `driverrecord.py`). What is observed of a driver was a
  count: present in so many of so many years. An observation of one
  calendar year may now say which (`year` on `submit_driver_evidence`):
  each year is recorded once, a year still running only as present, and
  it moves the driver's belief as any observation does. Those years are
  the record, and two stated beliefs are held against it, each as a
  condition's links are (10.7): the record is predicted with what was
  stated and without it, and the log of the ratio says which is the
  better account. A link's strength: the risk's confirmed events in the
  years the driver was present and in the years it was not, for the time
  the risk was on the register, against the stated multiplier and against
  no link, holding the number of events fixed. A link that `requires` the
  driver is contradicted by one event in a year on record as absent.
  Whether it stays: of the years after a year it was present, in how many
  it was present again, against the stated `stays` (or always, for one
  that is persistent) and against a year drawn afresh; where nothing was
  stated, whether it has stayed more often than chance would have it.
  Each score is shown with its counts (`record` on a risk's link,
  `stays_record` on a driver), and is put to the risk function
  (`review_driver_link`, `review_driver_stays`) only at ten to one
  against on three events or years or more. Nothing here changes a
  simulation: a few years prove little, and a link is its owner's to
  change. Not scored: a link that `strikes` (an incident's loss cannot be
  told from the risk's own on the record), a link's effect on size, the
  influences between drivers, and what a condition follows or a control
  moves. A driver held as a fixed number takes no evidence, and so has no
  years until the risk function gives it a range. Controls and conditions
  that changed over the same years are not allowed for.
- **An incident with a length** (after the eight steps). Step 6 made the
  losses one incident causes large or small together by a shared share of
  each draw, which says they are related and not how. Where the incident
  is an outage, how is known: it lasts some hours, and each thing it stops
  costs so much an hour. A driver whose being present is one incident may
  be given its length (`lasts_hours`, a range, by the risk function), and
  a link that `strikes` may then say what an hour of it costs on that risk
  (`cost_per_hour`, a range, the risk owner's). The loss the incident
  causes there is the length times the cost of an hour: the length is
  drawn once for the incident in a simulated year and is the same for
  every risk it strikes, and the cost of an hour is each risk's own draw.
  Both are read as the spread of one quantity, as a magnitude is. A link
  with no cost of an hour is sized from the risk's magnitude as in step 6,
  and the risk's own events are untouched. Not for a driver that stays. A
  tier's price (10.10) still sets no magnitude: where a link strikes and
  says no cost, `get_risk` shows what the tiers of the systems the risk
  names would price an hour at, as an offer to its owner. Not yet: hours
  that cost more the longer the incident runs, and scoring the length and
  the cost of an hour against confirmed losses that give hours.
- **Trying the network** (after the eight steps; `what_if`). A what-if may
  hold a driver at a chance of being present in a year (`set_driver`: 1
  for the year it happens, 0 for a world without it), whatever is believed
  of it, whatever influences it and whatever the year; and may put a link
  in place of a risk's own, add one, or drop one (`set_link`,
  `remove_link`), given as a proposal gives it and checked as one is. The
  answer is the scope's measures before and after, as for any what-if, and
  for a driver held, the share of simulated years it is present in before
  and after. Nothing is recorded, and a decision cannot carry these: a
  link is changed by proposing the change to the risk, and a driver by the
  risk function.

## 11. Phasing

1. **Core.** Scope tree, register, ledger, simulation, roll-up, budgets and
   states, tool interface. Risks entered by hand or by a person's agent.
   *Built.*
2. **Accountability.** Breach records, responses, escalation, acceptance,
   attribution of exposure changes. *Built.*
3. **Platform agents in one pilot domain.** Discovery and update agents with
   connectors for that domain; autonomy tiers. *Built, with the Claude Code
   runner, the Claude API and Claude Managed Agents, and the briefing agent.* The pilot domain is cyber and
   technology, since FAIR practice and loss data are most mature there.
4. **Calibration.** Loss events, scoring, source weights. *Built.*
5. **Breadth.** Further domains; the decision model and the driver
   network. *Both are built, and two further domains, third parties and
   suppliers and operational risk, have their connectors and evaluation
   scenarios.*
6. **Conditions inside the company.** Inside conditions with observed state
   and bands, and the indicators that measure them, with red lines derived
   from budgets; then links from conditions to controls; then losses that
   record conditions, and links that are learned and scored (10.7).
   *Built: conditions, indicators and red lines; links to controls;
   decisions that set conditions; losses that record them; learned and
   scored links; and a reader that follows a feed by cursor: readings, and
   Nomos's findings and control results.*

## 12. Decisions taken

| Question | Decision |
|---|---|
| Budget unit | Money, as a loss distribution |
| First-version coverage | Domain-agnostic core; pilot domain is cyber and technology, then third parties and suppliers, and operational risk |
| Unpriceable harm | Intangible risk category, limited by probability per harm class |
| Intangible harm classes | Life and safety; licence to operate; integrity to start with; the risk function defines others |
| Acceptance above an intangible limit | CEO only, fixed term, reported to the board |
| Intangible breaches | Immediate effect, 2-business-day response, parent informed at once |
| Tail confidence level | 95% expected shortfall |
| Upside | A decision's gain is weighed beside the loss it adds, in the same simulated years, and never netted; budgets limit loss only |
| Budget period | Annual, reviewed quarterly, forward-looking 12-month exposure |
| Re-orgs | Budget follows the risks; breaches and acceptances transfer and are reconfirmed |
| Default thresholds | Moderate (see 6.5) |
| What moves together | A hand-built driver network, kept (10.12, 2027-01-01). Not learned from losses, and not validated by a score: a company sees too few. Shown by a bracket of views and a record instead |
| The name "world model" | Dropped for "driver network" (Mike, 2027-01-01): it now means a learned model, which this is not |
| Force on breach | Inform and escalate; never block |
| Agent autonomy | Tiered by materiality |
| Deployment | One company, internal |
| Org model | Own scope tree, seeded by sync |
| Budget setting | Top-down; parent approves reallocation |
| Diversification credit | On the tail limit only, measured from shared drivers on the shared trials, and only as far as the risk function allows; none by default |
| Estimation | Bayesian: priors updated by evidence and actual losses as they arrive |
| Observed vs judged updates | Observed evidence updates automatically at any size; judged evidence follows the autonomy tiers |
| Stack | Python, PostgreSQL, MCP tool interface; see [STACK.md](STACK.md) |
| Agent runtime | Pluggable: Claude Code with a developer login for testing, then Claude API and Claude Managed Agents for production |
| Tool interface | Task-level tools; see [TOOLS.md](TOOLS.md) |
| What-if | In the first tool interface, read-only |
| Human UI | Read-only web view plus approvals for human-only actions |
| Internal conditions | Held as drivers owned by a scope, with observed state in a few bands; they may weaken controls as well as raise risks |
| First inside conditions | Change volume, a major migration in flight, staffing against plan in teams that run controls, and the age of the patch backlog |
| Levels of a condition | Bands, a handful at most; a continuous effect only if a band proves too coarse |
| A condition's effect on controls | One change in odds per band, shared by the controls it touches; a control may be given its own range, and departs from the shared one as far as its own tests show |
| Key risk indicators | Measurements of a condition's state, not risk measures; where red begins is derived from the budget; scored through the condition's links |
| Systems | Named by risks and controls by Nomos system id; never a scope (10.8) |
| Pallas's expected controls | Obligations a control says it meets; gaps are signals and actions, never automatic changes (10.8) |
| What the risk feed shows | Bands by default; money figures only under a separate grant (10.8) |
| Sanctions screening | Pallas's third-party register; the supplier CSV only without Pallas (10.8) |
| Pricing an outage | By the system's tier: a price for an hour down, set by the risk function, offered where a loss has no cost and counted only as confirmed (10.10) |
| A tier the record contradicts | Flagged to the risk function, the system's owner and the risk feed; changed only by the owner in Nomos (10.10) |

| What is at stake at a third party | The risks that name it, the risks on systems that depend on it, and those that reach its subsidiaries, each marked with which; published on the risk feed (10.11) |

## 13. Open questions

Upside is carried by decisions, weighed beside risk and never netted (10.5).
The stack is in [STACK.md](STACK.md) and the tool interface in
[TOOLS.md](TOOLS.md). None is outstanding at the design level.

### Ideas for later

Not decided; recorded so they are not lost.

1. **Indicators from the siblings.** Taken up: designed in 10.9
   (2026-12-12).
2. **A wider driver network.** Extend the driver network (10.6) to more
   drivers, to operational conditions, and to third parties. Taken up: a
   literature review (`docs/driver-network-review.md`, 2027-01-01) ranks
   the steps, which are designed in 10.12.
3. **Operational risk from tiers and checks.** Taken up: designed in 10.10
   (2027-01-01).
4. **Third parties as entities.** Taken up: designed in 10.11
   (2027-01-01).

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
- A. Gelman et al., *Bayesian Data Analysis* (3rd ed.). Updating, hierarchical
  pooling, and predictive checks.
- D. Tasche, "Capital Allocation to Business Units and Sub-Portfolios: the
  Euler Principle" (arXiv:0708.2542); C. Acerbi and D. Tasche, "Expected
  Shortfall: a natural coherent alternative to Value at Risk"
  (arXiv:cond-mat/0105191). Subadditivity and tail contributions.
