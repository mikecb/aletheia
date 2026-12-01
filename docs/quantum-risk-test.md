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
- **Progress so far.** Most human web traffic through Cloudflare used
  post-quantum key exchange by late 2025, while F5 reports whole sectors at
  about a third
  ([Cloudflare](https://blog.cloudflare.com/pq-2025),
  [F5](https://www.f5.com/labs/articles/2026-state-of-pqc-on-the-web)).

The yearly chance of arrival was set so that ten years add up to the survey's
range. The company, its risks, their rates and the inventory scan are
invented.

## How it was entered

| The risk | In the register |
|---|---|
| A CRQC exists | A persistent driver, 3.2% to 6.5% a year |
| Recorded traffic is decrypted later | A priced risk that happens only with the driver |
| Signatures can be forged | An intangible risk (integrity), only with the driver |
| Still on disallowed algorithms at the deadline | An intangible risk (licence to operate) |
| The migration breaks something | An ordinary priced risk |
| Migrating to post-quantum algorithms | Controls on the first two |
| The Google estimate | Judged evidence on the driver |
| An inventory scan: 14 of 40 signing keys migrated | Tests of the control |

## What the engine said

| Forged signatures (integrity) | 12 months | 5 years | 10 years |
|---|---|---|---|
| No migration | 1.9% | 16% | 33% |
| After the Google estimate | 2.0% | 16% | 34% |
| Migration as planned | 0.4% | 5% | 15% |
| After the inventory scan | 1.0% | 11% | 26% |

A CRQC exists in 5% of simulated first years, 23% of fifth years and 40% of
tenth years.

- **The horizon view earns its place.** At 12 months this looks like a 1% to
  2% problem. Over ten years, unmigrated, it is one in three.
- **A scan moved the long-run number more than the headline news did.** A
  twenty-fold cut in the cost of the attack moved the ten-year figure by a
  point. Finding the migration a third done moved it by eleven. That is the
  right order: the company controls one of them.
- **In money, over 12 months, harvested traffic is 82% of the tail** and the
  migration's own outages are the rest.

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

1. **A chance that rises over time.** The driver has one yearly chance. Set to
   match the survey at ten years, it says 5% in the next 12 months, which is
   far more than experts say about the near term. Set to match the near term,
   it would understate ten years. The survey itself is a curve, and the engine
   takes one number.
2. **Money has no horizon.** The largest quantum risk for most companies,
   recorded traffic decrypted later, is priced, so the horizon view does not
   show it at all. It should report the chance of a priced risk happening, and
   its cumulative loss, over the same years.
3. **Exposure that is already banked.** Traffic recorded before the migration
   stays readable after it. The control here cuts the risk from the day it is
   recorded, as if it protected the past. The real question is Mosca's: how
   long the data must stay secret, plus how long the migration takes, against
   when the machine arrives. The engine has no place for the first two.
4. **A date is not a chance.** The standards deadline is known: nothing before
   2030, then a step. Entered as a rate, it shows 2% this year and 19% over
   ten, which is the wrong shape on both ends.
5. **A defence that completes over time.** A migration is 35% done now and
   planned to be done by 2030. A control has one reliability, so the plan
   cannot be entered, only today's position.
6. **Only-if.** A risk that cannot happen without its driver has to be written
   as a tiny rate with a multiplier of 2,000. It works, and it is not how
   anyone would state it.

## What this adds to the list

The AI test asked for one-way events, controls with side effects and
reliability that depends on a driver. This one asks for things that are mostly
about time:

1. **A driver whose chance changes by year**: a short table (this year, in
   five, in ten) in place of one number. This also fixes gap 1 of this test
   and makes survey curves enterable as published.
2. **The horizon for priced risks**: chance of a loss, and cumulative loss.
3. **Dated changes**: a control that takes effect or completes on a date, a
   risk that starts on a date. This covers migration plans and deadlines, and
   is the same mechanism as a defence that matures.
4. **"Only if" links**: a risk that needs its driver.

The first three share one idea, that the register can know about the calendar,
and together they are what would make the horizon a plan and not only a
projection.
