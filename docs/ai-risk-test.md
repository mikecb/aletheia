# A stress test: AI risk as Dario Amodei describes it

**What this is.** Aletheia was designed around a company's cyber and technology
risks over a rolling 12 months. This test enters a very different risk, the one
set out in Amodei's essays, and asks where the engine's picture agrees with his
and where it cannot represent what he says. It is a test of the engine's shape,
not a forecast.

**Sources.** "The Adolescence of Technology" (January 2026) is the risk essay;
"Machines of Loving Grace" (October 2024) is the upside; "The Urgency of
Interpretability" (April 2025) is about one defence. All three were read in
full.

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
4. **Risks that cause other risks.** He conditions risks two to five on the
   first being solved, and says economic anger degrades the response to
   everything else. A driver can influence a driver, but a risk that has
   happened cannot raise another.
5. **A defence that depends on timing.** Interpretability is a race: mature in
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
7. **Harm classes.** There is no class for loss of freedom or for
   concentration of power; integrity was the nearest fit and is not the same
   thing.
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

## What would close the gaps

In rough order of value for the effort:

1. **A horizon view.** Done: see above.
2. **Irreversible as a property of a risk.** Done: see above.
3. **Controls with side effects.** Done: see above.
4. **Reliability that changes with a driver.** Let a control's reliability
   depend on whether a driver is present, so a defence can fail exactly when
   it is needed.
5. **An "unmodelled" allowance.** Done: see gap 8 above.
6. **More harm classes**, or let the risk function define them.

The first two are also what the longer-horizon company risks would need:
regulatory change, a technology shift, a slow loss of licence to operate.
