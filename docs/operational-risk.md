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
condition's state instead and produces no signal (DESIGN 10.7).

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
