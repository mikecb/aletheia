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

1. **The horizon.** The engine answers "what could happen in the next 12
   months". His risk is a hazard that rises with capability over several
   years, and arrival is permanent: once powerful AI exists it stays. The
   engine redraws each driver every year. Using the register's own numbers:

   | Autonomy catastrophe | 12 months | 5 years | 10 years |
   |---|---|---|---|
   | If each year is a fresh draw (what the engine implies) | 1.0% | 4.7% | 9.1% |
   | If arrival is permanent (his structure) | 1.0% | 9.1% | 22% |

   The 12-month figure is the same; the long-run figure differs by a factor of
   two or more. A budget set on a 12-month number understates a risk like
   this, and the engine has no way to say so.
2. **One-way events.** It "only has to materialize once." Frequency times
   magnitude treats a takeover or a permanent autocracy as something that
   could recur next year. There is no notion of a state you cannot leave, so
   irreversibility has no weight beyond the probability.
3. **Defences that worsen other risks.** Care in development trades against
   the race with autocracies. Arming democracies raises the risk of abuse at
   home. Surveillance against bio attacks leads toward a surveillance state. A
   control here only reduces one factor of one risk.
4. **Risks that cause other risks.** He conditions risks two to five on the
   first being solved, and says economic anger degrades the response to
   everything else. A driver can influence a driver, but a risk that has
   happened cannot raise another.
5. **A defence that depends on timing.** Interpretability is a race: mature in
   five to ten years, against powerful AI in one to two. Its reliability
   should rise over time and fall with capability. A control's reliability is
   a single belief with no clock.
6. **Harm outside the firm.** Almost all the harm he describes falls on people
   outside the company creating it. A company-scoped register would show a
   frontier developer almost none of it. We had to make civilisation the
   "company" to see it, and then nobody owns the top.
7. **Harm classes.** There is no class for loss of freedom or for
   concentration of power; integrity was the nearest fit and is not the same
   thing.
8. **Unknown unknowns.** His fifth category cannot be entered. The register
   is silent about it, and silence reads as zero.
9. **Calibration has nothing to work with.** Sources are scored against
   losses that happen. For an event that happens at most once, no score ever
   arrives, so judgements about these risks are never checked.

## What would close the gaps

In rough order of value for the effort:

1. **A horizon view.** Report each intangible limit over 12 months, 5 years
   and 10 years, with drivers that can be marked as permanent once present.
   This is the largest gap and the most contained change: the simulation
   already has what it needs.
2. **Irreversible as a property of a risk.** Mark a risk as one-way, report
   the cumulative chance of ever reaching it, and never let a quiet period be
   read as headroom.
3. **Controls with side effects.** Let a control raise a factor of another
   risk as well as lower its own, so that a trade-off appears as one.
4. **Reliability that changes with a driver.** Let a control's reliability
   depend on whether a driver is present, so a defence can fail exactly when
   it is needed.
5. **An "unmodelled" allowance.** A stated reserve against what the register
   does not contain, so that the absence of a risk is not shown as its
   absence.
6. **More harm classes**, or let the risk function define them.

The first two are also what the longer-horizon company risks would need:
regulatory change, a technology shift, a slow loss of licence to operate.
