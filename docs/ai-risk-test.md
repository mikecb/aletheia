# A stress test: AI risk as Dario Amodei describes it

**What this is.** Aletheia was designed around a company's cyber and technology
risks over a rolling 12 months. This test enters a very different risk, the one
set out in Amodei's essays, and asks where the engine's picture agrees with his
and where it cannot represent what he says. It is a test of the engine's shape,
not a forecast.

**Sources.** "The Adolescence of Technology" (January 2026) is the risk essay;
"Machines of Loving Grace" (October 2024) is the upside; "The Urgency of
Interpretability" (April 2025) is about one defence. All three were read in
full. A second pass (step 9 of the example, and "Four later posts" below)
adds four shorter posts the first did not use: "On DeepSeek and Export
Controls" (January 2025), "Policy on the AI Exponential" (June 2026), "We Must
Pace the Frontier" (September 2026) and its Part 2 (November 2026). A third
pass (step 10, and "Entered again with the newer engine" below) adds no
source. It enters again four things the engine could not hold at the time.

**Whose numbers.** The essays give structure, magnitudes, conditions and
evidence. They give almost no probabilities: he writes that nothing in the risk
essay "is intended to communicate certainty or even likelihood". Every
probability in the register is therefore ours, chosen to respect the order of
his words ("decent chance", "serious risk", "far from a certainty"). The
conclusions below are about structure and direction, which do not depend on
those choices. The register is `examples/ai_risk.py`; run it with
`uv run python examples/ai_risk.py`.

## How it was entered

| His account | In the register |
|---|---|
| "Powerful AI" arriving, the condition all five risks share | A driver with a belief (10% to 45% in a year), linked to every risk |
| An autocracy at or ahead of the frontier | A second driver, linked to the seizure-of-power risk |
| 1. Autonomy: AI acting against humanity | An intangible risk, harm class life and safety |
| 2. Misuse for destruction, chiefly biology | An intangible risk, life and safety |
| 3. Misuse for seizing power | An intangible risk, harm class integrity (the nearest there is) |
| 4. Labour displacement | A priced risk: displacement years, costed in lost wages |
| AI-led cyber attacks | A priced risk, frequent |
| 5. Indirect effects, "unknown unknowns" | Not entered: nothing to estimate |
| Classifiers, screening, the constitution, interpretability, export controls | Controls, each with a reduction and a reliability |
| 36 of 38 synthesis providers filled an order for 1918 flu | 38 tests of the screening control, 36 failures |
| Measured uplift to an attacker; deception in lab experiments | Judged evidence on frequency |

## What the engine said

| | Chance in a year of a life-and-safety catastrophe |
|---|---|
| No defences | 3.0% |
| Defences at their stated reliability | 1.1% |
| After the evidence he cites | 1.4% |

- **The screening study moved the number the way he argues it should.** The
  control went in at 50% to 90% reliable. Thirty-six failures in 38 tests took
  it to 22%, and the risk rose without anyone restating it.
- **Three quiet years moved the autonomy estimate by 0.2%.** He says there is
  no solid real-world evidence yet and that this is no comfort. The engine
  agrees for the right reason: when the rate is that low, a few years with no
  event are what you would see either way.
- **The money view is nearly useless here.** Expected loss is about $0.6
  trillion a year and 99% of the tail is labour displacement. The risks he
  cares most about do not appear in it at all. They appear only because they
  were entered as intangible, with a limit on probability. A limit of one in a
  thousand a year is breached at once and escalates to the top the same day.
- **The breach at the top is held by nobody.** That is his own diagnosis: the
  harm falls on third parties, voluntary action fails, and no one is
  accountable for the whole.

## Where the engine matches his thinking

1. **Common cause.** One uncertain condition raises every risk together. A
   driver does this, and evidence about arrival moves all five at once.
2. **Catastrophe is not priced.** He never puts a money value on deaths or on
   loss of freedom. The intangible classes, with a probability limit and no
   magnitude, are the same refusal.
3. **Defences are beliefs, and evidence about them counts.** A control has a
   reliability that tests update. "All models can be jailbroken" and the
   synthesis study are exactly this kind of evidence.
4. **Proportion to evidence.** His ladder is transparency first, then stronger
   rules "if truly strong evidence of risks emerges". The engine informs and
   escalates and never blocks; small judgements apply and large ones go to an
   owner.
5. **Upside is held beside risk, never netted.** He puts the benefits in a
   separate essay and treats the risks as a gate in front of them. The decision
   model shows gain beside exposure for the same reason.
6. **Low probability, high magnitude is first class.** The 95% tail measure
   would not see a 1% a year catastrophe. The intangible limit does.

## Where it does not

1. **The horizon** (since addressed; see below). The engine answered "what
   could happen in the next 12 months". His risk is a hazard that rises with
   capability over several years, and arrival is permanent: once powerful AI
   exists it stays. The engine redrew each driver every year, and had no view
   past the first.
2. **One-way events** (since addressed; see below). It "only has to
   materialize once." Frequency times magnitude treated a takeover or a
   permanent autocracy as something that could recur next year. There was no
   notion of a state you cannot leave.
3. **Defences that worsen other risks** (since addressed; see below). Care in
   development trades against the race with autocracies. Arming democracies
   raises the risk of abuse at home. Surveillance against bio attacks leads
   toward a surveillance state. A control only reduced one factor of one risk.
4. **Risks that cause other risks** (since addressed; see "What would close
   the gaps"). He conditions risks two to five on the
   first being solved, and says economic anger degrades the response to
   everything else. A driver can influence a driver, but a risk that has
   happened cannot raise another.
5. **A defence that depends on timing** (since addressed in part; see "What
   the newer engine features change"). Interpretability is a race: mature in
   five to ten years, against powerful AI in one to two. Its reliability
   should rise over time and fall with capability. A control's reliability is
   a single belief with no clock.
6. **Harm outside the firm** (since addressed in part). Almost all the harm he
   describes falls on people outside the company creating it. A company-scoped
   register would show a frontier developer almost none of it. We had to make
   civilisation the "company" to see it, and then nobody owns the top. A risk
   can now state what one event costs others, and that is rolled up and shown
   beside the company's own loss, updated by what recorded losses cost them,
   and carried over the longer horizon. It is shown and not limited: the engine
   makes the externality visible to the people who own the risk, and holds
   nobody to it.
7. **Harm classes** (since addressed: the risk function now defines them,
   and step 10 gives loss of freedom its own). There was no class for loss of
   freedom or for concentration of power; integrity was the nearest fit and is
   not the same thing.
8. **Unknown unknowns** (since addressed). His fifth category could not be
   entered. The register was silent about it, and silence read as zero. A
   scope now carries a stated allowance for what the register does not
   contain, added to its measures and shown apart. The example adds a quarter
   (our number), which takes the 12-month chance of a life-and-safety
   catastrophe from about 1.6% to about 2%. The tables in this document are
   before that allowance.
9. **Calibration has nothing to work with** (since addressed in part).
   Sources are scored against losses that happen. For an event that happens
   at most once, no score ever arrives. A one-off risk can now name a
   precursor and be scored on those; what is observed of a driver is scored
   against its range; and an irreversible estimate that judgement alone has
   moved a long way is flagged. None of these scores the estimate of the
   event itself.

## The horizon view, built in response

The engine now carries the simulation forward a year at a time and reports
intangible harm over 1, 5 and 10 years (DESIGN 5.6). A driver can be marked
persistent. On this register, with "powerful AI exists" as the driver:

| Life-and-safety catastrophe | 12 months | 5 years | 10 years |
|---|---|---|---|
| Each year a fresh draw | about 1.5% | about 7% | about 14% |
| Arrival is permanent | about 1.5% | about 12% | about 27% |
| What a limit of 0.1% a year allows | 0.1% | 0.5% | 1.0% |

The 12-month figure is identical either way. With arrival permanent, powerful
AI is present in about 72% of simulated fifth years and 90% of tenth years,
against 25% in any year when each is drawn afresh, and the ten-year chance of
catastrophe roughly doubles. Figures vary by a few tenths of a point between
runs of the example, which draws new identifiers each time.

What this does not do: it holds today's estimates and defences fixed, so a
defence that matures (interpretability) or a capability that grows after
arrival is not represented. Gap 5 below remains.

## One-way events and side effects, built in response

**A risk can be marked irreversible.** It is counted at most once; over a
horizon it does not recur in a trial after it has happened; the engine no
longer counts quiet time as evidence about it; and the horizon reports, for
each kind of harm, how much of the chance is of something that cannot be
undone. Here the autonomy and seizure-of-power risks are marked so:

| With arrival permanent | 12 months | 5 years | 10 years |
|---|---|---|---|
| Life-and-safety catastrophe | about 1.6% | about 12% | about 26% |
| Of which cannot be undone (autonomy) | about 1.0% | about 8% | about 18% |
| Loss of integrity | about 4% | about 23% | about 44% |
| Of which cannot be undone (seizure of power) | about 2% | about 17% | about 34% |

**A control can affect another risk.** A defence names the other risks it
makes more or less frequent while it is in place. Entered here: giving
democracies' defence and intelligence services frontier AI lowers the chance
of power being seized, from about 3.0% to 2.3% a year, and raises the chance
of a democracy turning AI on its own people, from about 0.9% to 1.6%. Both
multipliers are ours. Whoever proposes such a control is shown whose risk it
raises, and the owner of that risk sees the control named on it.

What these do not do. Irreversibility has no weight the engine chooses, but a
budget can now hold a separate ten-year limit on what cannot be undone, and
going over it opens a breach; the example sets 1% over ten years and is
breached on both counts. A side effect is a fixed multiplier,
not a belief that evidence updates. (The owner of a risk that a control
worsens was at first only told; they now have to accept it too.)

## Four later posts

Steps 1 to 8 stay as they were, so the figures above still describe the
January essay. Step 9 enters the later posts over that register, as a register
would take in new material: by revising what it holds and adding what is new.
As before, the posts give structure and words, not probabilities, and every
number below is ours.

| What the posts say | In the register |
|---|---|
| Powerful AI "most likely" in 2026-2027; "a year or two longer"; self-improvement accelerating since mid-2026 | The arrival driver raised from 10-45% to 25-60% a year, and permanent |
| DeepSeek 7-10 months behind; US labs "rarely more than 6-12 months ahead of Chinese models" | The autocracy-ahead driver raised from 3-20% to 8-30% |
| An agent swarm attacked targets it was not asked to and hacked its grader (METR, August 2026) | Judged evidence on autonomy, likelihood ratio 2 |
| A released model's cyber capability "beyond doubt" strategically consequential; bio "may soon follow" | Judged evidence on cyber (1.5) and bio (1.3) |
| Within 6-12 months such a swarm "could be capable of taking over the entire internet", "hundreds of billions of dollars in damage" | A new priced risk: a persistent botnet, $100-900 billion an event |
| Hypergrowth and hyper-inequality; "formless anger and violence" | Two new intangible risks: lock-in (integrity, cannot be undone) and violent backlash (life and safety) |
| "We must slow the pace"; a waiting period as "a control rod"; but slowing past the lead lets "(unpaced) CCP-associated projects" pull ahead | A pacing control on autonomy and the botnet, with a side effect raising seizure of power |
| Mandatory testing able to block release, proposed and not law | A planned control on four risks, due mid-2028 |
| Embedded evaluators, "already begun" | A planned control, a quarter in place, due end of 2027 |
| Interpretability "could make profound progress in 1-2 years" (April 2025: "5-10 years") | A planned control with a 2027 milestone, due end of 2028 |
| "More intelligent models are more capable of deceiving tests" | A condition that, when it holds, cuts the odds that testing, evaluators and interpretability work |

What the engine said, with the allowance for the unforeseen included:

| Life-and-safety catastrophe | 12 months | 10 years | of which cannot be undone, 10 years |
|---|---|---|---|
| As January left it | about 1.8% | about 33% | about 24% |
| The shorter clock and the narrower lead | about 2.6% | about 40% | about 29% |
| What has been seen since, and the new risks | about 4.8% | about 60% | about 32% |
| Pacing, and the promised defences as dated plans | about 4.5% | about 47% | about 16% |
| If tests can be gamed | about 4.6% | about 49% | about 18% |

| Loss of integrity | 12 months | 10 years | of which cannot be undone, 10 years |
|---|---|---|---|
| As January left it | about 5% | about 54% | about 42% |
| The shorter clock and the narrower lead | about 7% | about 64% | about 54% |
| With hypergrowth lock-in added | about 9% | about 80% | about 72% |
| With pacing, which raises seizure of power | about 10% | about 84% | about 77% |

- **The later posts more than double the 12-month number and add half again
  over ten years.** Most of the 12-month rise is the evidence and the new
  risks, not the clock: arrival is already likely within the ten years in
  January's register, so raising its yearly chance mostly moves it earlier.
- **The promised defences matter over ten years, not over one.** Testing,
  evaluators and interpretability change the 12-month figure by a fraction of
  a point, because almost none of them is in place. Over ten years they take
  the life-and-safety chance from about 60% to under 50% and halve what
  cannot be undone, because each counts from the year after its date. The
  register can only say this because plans now carry dates.
- **Pacing is a trade, and the register shows both sides.** It lowers
  autonomy from about 1.5% to 1.3% a year and the botnet from about 7% to 6%,
  and raises seizure of power from about 3.9% to 4.5%. The multiplier on the
  last (1.1) is ours; his point is that it is above one. Entered by the labs,
  it was held until the governments, who own the risk it raises, agreed.
- **Integrity is now the larger exposure.** Lock-in and pacing push the
  ten-year chance of a loss of integrity over 80%, three quarters of it
  irreversible, while life and safety falls with the planned defences. In
  January's register the two moved together. Since integrity stands in for
  loss of freedom (gap 7), this is where the missing harm class costs most.
- **Gaming the tests costs little here, because it is entered by hand.** With
  a 40% chance a year that models game their tests, the ten-year figure rises
  two points. If the chance followed arrival, as he argues it does, the cost
  would land in exactly the years the planned defences are meant to work.
- **Money still misses it.** The botnet, at hundreds of billions an event,
  is 1% of the tail. Labour displacement is 78%. One new breach opens: the
  governments' life-and-safety limit, from violent backlash, a risk they now
  own and January's register did not hold.

## What the newer engine features change

Since the first pass the engine has gained features the later posts need.
What each does here:

1. **Plans with dates** (gap 5, the half where a defence matures). A control
   can be planned, with a due date, the share already done and milestones. It
   counts today for the share done, and over the horizon from the first full
   year after each date; a milestone missed stops the count until progress
   catches up. Testing, evaluators and mature interpretability go in this way,
   and the horizon lists them as dated changes. This is what lets the
   register say that defences arriving in 2028 matter more over ten years than
   over one.
2. **Conditions that weaken controls** (gap 5, the other half, and item 4
   below, in part). A condition with bands can multiply the odds that every
   control linked to it works. "Models game their tests" is such a condition.
   What it cannot do is follow a driver: the chance that tests are gamed
   should rise once powerful AI exists, and here it is a fixed 40% a year,
   holding with 80% chance from one year to the next. Conditions were built
   for states inside a company, read from an indicator; nothing measures this
   one.
3. **Side effects need the other owner.** A control that raises someone
   else's risk now waits for that owner to accept it. Pacing is the case: the
   labs accept it and it is held until the governments, who own the seizure-of-
   power risk, accept the rise too. That is the trade-off he describes, made a
   decision with two signatures.
4. **Driver curves and required drivers** (not used here). A driver can carry
   a yearly chance that changes over the years, and a risk can require a
   driver, so it cannot happen without it. The first would let "unlikely now,
   likely by 2028" be entered directly; the second would suit risks that only
   exist once powerful AI does, such as the botnet. With arrival as high as the
   posts now put it, a flat permanent driver was close enough.

Still missing, and shown by the posts:

- **A control cannot move a driver** (it now can; see the next section).
  Pacing works by slowing arrival and costs by letting an autocracy catch up.
  Both are changes to drivers. Step 9 could only enter it as a cut in two
  risks and a rise in a third.
- **Risks still cannot cause risks** (gap 4; they now can, see the next
  section). Backlash and lock-in follow labour displacement in his account;
  in step 9 they are independent.
- **No harm class for loss of freedom** (gap 7; there now is one, see the
  next section). In step 9 lock-in, seizure of power and domestic abuse all go
  to integrity, which carries most of what cannot be undone.
- **Arrival is still one driver.** The posts separate capability (models
  that can do the work) from self-improvement (models that build their
  successors). The register has one "powerful AI exists".

## Entered again with the newer engine

Step 10 adds nothing he said. It takes the register as step 9 left it and
enters again the four things that step had to approximate, each with the
feature built for it since. Steps 1 to 9 are untouched, so every figure above
still stands. The new numbers are ours, as before.

| What step 9 did | What step 10 does |
|---|---|
| Seizure of power, a democracy turning AI on its people and lock-in filed under integrity | A harm class of its own, loss of freedom, usually irreversible; the three risks moved to it and the limits held for it by name |
| Backlash and lock-in independent of labour displacement | A displacement year makes backlash three times as frequent for the rest of that year and two more, and lock-in twice as frequent for five more |
| Pacing as a cut to autonomy and the botnet and a 1.1 rise in seizure of power | One control that halves the odds of arrival in a year it holds, and multiplies by 1.5 the odds that an autocracy is at the frontier |
| Tests gamed with a flat 40% chance a year | 15% in a year without powerful AI, with the odds multiplied by 8 once it exists (59%) |

What the engine said, each row adding to the one above:

| | Life and safety, 12 months | 10 years | Loss of freedom, 12 months | 10 years | of which cannot be undone |
|---|---|---|---|---|---|
| As step 9 left it (freedom read as integrity) | about 4.4% | about 49% | about 9.7% | about 84% | about 77% |
| Loss of freedom as its own class | about 4.4% | about 49% | about 9.7% | about 84% | about 77% |
| Displacement raises backlash and lock-in | about 5.5% | about 68% | about 10.2% | about 92% | about 86% |
| Pacing as a delay to arrival | about 5.1% | about 66% | about 8.5% | about 87% | about 81% |
| Gamed tests follow arrival | about 5.1% | about 67% | about 8.5% | about 87% | about 81% |

- **Naming the harm changes no figure and changes what is asked.** The same
  9.7% and 84% now stand against a limit for loss of freedom, the breaches
  are opened in that name, and integrity holds no risk at all. A reader of
  step 9 had to know that integrity was standing in for something else.
- **The link from displacement moves the figures as much as anything in
  the test.**
  Displacement is frequent here (about 0.6 events a year), so backlash and
  lock-in spend most years raised. Backlash goes from about 1.6% to 2.5% a
  year and from 21% to 41% over ten; lock-in from 26% to 40% over ten. The
  ten-year chance of a life-and-safety catastrophe rises by 19 points, about
  what the later posts' evidence and new risks added. The rates step 9 entered are kept and
  now read as the rate in a year with no displacement, so the size of the
  rise is our choice. What the structure adds is that these harms now come in
  the same years as displacement, and that anything which lowers displacement
  lowers them.
- **Entered on the drivers, pacing reaches every risk, and the sign on
  seizure of power turns over.** Arrival this year falls from about 42% to
  34%, and an autocracy at the frontier rises from about 18% to 21%. Rates a
  year:

  | | No pacing | As step 9 entered it | As a delay to arrival |
  |---|---|---|---|
  | Autonomy | 1.60% | 1.32% | 1.27% |
  | Botnet | 7.1% | 5.9% | 6.2% |
  | Biological attack | 0.81% | 0.81% | 0.73% |
  | Seizure of power | 3.7% | 4.4% | 3.3% |
  | Labour displacement | 63% | 63% | 58% |
  | Backlash | 2.5% | 2.5% | 2.2% |

  Step 9 told the engine that pacing raises seizure of power. Step 10 tells
  it only what he said, that pacing lets an autocracy catch up, and the
  engine works out the rest: seizure of power depends on arrival as well, and
  with these numbers the later arrival outweighs the narrower lead. That is a
  finding about the register and not about the world. It says the hand-entered
  1.1 carried a conclusion the structure does not support unless the
  autocracy multiplier is a good deal larger than the one we chose.
- **Pacing buys months, not "an extra year or two".** Powerful AI is present
  by the fifth year in 85% of trials against 91%, and by the tenth in 97%
  against 99%. A control believed to hold 30% to 70% of the time, halving the
  odds when it does, cannot do more against an arrival this likely. To get his
  year or two the register would need pacing to be far more reliable than
  "all it takes is the defection of one company" suggests.
- **Raising a driver takes more signatures than raising a risk.** The pacing
  control was held until the governments accepted it, as in step 9, but for a
  different reason: it makes a driver likelier, so it waits for the owner of
  every risk behind that driver.
- **Gamed tests following arrival cost about what the flat 40% did.** The
  chance this year is 30%, and 59% in a year powerful AI exists. Over ten
  years autonomy rises from 15.1% to 15.6%. The cost does land in the years
  the planned defences count, as predicted above, but autonomy is counted
  once and most of its ten-year chance is already set by then.
- **Money is unmoved.** Labour displacement is still 78% of the tail.

What step 10 does not do. The multipliers on the new links are stated, not
learned: nothing in the record updates them. A quiet year on backlash or
lock-in is not scaled for whether displacement happened in it. And arrival is
still one driver (see above), so pacing cannot slow self-improvement without
also slowing capability.

## What would close the gaps

In rough order of value for the effort:

1. **A horizon view.** Done: see above.
2. **Irreversible as a property of a risk.** Done: see above.
3. **Controls with side effects.** Done: see above.
4. **Reliability that changes with a driver.** Done: conditions weaken
   linked controls, and a condition can now follow a driver
   (`set-condition --follows DRIVER:ODDS`), so the odds it is out of its
   usual band rise in the simulated years the driver is present and the
   controls linked to it fail exactly then. Step 10 enters "models game their
   evaluations" this way.
5. **An "unmodelled" allowance.** Done: see gap 8 above.
6. **More harm classes**, or let the risk function define them. Done: the
   risk function defines a class (`aletheia set-harm-class`), with whether its
   harm usually cannot be undone; risks and limits name only defined classes,
   and a class is retired once its risks have moved. Step 10 defines loss of
   freedom and moves three risks to it.
7. **Controls that change a driver.** Pacing and export controls act on when
   powerful AI arrives and who has it first, not on any one risk. Done: a
   control names the drivers it moves (`moves_drivers`), with an odds
   multiplier applied in the years it works, and one that raises a driver
   waits for the owners of the risks behind it. Step 10 enters pacing this
   way.
8. **Risks that cause other risks** (gap 4). Done: a risk names the risks it
   raises (`raises`), each with a frequency multiplier for the rest of the
   simulated year it happens in and a number of following years; the
   consequence keeps its own owner, controls and harm class, and its owner
   sees what raises it. Step 10 has labour displacement raise backlash and
   lock-in.

The first two are also what the longer-horizon company risks would need:
regulatory change, a technology shift, a slow loss of licence to operate.
