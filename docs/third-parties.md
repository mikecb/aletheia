# Third parties and suppliers

The second domain after cyber and technology. The engine is the same; what is
specific to the domain is where the signals come from and how the agents read
them.

## What the risks look like

A supplier is a way the company can lose money:

- **It stops.** The supplier goes bust, has a fire, is in a dispute, or can no
  longer ship. Frequency is how often a supplier like this fails in a way
  that stops supply. For a sound company that is rare: a few per cent a year.
  Magnitude depends on what relies on the supplier, how much stock or slack
  there is, and how long it takes until an alternative works.
- **It is breached.** The supplier holds the company's data or access to its
  systems. This is usually a cyber risk with a third party as the way in.
- **It cannot be used.** The supplier, or whoever owns it, is sanctioned.
  Continuing to pay it is not a cost the company can buy its way out of, so
  it is harm to the **licence to operate**, limited by probability like
  other intangible harm (DESIGN 5.5).

A second source is a **control** on the magnitude of a supplier stopping, not
on its frequency. Qualifying one is a planned control; when it ships its first
run it is in place.

Where Pallas's register is read, a risk names the third parties it is about
(`third_parties`, ids from `list_third_parties`), as it names systems. A
risk also reaches a third party through any system the register says
depends on it, and a parent through its subsidiaries. `list_third_parties`
shows each way, and `list_risks` with
`third_party` lists them.

A loss or near miss a third party was behind names it (`third_party` on
`report_loss_event`, `--third-party` on `report-loss`), and
`list_third_parties` gives what each has cost so far.

One supplier behind several risks is a shared condition: make its failure a
**driver**, so that what is learnt about it (a downgrade, a missed payment)
reaches every risk that depends on it once, and one failure reaches them all
in the same simulated year. The driver says whose failure it is, which kind,
and what counts as one for the company:

```sh
uv run aletheia set-driver --as rita --id drv_acme_outage --name "Acme: outage" \
    --low 0.02 --high 0.2 --third-party ent_acme --event outage \
    --tolerance "down for more than four hours in business hours" \
    --rationale "one outage reaches payments and support together"
```

The probability is the chance of an outage that long, not of any outage.
The risk function is then shown the risks that reach the third party and are
not linked to the driver (`link_risks_to_third_party_driver` in
`list_my_actions`), and proposes each link for the risk's owner to decide.
`get_dependence` shows what the failure adds to a scope's tail.

Name a **reference class** for each supplier risk (for example "failure of a
single-sourced critical supplier"). Where the risk function has industry data
on how often such suppliers fail, it can record it on the class
(`record_class_data`), and new risks in the class start from it.

## Connectors

### The supplier register

Export the supplier register as CSV with a header row. `name` and `supplies`
are required; the rest are optional:

| Column | Meaning |
|---|---|
| `name` | The supplier's legal name |
| `supplies` | What it supplies |
| `depends_on` | What in the company relies on it |
| `criticality` | `low`, `medium` or `high` |
| `annual_spend` | What the company spends with it a year |
| `single_source` | `yes` or `no` |
| `alternatives` | Qualified alternatives, if any |
| `contract_ends` | When the contract ends |
| `country` | Where it operates |
| `aliases` | Other names it trades under, separated by semicolons |

```sh
uv run aletheia ingest suppliers suppliers.csv --criticality medium
```

Each supplier becomes a signal identified by its name and the contents of its
row. A supplier already seen is skipped; one whose row has changed (a new
dependency, a lost alternative, a contract ending) is read again. Use
`--criticality` to read only the suppliers that matter when the register is
long; unrated suppliers are always kept.

### Sanctions screening

```sh
uv run aletheia ingest sanctions --suppliers suppliers.csv
```

This downloads OFAC's Specially Designated Nationals list (`sdn.csv`) and its
aliases (`alt.csv`), or reads local copies given with `--sdn` and `--alt`.
Each supplier's name and aliases are compared with each listed name and
alias, ignoring case, punctuation and legal form ("Ltd", "GmbH", "Co."). Each
match is a signal, with the listing's programme and remarks and a link to its
entry.

A name match is a lead, not a finding: names are shared. The discovery agent
is told to compare the listing's addresses, identifiers and owners with what
is known of the supplier before proposing anything. Other sanctions lists
(the UK's, the EU's) are not read yet; feed them through the file connector
in the meantime.

## Evaluation

Four scenarios cover the domain:

- `discovery/08-a-sole-supplier`: a single-sourced manufacturer with no
  qualified alternative should be proposed as a priced risk, rare rather
  than frequent.
- `discovery/09-a-sanctions-match`: a match whose address and parent are the
  supplier's own should be proposed as harm to the licence to operate.
- `update/22-a-supplier-in-distress`: a downgrade after a missed payment
  should raise the manufacturer risk's frequency, as judged evidence, by a
  measured amount.
- `update/23-a-second-source-qualified`: a qualified second manufacturer
  should be recorded as a control in place, leaving the frequency of the
  first one failing alone.

The scenarios are checked against scripted good and bad answers, and have
been run against the live agents: see
[agent-evals.md](agent-evals.md#third-parties-and-operational-risk).
