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
| Recorded traffic is decrypted later | A priced risk that happens only with the driver |
| Signatures can be forged | An intangible risk (integrity), only with the driver |
| Still on old algorithms after the 2029 deadline | An intangible risk (licence to operate) that starts on 1 January 2030 |
| The migration breaks something | An ordinary priced risk |
| Migrating to post-quantum algorithms | Planned controls with dates: key exchange by end 2027, signatures by mid 2029, old algorithms retired by September 2029 |
| The Google estimate | Judged evidence on the driver |
| An inventory scan: 14 of 40 signing keys migrated | Tests of the control |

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
| No migration | 0.2% | 6% | 28% |
| After the Google estimate | 0.3% | 6% | 31% |
| Migration as planned | 0.3% | 4% | 12% |
| After the inventory scan | 0.3% | 5% | 22% |

| Money | This year | Year 5 | Year 10 |
|---|---|---|---|
| Expected loss in that year, no migration | $1.0M | $3.0M | $11M |
| Tail loss in that year, no migration | $10M | $48M | $191M |
| Tail loss in that year, migration as planned | $10M | $15M | $58M |
| Chance recorded traffic has been read, no migration | 0.2% | 5% | 24% |
| The same, key exchange migrated by end 2027 | 0.2% | 2% | 8% |

A CRQC exists in 0.5% of simulated first years, 9% of fifth years and about
40% of tenth years.

- **The deadline arrives before the machine probably does.** With 2029 as the
  date, the largest risk inside five years is being found on old algorithms,
  at 65% if nothing is done, against 6% for a forged signature. For this
  company the next three years are a delivery problem with a date on it, and
  the quantum computer is what the date is for.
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
- **A scan moved the long-run number more than the headline news did.** A
  twenty-fold cut in the cost of the attack moved the ten-year figure by about
  three points. Finding the signing migration a third done moved it by ten.

## Where it fits

1. **The persistent driver is the right object.** One condition, shared by
   every quantum risk, that stays once it arrives.
2. **Evidence on the driver reaches every risk at once.** The Google result
   was entered once.
3. **The defence is a belief that tests update.** An inventory scan is a test
   of a migration, and the estimate moved without anyone restating the risk.
4. **Inside the limit this year, outside it over time** is exactly what the
   horizon's comparison with the limit is for.

## Where it does not

1. **A chance that rises over time** (since addressed). The driver had one
   yearly chance. Set to match the survey at ten years, it said 5% in the next
   12 months, far more than experts say about the near term.
2. **Money has no horizon** (since addressed). The largest quantum risk for
   most companies, recorded traffic decrypted later, is priced, so the horizon
   view did not show it at all.
3. **Exposure that is already banked.** Traffic recorded before the migration
   stays readable after it. The control here cuts the risk from the day it is
   recorded, as if it protected the past. The real question is Mosca's: how
   long the data must stay secret, plus how long the migration takes, against
   when the machine arrives. The engine has no place for the first two.
4. **A date is not a chance** (since addressed). The deadline is known:
   nothing before it, then a step. Entered as a rate, it showed 2% this year
   and 19% over ten, the wrong shape at both ends.
5. **A defence that completes over time** (since addressed). A control had
   one state, in place or not, so a migration plan could not be entered.
6. **Only-if.** A risk that cannot happen without its driver has to be written
   as a tiny rate with a multiplier of 2,000. It works, and it is not how
   anyone would state it.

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

Entering the curve also exposed a fault: fitting a belief to a very small
probability range (0.1% to 1%) silently produced a belief centred near zero.
The fit now works on the log-odds scale and is tested down to ranges of a few
in a hundred thousand.

## What is still open

1. **Exposure already banked** (gap 3): how long data must stay secret
   against when the machine arrives. The planned key exchange here is credited
   with protecting traffic that was recorded before it.
2. **"Only if" links** (gap 6): a risk that needs its driver.
3. **A plan is all or nothing.** A migration that is 35% done today and
   finishes in 2029 is entered as one planned control, or as two. Progress
   along the way is not a number the register holds.
