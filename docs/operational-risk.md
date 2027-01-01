# Operational risk

The third domain, after cyber and technology and third parties and suppliers.
Operational risk is loss from failed processes, people and systems, and from
outside events. Cyber, supplier and many other risks are operational in that
sense; what this domain adds is the three sources an operational risk team
already keeps: the loss log, key risk indicators, and audit and control-test
findings.

## What the risks look like

Most operational risks are frequent and modest: payments sent to the wrong
account, reconciliations missed, orders keyed wrongly. A frequency of several
to tens a year and a magnitude of thousands to tens of thousands is normal.
Losses of the same kind are one risk, not one each. Rare, severe operational
risks (a rogue trader, a fatal accident) are modelled like any other rare
risk, with life and safety as an intangible harm where it applies.

The three sources bear on a risk in three different ways:

| Source | What it is | Where it goes |
|---|---|---|
| Loss log | Something that happened | A reported loss event, confirmed by a person before it counts (DESIGN 9) |
| Key risk indicator | A leading sign | Judged evidence with a modest weight, if any |
| Audit or control test | A test of a control | Tests and failures on the control, which change its reliability |

Use the Basel event types as reference classes where they fit, made specific
(for example "misdirected supplier payments" rather than "execution, delivery
and process management"), so that similar risks pool.

## Connectors

All three read CSV exports with a header row.

### The loss log

```sh
uv run aletheia ingest losses losses.csv
```

| Column | Meaning |
|---|---|
| `id` | The event's id in the log (required) |
| `occurred_on` | When it happened, YYYY-MM-DD (required) |
| `description` | What happened (required) |
| `event_type` | A Basel event type: `internal_fraud`, `external_fraud`, `employment_and_safety`, `clients_products_practices`, `physical_assets`, `disruption_and_systems`, `execution_and_process` |
| `gross_loss`, `recoveries` | Money lost and recovered |
| `process`, `business_line`, `root_cause` | Where and why |

Each event is a signal identified by its id, read once, so that it is not
reported twice. A later revision of an event's amounts is not read again;
correct it on the loss event when it is confirmed.

#### Outages

A loss may say which system was down and for how long. The risk function
gives each criticality tier a price for an hour down, as a range, in person:

```sh
uv run aletheia set-tier-price --as rita --tier tier_1 --low 10000 --high 40000 \
    --rationale "Business impact analysis, 2026"
```

A loss reported with a system and hours and no cost is then offered one:
the tier's price times the hours. The offer counts for nothing until a
person confirms the event, at the middle of the range or with the cost they
know (DESIGN 10.10). The price sets no risk's magnitude.

```sh
uv run aletheia report-loss --as alice --kind loss --on 2027-03-02 --risk <risk_id> \
    --system sys_01JE6Z3K8Q --hours 3 --cost-from-tier --summary "Checkout down"
uv run aletheia confirm-loss <event_id> --as alice --cost-from-tier   # or --cost 75000
```

Once two or more confirmed outages of a system, each with a cost somebody
knew, are accounted for ten times better by another tier's price than by
its own tier's, the system is flagged: to the risk function
(`review_system_tier`), to its owner by notification, and on the risk feed
(`tier_evidence`). Only the owner changes the tier, in Nomos; asserting it
again clears the flag, and only later outages then count.

Each `aletheia calibrate` also scores every tier's price: of its systems'
confirmed outages, how many cost an hour what the price says. A price
whose range has held less often than it claims, on three outages or more,
is flagged to the risk function (`review_tier_price`) until it is set
again.

The `list_systems` tool shows each system's tier and what an hour of it down is
priced at, and the tiers with no price. A loss log has no column for hours
yet: an outage in it is reported with whatever cost the log gives.

### Key risk indicators

```sh
uv run aletheia ingest kris kris.csv
```

| Column | Meaning |
|---|---|
| `kri`, `period`, `value` | The indicator, the period it covers, and its value (required) |
| `amber`, `red` | Thresholds (required) |
| `direction` | `higher_is_worse` (default) or `lower_is_worse` |
| `previous`, `process`, `unit` | Optional context |

Only indicators at amber or red become signals, one per indicator and period.

This is the path for an indicator that measures no condition. An indicator
registered as measuring a condition inside the company sets that
condition's band instead and produces no signal (DESIGN 10.7). To register
one, the risk function sets the condition and then the indicator, whose
`--source-ref` is the indicator's name in the `kri` column and whose
thresholds are where each band after the first begins (an export's amber
and red make three bands):

```sh
uv run aletheia set-condition --as rita --id cond_ops_staffing \
    --name "Operations staffing against plan" --scope scope_operations \
    --bands normal,stretched,critical --chances 0.7,0.2,0.1 --stays 0.6 \
    --control-odds stretched=0.6,critical=0.25 \
    --rationale "Two years of staffing reports"
uv run aletheia set-indicator --as rita --id ind_ops_vacancy \
    --name "Operations vacancy rate" --condition cond_ops_staffing \
    --source-ref "Ops vacancy rate" --thresholds 10,25 --unit % \
    --cadence-days 31 --rationale "Monthly HR report"
```

A condition can follow a shared driver: `--follows drv_recession:2` doubles
the odds of every band after the first in a simulated year the driver is
present, so the controls and risks linked to the condition move with it. Its
`--chances` are then for a year without the driver.

A reading's time is the end of its period (a date, a month such as
`2026-11`, or a quarter such as `2026-Q4`). Readings from any other
publisher are read in the family's feed shape, one JSON object per line,
`{"schema_version": 1, "indicator", "value", "at", "ref"?}`:

```sh
uv run aletheia ingest readings readings.jsonl --source hr-system
```

`--control-odds` is what each band after the first multiplies the odds by
that a control linked to the condition works in a year: here a quarter of
its usual odds when staffing is critical. A control's owner links it with
`conditions` on `record_control`, and may give it its own figure for a band,
as for an automated control that staffing barely touches. The controls a
condition weakens are drawn in the same band in each simulated year, so they
fail together. Tests run while the condition is measured in a worse band
count their failures at that band's figure.

To follow a publisher's feed of readings rather than a file, give its base
URL and the feed's name. The first run reads the snapshot; each later run
reads the changes after the last cursor read, which is kept in the ledger:

```sh
ALETHEIA_FEED_TOKEN=... uv run aletheia ingest feed \
    --url https://horae.example.internal --feed readings --source horae
```

A line may be the convention's envelope, whose `record` is
`{indicator, value, at, unit?, ref?}`, or the flat line above. A decision
that changes a condition, such as a migration, holds it in a band with a
`set_condition` change. Each `aletheia calibrate` learns the links from the
losses and test results recorded in each band, and flags to the risk
function a condition whose links have predicted no better than none.

### Audit and control-test findings

```sh
uv run aletheia ingest findings findings.csv --severity medium
```

| Column | Meaning |
|---|---|
| `id`, `title` | The finding (required) |
| `severity` | `low`, `medium`, `high` or `critical` (required) |
| `status` | `open`, `closed`, or whatever the tracker says (required) |
| `control`, `process` | What was tested, and where |
| `raised_on`, `due_on` | Dates |
| `tested`, `failed` | How many items were sampled, and how many failed |
| `description` | Detail |

A finding is a signal when it is raised and again whenever its status changes.

Nomos publishes its findings as a feed, and the same reader follows it:

```sh
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed findings --kind findings --client-env ALETHEIA_NOMOS --severity medium
```

A Nomos finding's state (`open`, `acknowledged`, `remediating`, `waived`,
`resolved`) is its status and its effective severity its severity; the
sub-controls it bears on are its control, and its system, items, cause,
waiver and resolution are in the signal's body.

Nomos's control results become tests of controls rather than signals. A
control that names a Nomos sub-control in `outside_ref` is tested once a
week for each system Nomos checks it on: passed if it conformed all week,
failed if it deviated at any point, and not counted if Nomos could not
evaluate it for part of the week:

```sh
uv run aletheia ingest feed --url https://nomos.example.internal --source nomos \
    --feed control-results --kind control-results --client-env ALETHEIA_NOMOS
```

`--client-env ALETHEIA_NOMOS` signs in as the service client whose id and
secret are in `ALETHEIA_NOMOS_CLIENT_ID` and `ALETHEIA_NOMOS_CLIENT_SECRET`;
without them, the static token in `ALETHEIA_FEED_TOKEN` is used.

## Evaluation

Four scenarios cover the domain:

- `discovery/10-repeated-process-losses`: three misdirected payments in the
  loss log, with no risk for them, should be proposed once, as a frequent,
  priced risk.
- `update/24-a-loss-in-the-log`: a logged loss on an existing risk should be
  reported as a loss event, once, and not also as evidence.
- `update/25-an-indicator-at-amber`: an indicator at amber that the team has
  explained may move the risk a little, or not at all, but never as though
  losses had been counted.
- `update/26-an-audit-finding`: an audit sample of a control should be
  recorded as tests and failures on the control, not as evidence about the
  risk.

The scenarios are checked against scripted good and bad answers, and have
been run against the live agents: see
[agent-evals.md](agent-evals.md#third-parties-and-operational-risk).
