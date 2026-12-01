# A second stress test: quantum computers and a company's cryptography

**What this is.** The AI test put a civilisation-scale risk into a
company-scale engine. This one is a company's own risk, so it sits where the
engine was designed to sit, and it uses the horizon view built after the first
test. What makes it hard is its shape in time. Nothing happens until a machine
exists that can break today's public-key cryptography (a "CRQC"). The data it
would expose is being recorded now. The defence is a migration that takes
years and has regulatory dates attached.

The register is `examples/quantum_risk.py`; run it with
`uv run python examples/quantum_risk.py`.

## What it rests on

Unlike the AI essays, this subject has published numbers. These are as
reported by secondary coverage; the primary documents were not opened.

- **When.** The Global Risk Institute's 2025 expert survey puts a CRQC within
  10 years at 28% to 49%, and within 15 years at 51% to 70%
  ([GRI](https://globalriskinstitute.org/publication/quantum-threat-timeline-report-2025b/),
  [summary](https://postquantum.com/security-pqc/quantum-threat-timeline-report-2025/)).
- **Getting cheaper.** A Google paper in March 2026 put breaking 256-bit
  elliptic curves at under 500,000 physical qubits, about a twenty-fold
  reduction on earlier estimates
  ([Google](https://research.google/blog/safeguarding-cryptocurrency-by-disclosing-quantum-vulnerabilities-responsibly/),
  [Physics World](https://physicsworld.com/a/new-findings-shorten-the-road-to-cryptographically-relevant-quantum-computers/)).
- **Dates.** NIST's final IR 8547 (October 2026) deprecates quantum-vulnerable
  public-key algorithms after 2030 and disallows them after 2035
  ([CSA note](https://labs.cloudsecurityalliance.org/research/csa-research-note-nist-ir8547-pqc-transition-20261030-csa-st/),
  [Help Net Security](https://www.helpnetsecurity.com/2026/10/28/nist-post-quantum-cryptography-migration-roadmap/)).
  The dates organisations now set for themselves are earlier: Google and
  Cloudflare are both reported to have moved their targets to 2029
  ([SecurityWeek](https://www.securityweek.com/google-slashes-quantum-resource-requirements-for-breaking-cryptocurrency-encryption/amp/)).
  The register takes the end of 2029 as the deadline that bites.
- **Progress so far.** Most human web traffic through Cloudflare used
  post-quantum key exchange by late 2025, while F5 reports whole sectors at
  about a third
  ([Cloudflare](https://blog.cloudflare.com/pq-2025),
  [F5](https://www.f5.com/labs/articles/2026-state-of-pqc-on-the-web)).

The chance of arrival is entered as a curve: 0.1% to 1% in the next 12 months
and 8% within five years (both ours), and the survey's midpoint of 38.5% within
ten. The company, its risks, their rates and the inventory scan are invented.

## How it was entered

| The risk | In the register |
|---|---|
| A CRQC exists | A persistent driver with an arrival curve |
| Recorded traffic is decrypted later | A priced risk that requires the driver, whose exposure lasts seven years |
| Signatures can be forged | An intangible risk (integrity) that requires the driver |
| Still on old algorithms after the 2029 deadline | An intangible risk (licence to operate) that starts on 1 January 2030 |
| The migration breaks something | An ordinary priced risk |
| Migrating to post-quantum algorithms | Planned controls with dates: key exchange by end 2027 (protecting new traffic only), signatures by mid 2029, old algorithms retired by September 2029 |
| The Google estimate | Judged evidence on the driver |
| An inventory scan: 14 of 40 signing keys migrated | Progress on the plan: 35% done |

## What the engine said

These are from the register as it stands now, after the changes this test
prompted (below). The register's clock is 1 December 2026, so year 5 begins in
December 2030 and year 10 in December 2035. Figures move a little between
runs.

| Past the 2029 deadline on old algorithms (licence to operate) | 12 months | 5 years | 10 years |
|---|---|---|---|
| No migration | 0 | 65% | 96% |
| Old algorithms retired by September 2029, as planned | 0 | 17% | 45% |

| Forged signatures (integrity) | 12 months | 5 years | 10 years |
|---|---|---|---|
| No migration | 0.17% | 6% | 28% |
| After the Google estimate | 0.18% | 6% | 31% |
| Migration as planned | 0.18% | 3.4% | 12% |
| After the inventory scan finds it 35% done | 0.14% | 3.0% | 12% |

| Money | This year | Year 5 | Year 10 |
|---|---|---|---|
| Expected loss in that year, no migration | $0.9M | $3.2M | $11M |
| Tail loss in that year, no migration | $8M | $53M | $174M |
| Tail loss in that year, migration as planned | $8M | $40M | $41M |
| Chance recorded traffic has been read, no migration | 0.2% | 4.4% | 25% |
| The same, new key exchange from end 2027 | 0.2% | 3.8% | 12% |

A CRQC exists in 0.5% of simulated first years, 9% of fifth years and about
40% of tenth years.

- **The deadline arrives before the machine probably does.** With 2029 as the
  date, the largest risk inside five years is being found on old algorithms,
  at 65% if nothing is done, against 6% for a forged signature. For this
  company the next three years are a delivery problem with a date on it, and
  the quantum computer is what the date is for.
- **Protection arrives late for what is already recorded.** New key exchange
  from the end of 2027 protects new traffic. Traffic recorded before then
  stays readable for the seven years it matters, so by year five the plan has
  cut the chance of it being read from 4.4% to only 3.8%, and the year-five
  tail from $53M to $40M. Most of the benefit comes after 2030. The date that
  matters for this risk is not 2029 but as soon as possible: every month
  before the change adds a month of traffic that stays exposed until the
  mid-2030s.
- **The plan leaves a real residue.** Even on plan, the deadline risk is 17%
  by year five and 45% by year ten, because the plan is entered as 70% to 95%
  reliable and that doubt recurs every year. That is the number to argue
  about: how sure anyone is that the old algorithms will be gone everywhere.
- **A plan is shown as a plan.** The migration lowers nothing in the next 12
  months, and the engine says so.
- **The horizon view earns its place.** At 12 months this is invisible: a
  fraction of a percent, and about $1M of expected loss, more than half of it
  the migration's own outages. In year ten, unmigrated, the tail is about
  twenty times larger and forged signatures are better than one in four.
- **Customers stand to lose more than the company.** With what exposed
  traffic would cost the customers whose data it is entered beside what it
  would cost the company (both ranges ours), the 12-month tail loss to others
  is about $29M against the company's own $8M. It is shown beside the
  company's figures and counted against no limit.
- **Progress counts when it is recorded, and only as far as it goes.** The
  scan finding 14 of 40 signing keys migrated lowers this year's figure by
  about a fifth, where the plan alone changed nothing. The ten-year figure
  does not move, because the plan was already taken to complete in 2029.

## Where it fits

1. **The persistent driver is the right object.** One condition, shared by
   every quantum risk, that stays once it arrives.
2. **Evidence on the driver reaches every risk at once.** The Google result
   was entered once.
3. **The defence is a belief that tests update**, and a plan whose progress
   can be recorded as it is made.
4. **Inside the limit this year, outside it over time** is exactly what the
   horizon's comparison with the limit is for.

## Where it does not

1. **A chance that rises over time** (since addressed). The driver had one
   yearly chance. Set to match the survey at ten years, it said 5% in the next
   12 months, far more than experts say about the near term.
2. **Money has no horizon** (since addressed). The largest quantum risk for
   most companies, recorded traffic decrypted later, is priced, so the horizon
   view did not show it at all.
3. **Exposure that is already banked** (since addressed). Traffic recorded
   before the migration stays readable after it. The control cut the risk
   from the day it was recorded, as if it protected the past.
4. **A date is not a chance** (since addressed). The deadline is known:
   nothing before it, then a step. Entered as a rate, it showed 2% this year
   and 19% over ten, the wrong shape at both ends.
5. **A defence that completes over time** (since addressed). A control had
   one state, in place or not, so a migration plan could not be entered.
6. **Only-if** (since addressed). A risk that cannot happen without its driver
   had to be written as a tiny rate with a multiplier of 2,000. It worked, and
   it is not how anyone would state it.

## What was built in response

1. **A driver's chance can change by year.** A driver takes a `later` table
   (the yearly chance from each year on), or, for a persistent driver, an
   arrival curve as a survey publishes it (`arrives_within`: the chance it has
   arrived within n years). Evidence on the driver moves the later years with
   the first.
2. **The horizon covers money.** Expected and tail loss in each of years 1, 5
   and 10, held to the yearly limits as each year comes; the running total;
   and for each priced risk the chance it has happened by then.

3. **Dated changes.** A risk can have a start date: it is in the register
   and in the horizon from the year its date falls in, and joins the 12-month
   measures when the date comes (the engine records that it has started). A
   control can be planned for a date: it lowers nothing today, and the horizon
   counts it from the first full year after its date. Once that date passes
   without the control being recorded as in place, the horizon stops counting
   it and shows it as overdue.

4. **Banked exposure.** A risk can say how long what is exposed stays worth
   having, and a control can be marked as protecting only what is created
   after it. Such a control covers nothing on the day it goes in and more as
   the older exposure ages out, reaching its full effect only after that many
   years. This is Mosca's point (how long the data must stay secret, plus how
   long the migration takes, against when the machine arrives) carried by the
   simulation rather than stated as an inequality.

5. **Risks that require a driver.** A link can say that the risk cannot
   happen without its driver. The risk's frequency is then stated as its rate
   in a year when the driver is present ("if the machine exists, traffic is
   read in 10% to 60% of years"). Quiet time is not counted as evidence for
   such a risk, since it is quiet whenever the driver is absent.

6. **Progress on a plan.** A planned control can be recorded as part done.
   That share counts today, in the 12-month measures; the rest counts when
   the plan is due. If the date passes, what was done still counts and the
   rest does not.

Entering the curve also exposed a fault: fitting a belief to a very small
probability range (0.1% to 1%) silently produced a belief centred near zero.
The fit now works on the log-odds scale and is tested down to ranges of a few
in a hundred thousand.

## What is still open

1. **Exposure built evenly** (since addressed). A risk can now say how much
   exposure each calendar year created, so a year with far more sensitive
   traffic counts for more.
2. **Progress is a share, not a path.** The horizon does not assume a plan
   advances between now and its date; it credits what is recorded and then
   the whole. A plan that will deliver steadily is understated in between.
