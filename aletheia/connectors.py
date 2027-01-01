"""Connectors. A connector turns something outside the register into
signals; it decides nothing about what they mean.

- Cyber and technology: CISA's Known Exploited Vulnerabilities catalogue.
- Third parties and suppliers: the company's supplier register, and
  screening its suppliers against OFAC's sanctions list.
- Operational risk: the internal loss-event log, key risk indicators, and
  audit and control-test findings.
- Feeds in the family's shape: readings, Nomos's inventory changes, and Nomos's findings and control
  results.
- Anything else: a file of JSON lines."""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import math
import re
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import http
from .model import TIERS, AletheiaError

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
USER_AGENT = "aletheia-connector"
# The most a connector reads from one download. The published catalogues and
# lists are a few megabytes; a feed's changes are fewer.
MAX_DOWNLOAD = 64 * http.MiB


def _download(url: str, headers: dict, timeout: float, options: dict) -> bytes:
    """A download, tried again if the service is briefly down and cut off past
    MAX_DOWNLOAD; `options` are passed on to `http.request`."""
    settings = {"headers": headers, "timeout": timeout, "max_bytes": MAX_DOWNLOAD} | options
    return http.request(url, **settings)


def parse_kev(
    catalogue: dict, now: datetime, since_days: float = 14, match: list[str] | None = None
) -> list[dict]:
    """Signals from CISA's Known Exploited Vulnerabilities catalogue: entries
    added in the last `since_days`, optionally only those whose vendor or
    product contains one of `match` (the technology the company runs)."""
    cutoff = (now - timedelta(days=since_days)).date()
    wanted = [m.lower() for m in match or [] if m.strip()]
    out = []
    for v in catalogue.get("vulnerabilities", []):
        try:
            added = datetime.fromisoformat(v["dateAdded"]).date()
            cve = v["cveID"]
        except (KeyError, ValueError):
            continue
        if added < cutoff:
            continue
        product = f"{v.get('vendorProject', '')} {v.get('product', '')}".strip()
        if wanted and not any(w in product.lower() for w in wanted):
            continue
        ransomware = v.get("knownRansomwareCampaignUse", "Unknown")
        out.append(
            {
                "id": cve,
                "kind": "vulnerability",
                "title": f"{cve}: {v.get('vulnerabilityName') or product}",
                "body": (
                    f"Product: {product}\n"
                    f"{v.get('shortDescription', '')}\n"
                    f"Known to be exploited in the wild. Used in ransomware campaigns: {ransomware}.\n"
                    f"Required action: {v.get('requiredAction', '')}"
                ).strip(),
                "url": f"https://nvd.nist.gov/vuln/detail/{cve}",
                "observed_at": datetime.combine(added, datetime.min.time(), UTC).isoformat(),
            }
        )
    return out


def fetch_kev(url: str = KEV_URL, timeout: float = 30, **options) -> dict:
    try:
        body = _download(url, {"User-Agent": USER_AGENT}, timeout, options)
        catalogue = json.loads(body)
    except OSError as e:
        raise AletheiaError("invalid_input", f"could not fetch the KEV catalogue: {e}") from None
    except ValueError:
        raise AletheiaError("invalid_input", "the KEV catalogue is not JSON") from None
    if not isinstance(catalogue, dict):
        raise AletheiaError("invalid_input", "the KEV catalogue is not a JSON object")
    return catalogue


def read_jsonl(path: str) -> list[dict]:
    """Signals from a file of JSON lines, one per line:
    {"id", "title", "kind"?, "body"?, "url"?, "observed_at"?}. This is how
    incidents, change records, and anything else without its own connector
    are fed in: export them to this shape."""
    out = []
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as e:
            raise AletheiaError("invalid_input", f"{path} line {number}: {e.msg}") from None
        if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
            raise AletheiaError("invalid_input", f"{path} line {number}: needs an id and a title")
        out.append(
            {k: item[k] for k in ("id", "kind", "title", "body", "url", "observed_at") if k in item}
        )
    return out


# --- third parties and suppliers ---------------------------------------------------

SUPPLIER_FIELDS = (
    "name",
    "supplies",
    "depends_on",
    "criticality",
    "annual_spend",
    "single_source",
    "alternatives",
    "contract_ends",
    "country",
    "aliases",
)
CRITICALITY = ("low", "medium", "high")


def read_suppliers(path: str) -> list[dict]:
    """The company's supplier register, exported as CSV with a header row.
    `name` and `supplies` are required; the other columns are optional:
    depends_on (what in the company relies on it), criticality (low, medium,
    high), annual_spend, single_source (yes or no), alternatives,
    contract_ends, country, and aliases (other names it trades under,
    separated by semicolons)."""
    text = Path(path).read_text(encoding="utf-8-sig")
    rows = []
    for number, row in enumerate(csv.DictReader(io.StringIO(text)), 2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        if not any(row.values()):
            continue
        if not row.get("name") or not row.get("supplies"):
            raise AletheiaError("invalid_input", f"{path} line {number}: needs a name and supplies")
        crit = row.get("criticality", "").lower()
        if crit and crit not in CRITICALITY:
            raise AletheiaError(
                "invalid_input", f"{path} line {number}: criticality is low, medium or high"
            )
        rows.append({k: row.get(k, "") for k in SUPPLIER_FIELDS} | {"criticality": crit})
    return rows


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def parse_suppliers(rows: list[dict], now: datetime, at_least: str | None = None) -> list[dict]:
    """Signals from the supplier register: one per supplier, identified by
    the supplier and what its row says, so that a supplier already seen is
    skipped and one whose row has changed (a new dependency, a lost
    alternative, a contract ending) is read again. `at_least` keeps only
    suppliers of that criticality or above; unrated ones are kept."""
    floor = CRITICALITY.index(at_least) if at_least else 0
    out = []
    for row in rows:
        crit = row.get("criticality", "")
        if crit and CRITICALITY.index(crit) < floor:
            continue
        digest = hashlib.sha256(
            json.dumps({k: row.get(k, "") for k in SUPPLIER_FIELDS}, sort_keys=True).encode()
        ).hexdigest()[:12]
        lines = [f"Supplies: {row['supplies']}"]
        for label, key in (
            ("Relied on by", "depends_on"),
            ("Criticality", "criticality"),
            ("Annual spend", "annual_spend"),
            ("Single source", "single_source"),
            ("Alternatives", "alternatives"),
            ("Contract ends", "contract_ends"),
            ("Country", "country"),
        ):
            if row.get(key):
                lines.append(f"{label}: {row[key]}")
        out.append(
            {
                "id": f"{_slug(row['name'])}:{digest}",
                "kind": "supplier",
                "title": f"Supplier: {row['name']}, {row['supplies']}",
                "body": "\n".join(lines),
                "observed_at": now.isoformat(),
            }
        )
    return out


SDN_URL = "https://www.treasury.gov/ofac/downloads/sdn.csv"
ALT_URL = "https://www.treasury.gov/ofac/downloads/alt.csv"
SDN_DETAILS = "https://sanctionssearch.ofac.treas.gov/Details.aspx?id={}"

# Words that say what kind of company something is, not which one.
_LEGAL = {
    "co", "company", "corp", "corporation", "inc", "incorporated", "ltd", "limited",
    "llc", "llp", "lp", "plc", "sa", "sas", "sarl", "ag", "gmbh", "bv", "nv", "spa",
    "srl", "oy", "ab", "as", "kg", "pte", "pty", "jsc", "ojsc", "pjsc", "cjsc", "ooo",
    "the", "and", "of",
}  # fmt: skip


def name_key(name: str) -> str:
    """A name reduced for matching: case, punctuation and legal form removed."""
    words = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and ")).split()
    kept = [w for w in words if w not in _LEGAL]
    return " ".join(kept or words)


def _blank(value: str) -> str:
    value = (value or "").strip()
    return "" if value == "-0-" else value


def parse_sdn(sdn_csv: str, alt_csv: str = "") -> list[dict]:
    """OFAC's Specially Designated Nationals list, in its CSV form (no
    header: entity number, name, type, programme, ..., remarks last), with
    the aliases file if given (entity number, alias number, type, name)."""
    entries: dict[str, dict] = {}
    for row in csv.reader(io.StringIO(sdn_csv)):
        if len(row) < 4 or not row[0].strip().isdigit():
            continue
        entries[row[0].strip()] = {
            "ent_num": row[0].strip(),
            "name": _blank(row[1]),
            "type": _blank(row[2]) or "entity",
            "programme": _blank(row[3]),
            "remarks": _blank(row[-1]) if len(row) > 4 else "",
            "aliases": [],
        }
    for row in csv.reader(io.StringIO(alt_csv)):
        if len(row) >= 4 and row[0].strip() in entries and _blank(row[3]):
            entries[row[0].strip()]["aliases"].append(_blank(row[3]))
    return [e for e in entries.values() if e["name"]]


def _names(entry: dict) -> list[str]:
    names = [entry["name"], *entry["aliases"]]
    # A person is listed "SURNAME, Given names".
    if entry["type"] == "individual":
        names += [" ".join(reversed(n.split(",", 1))) for n in names if "," in n]
    return names


def screen_suppliers(entries: list[dict], suppliers: list[dict], now: datetime) -> list[dict]:
    """Signals for suppliers whose name, or a name they trade under, matches
    a name on the sanctions list once case, punctuation and legal form are
    set aside. A match is a lead, not a finding: names are shared."""
    listed: dict[str, list[dict]] = {}
    for entry in entries:
        for n in _names(entry):
            if key := name_key(n):
                listed.setdefault(key, []).append(entry)
    out = []
    for supplier in suppliers:
        names = [supplier["name"], *filter(None, re.split(r"\s*;\s*", supplier.get("aliases", "")))]
        seen = set()
        for n in names:
            for entry in listed.get(name_key(n), []):
                if entry["ent_num"] in seen:
                    continue
                seen.add(entry["ent_num"])
                body = [
                    f"Supplier: {supplier['name']} (supplies {supplier['supplies']})",
                    f"Matched on: {n}",
                    f"Listed as: {entry['name']} ({entry['type']})",
                    f"Sanctions programme: {entry['programme'] or 'not given'}",
                ]
                if entry["remarks"]:
                    body.append(f"Listing remarks: {entry['remarks']}")
                body.append(
                    "A name match is not proof that this is the same party: compare the "
                    "listing's addresses and identifiers with the supplier's."
                )
                out.append(
                    {
                        "id": f"{entry['ent_num']}:{_slug(supplier['name'])}",
                        "kind": "sanctions",
                        "title": f"Sanctions list match: {supplier['name']} and {entry['name']}",
                        "body": "\n".join(body),
                        "url": SDN_DETAILS.format(entry["ent_num"]),
                        "observed_at": now.isoformat(),
                    }
                )
    return out


def screen_third_parties(
    entries: list[dict], parties: list, systems: dict[str, str], now: datetime
) -> list[dict]:
    """Signals for third parties in Pallas's register (DESIGN 10.8) whose
    legal name matches a name on the sanctions list, as for the supplier
    register. Each names the systems that depend on the party (`systems`
    gives their names), so a hit reaches the risks that name them."""
    listed: dict[str, list[dict]] = {}
    for entry in entries:
        for n in _names(entry):
            if key := name_key(n):
                listed.setdefault(key, []).append(entry)
    out = []
    for party in parties:
        for entry in listed.get(name_key(party.name), []):
            served = [
                f"{link['system_id']} ({systems.get(link['system_id']) or 'not in the catalog'})"
                + (f": {link['service']}" if link.get("service") else "")
                for link in party.systems
            ]
            body = [
                f"Third party: {party.name} ({party.id})",
                f"Services: {', '.join(party.services) if party.services else 'not given'}",
                f"Systems that depend on it: {'; '.join(served) if served else 'none recorded'}",
                f"Listed as: {entry['name']} ({entry['type']})",
                f"Sanctions programme: {entry['programme'] or 'not given'}",
            ]
            if entry["remarks"]:
                body.append(f"Listing remarks: {entry['remarks']}")
            body.append(
                "A name match is not proof that this is the same party: compare the "
                "listing's addresses and identifiers with the register's. The risks that "
                f"reach it are listed by list_risks with third_party {party.id}."
            )
            out.append(
                {
                    "id": f"{entry['ent_num']}:{party.id}",
                    "kind": "sanctions",
                    "title": f"Sanctions list match: {party.name} and {entry['name']}",
                    "body": "\n".join(body),
                    "url": SDN_DETAILS.format(entry["ent_num"]),
                    "observed_at": now.isoformat(),
                }
            )
    return out


def fetch_text(url: str, timeout: float = 60, **options) -> str:
    try:
        body = _download(url, {"User-Agent": USER_AGENT}, timeout, options)
    except OSError as e:
        raise AletheiaError("invalid_input", f"could not fetch {url}: {e}") from None
    return body.decode("utf-8", errors="replace")


# --- operational risk --------------------------------------------------------------


def _read_csv(path: str, required: tuple[str, ...]) -> list[tuple[int, dict]]:
    """Rows of a CSV export with a header row, keys lowercased, blank rows
    skipped; each row with its line number, and the required columns checked."""
    text = Path(path).read_text(encoding="utf-8-sig")
    out = []
    for number, row in enumerate(csv.DictReader(io.StringIO(text)), 2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        if not any(row.values()):
            continue
        missing = [k for k in required if not row.get(k)]
        if missing:
            raise AletheiaError(
                "invalid_input", f"{path} line {number}: needs {', '.join(missing)}"
            )
        out.append((number, row))
    return out


def _amount(path: str, number: int, row: dict, key: str) -> float | None:
    raw = row.get(key, "").replace(",", "")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    # float() also reads "nan" and "inf", which no export means.
    if not math.isfinite(value):
        raise AletheiaError("invalid_input", f"{path} line {number}: {key} is a number")
    return value


def _date(path: str, number: int, row: dict, key: str) -> str:
    raw = row.get(key, "")
    if not raw:
        return ""
    try:
        return datetime.fromisoformat(raw).date().isoformat()
    except ValueError:
        raise AletheiaError(
            "invalid_input", f"{path} line {number}: {key} is a date (YYYY-MM-DD)"
        ) from None


# The Basel event types, which most loss logs already use.
EVENT_TYPES = {
    "internal_fraud": "internal fraud",
    "external_fraud": "external fraud",
    "employment_and_safety": "employment practices and workplace safety",
    "clients_products_practices": "clients, products and business practices",
    "physical_assets": "damage to physical assets",
    "disruption_and_systems": "business disruption and system failures",
    "execution_and_process": "execution, delivery and process management",
}


def read_losses(path: str) -> list[dict]:
    """The internal loss-event log, exported as CSV. Required: id,
    occurred_on, description. Optional: event_type (one of EVENT_TYPES),
    gross_loss, recoveries, process, business_line, root_cause."""
    out = []
    for number, row in _read_csv(path, ("id", "occurred_on", "description")):
        kind = row.get("event_type", "").lower()
        if kind and kind not in EVENT_TYPES:
            raise AletheiaError(
                "invalid_input",
                f"{path} line {number}: event_type is one of {', '.join(EVENT_TYPES)}",
            )
        out.append(
            {
                "id": row["id"],
                "occurred_on": _date(path, number, row, "occurred_on"),
                "description": row["description"],
                "event_type": kind,
                "gross_loss": _amount(path, number, row, "gross_loss"),
                "recoveries": _amount(path, number, row, "recoveries"),
                **{k: row.get(k, "") for k in ("process", "business_line", "root_cause")},
            }
        )
    return out


def _money_text(x: float) -> str:
    return f"{x:,.0f}"


def parse_losses(rows: list[dict], now: datetime) -> list[dict]:
    """Signals from the loss-event log, one per event, identified by its id
    in the log: an event already read is not read again, so that it is not
    reported twice."""
    out = []
    for row in rows:
        lines = [f"Occurred on: {row['occurred_on']}"]
        if row["event_type"]:
            lines.append(f"Event type: {EVENT_TYPES[row['event_type']]}")
        for label, key in (("Process", "process"), ("Business line", "business_line")):
            if row.get(key):
                lines.append(f"{label}: {row[key]}")
        gross, back = row.get("gross_loss"), row.get("recoveries")
        if gross is not None:
            lines.append(f"Gross loss: {_money_text(gross)}")
            if back:
                lines.append(f"Recovered: {_money_text(back)}")
                lines.append(f"Net loss: {_money_text(gross - back)}")
        if row.get("root_cause"):
            lines.append(f"Root cause: {row['root_cause']}")
        lines.append(row["description"])
        out.append(
            {
                "id": row["id"],
                "kind": "loss_event",
                "title": f"Loss event {row['id']}: {row['description'][:100]}",
                "body": "\n".join(lines),
                "observed_at": f"{row['occurred_on']}T00:00:00+00:00",
            }
        )
    return out


def read_kris(path: str) -> list[dict]:
    """Key risk indicators, exported as CSV, one row per indicator and
    period. Required: kri, period, value, amber, red. Optional: direction
    (`higher_is_worse`, the default, or `lower_is_worse`), previous (the
    value in the period before), process, unit."""
    out = []
    for number, row in _read_csv(path, ("kri", "period", "value", "amber", "red")):
        direction = row.get("direction", "").lower() or "higher_is_worse"
        if direction not in ("higher_is_worse", "lower_is_worse"):
            raise AletheiaError(
                "invalid_input",
                f"{path} line {number}: direction is higher_is_worse or lower_is_worse",
            )
        item = {
            "kri": row["kri"],
            "period": row["period"],
            "direction": direction,
            "process": row.get("process", ""),
            "unit": row.get("unit", ""),
        }
        for key in ("value", "amber", "red", "previous"):
            item[key] = _amount(path, number, row, key)
        worse = 1 if direction == "higher_is_worse" else -1
        if (item["red"] - item["amber"]) * worse < 0:
            raise AletheiaError(
                "invalid_input",
                f"{path} line {number}: red is beyond amber, in the worse direction",
            )
        out.append(item)
    return out


def kri_status(item: dict) -> str:
    worse = 1 if item["direction"] == "higher_is_worse" else -1
    if (item["value"] - item["red"]) * worse >= 0:
        return "red"
    if (item["value"] - item["amber"]) * worse >= 0:
        return "amber"
    return "green"


def parse_kris(rows: list[dict], now: datetime) -> list[dict]:
    """Signals for indicators at amber or red, one per indicator and period.
    An indicator within its thresholds says nothing an agent needs to read."""
    out = []
    for item in rows:
        status = kri_status(item)
        if status == "green":
            continue
        unit = f" {item['unit']}" if item["unit"] else ""
        lines = [
            f"Period: {item['period']}",
            f"Value: {item['value']:g}{unit} ({status})",
            f"Amber at {item['amber']:g}{unit}, red at {item['red']:g}{unit}; "
            + ("higher is worse" if item["direction"] == "higher_is_worse" else "lower is worse"),
        ]
        if item["previous"] is not None:
            lines.append(f"Previous period: {item['previous']:g}{unit}")
        if item["process"]:
            lines.append(f"Process: {item['process']}")
        out.append(
            {
                "id": f"{_slug(item['kri'])}:{_slug(item['period'])}",
                "kind": "kri",
                "title": f"Key risk indicator at {status}: {item['kri']}, {item['period']}",
                "body": "\n".join(lines),
                "observed_at": now.isoformat(),
            }
        )
    return out


def period_end(period: str) -> datetime | None:
    """When a reporting period ends: a date, a month (2026-11), or a quarter
    (2026-Q3). None for anything else."""
    text = period.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return datetime.fromisoformat(text).replace(tzinfo=UTC)
        m = re.fullmatch(r"(\d{4})-(\d{2})", text)
        if m:
            year, month = int(m[1]), int(m[2])
            return datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC) - timedelta(
                seconds=1
            )
        m = re.fullmatch(r"(\d{4})-?[Qq]([1-4])", text)
        if m:
            year, quarter = int(m[1]), int(m[2])
            month = quarter * 3
            return datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC) - timedelta(
                seconds=1
            )
    except ValueError:
        return None
    return None


def kri_readings(rows: list[dict], now: datetime) -> list[dict]:
    """Indicator export rows as readings: each taken at the end of its period
    (or now, if the period is not a date, a month or a quarter), with the
    period as its reference so that it is read once."""
    return [
        {
            "indicator": row["kri"],
            "value": row["value"],
            "at": (period_end(row["period"]) or now).isoformat(),
            "ref": row["period"],
        }
        for row in rows
    ]


READINGS_SCHEMA = 1


def read_readings(path: str) -> list[dict]:
    """Indicator readings from a file in the family's feed shape (see
    `parse_readings`): a file stands in for a feed, and one reader serves
    both."""
    readings, _ = parse_readings(Path(path).read_text().splitlines(), path)
    return readings


def parse_readings(lines, where: str = "feed") -> tuple[list[dict], str | None]:
    """Indicator readings from JSON Lines in the family's feed shape, and the
    last cursor the lines state. A line is either the convention's envelope,
    {feed, v, cursor, op, key, record}, whose record is {indicator, value, at,
    unit?, ref?}, or that record flat with a `schema_version`. A snapshot's
    trailer, or a line that states only a cursor, gives the position and is
    not a reading. A reading whose value the publisher does not have (null)
    is skipped. An indicator the publisher has retired is given as
    {indicator, retired: true}, so its last reading stops being held. The
    record's `name`, `unit` and `counts` (what it counts, DESIGN 10.9) are
    kept where the publisher gives them."""
    out, cursor = [], None
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as e:
            raise AletheiaError("invalid_input", f"{where} line {number}: {e.msg}") from None
        if not isinstance(item, dict):
            raise AletheiaError("invalid_input", f"{where} line {number}: not an object")
        if item.get("cursor") is not None:
            cursor = str(item["cursor"])
        if item.get("trailer") or set(item) <= {"cursor", "schema_version", "v"}:
            continue
        version = item.get("v", item.get("schema_version"))
        if version != READINGS_SCHEMA:
            raise AletheiaError(
                "invalid_input",
                f"{where} line {number}: schema_version {READINGS_SCHEMA} is the one read",
            )
        if "record" in item:
            record = item["record"] if isinstance(item["record"], dict) else {}
            key = item.get("key") if isinstance(item.get("key"), dict) else {}
            ident = record.get("indicator") or key.get("indicator")
            if item.get("op") == "retire":
                if ident:
                    out.append({"indicator": str(ident), "retired": True})
                continue
            item = {
                "indicator": ident,
                "value": record.get("value"),
                "at": record.get("at") or item.get("effective_at"),
                "ref": record.get("ref"),
                "name": record.get("name"),
                "unit": record.get("unit"),
                "counts": record.get("counts"),
            }
            if "value" not in record:
                item.pop("value")
        if not item.get("indicator") or not item.get("at") or "value" not in item:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs indicator, value and at"
            )
        if item["value"] is None:
            continue
        reading = {
            k: item[k] for k in ("indicator", "value", "at", "ref") if item.get(k) is not None
        }
        if isinstance(item.get("name"), str):
            reading["name"] = item["name"]
        if isinstance(item.get("unit"), str):
            reading["unit"] = item["unit"]
        if isinstance(item.get("counts"), dict):
            reading["counts"] = item["counts"]
        out.append(reading)
    return out, cursor


def more(lines: list[str]) -> bool:
    """Whether a page of changes says there are more after it: its last
    line is a trailer with `more: true` (FEED-CONVENTION v0.3). A publisher
    that sends no trailer on changes, as before v0.3, has no more pages."""
    for line in reversed(lines):
        if line.strip():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                return False
            return isinstance(item, dict) and bool(item.get("trailer")) and item.get("more") is True
    return False


def fetch_feed(
    base_url: str,
    feed: str,
    after: str | None = None,
    token: str | None = None,
    timeout=30,
    **options,
) -> list[str]:
    """A feed's lines from its publisher: the snapshot when there is no cursor
    yet, and otherwise every change after the cursor (GET
    /feeds/v1/{feed}/snapshot and /feeds/v1/{feed}/changes?after=CURSOR, as
    the family's publishers serve them). The reader presents a bearer token
    where it has one. Changes come a page at a time; `more` says whether
    to ask again from the cursor the page read to."""
    base = base_url.rstrip("/") + f"/feeds/v1/{urllib.parse.quote(feed, safe='')}"
    url = (
        f"{base}/snapshot"
        if after is None
        else f"{base}/changes?" + urllib.parse.urlencode({"after": after})
    )
    headers = {"User-Agent": USER_AGENT, "Accept": "application/x-ndjson"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # Reading a feed changes nothing at the publisher, so it is safe to repeat.
    try:
        body = _download(url, headers, timeout, options)
    except OSError as e:
        raise AletheiaError("invalid_input", f"could not read the feed {feed}: {e}") from None
    try:
        return body.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise AletheiaError("invalid_input", f"the feed {feed} is not UTF-8 text") from None


SEVERITY = ("low", "medium", "high", "critical")


def read_findings(path: str) -> list[dict]:
    """Audit and control-test findings, exported as CSV. Required: id,
    title, severity (low, medium, high, critical), status (open, closed, or
    whatever the tracker says). Optional: control, process, raised_on,
    due_on, tested, failed (how many items were tested and how many failed),
    description."""
    out = []
    for number, row in _read_csv(path, ("id", "title", "severity", "status")):
        severity = row["severity"].lower()
        if severity not in SEVERITY:
            raise AletheiaError(
                "invalid_input", f"{path} line {number}: severity is low, medium, high or critical"
            )
        item = {
            "id": row["id"],
            "title": row["title"],
            "severity": severity,
            "status": row["status"].lower(),
            "raised_on": _date(path, number, row, "raised_on"),
            "due_on": _date(path, number, row, "due_on"),
            "tested": _amount(path, number, row, "tested"),
            "failed": _amount(path, number, row, "failed"),
            **{k: row.get(k, "") for k in ("control", "process", "description")},
        }
        if item["failed"] is not None and (
            item["tested"] is None or item["failed"] > item["tested"]
        ):
            raise AletheiaError(
                "invalid_input", f"{path} line {number}: failed needs tested, and is at most it"
            )
        out.append(item)
    return out


def parse_findings(rows: list[dict], now: datetime, at_least: str | None = None) -> list[dict]:
    """Signals from audit and control-test findings, one per finding and
    status, so that a finding is read when raised and again when its status
    changes (closed, overdue). `at_least` keeps only findings of that
    severity or above."""
    floor = SEVERITY.index(at_least) if at_least else 0
    out = []
    for item in rows:
        if SEVERITY.index(item["severity"]) < floor:
            continue
        lines = [f"Severity: {item['severity']}", f"Status: {item['status']}"]
        for label, key in (
            ("Control", "control"),
            ("System", "system"),
            ("Process", "process"),
            ("Raised on", "raised_on"),
            ("Due on", "due_on"),
        ):
            if item.get(key):
                lines.append(f"{label}: {item[key]}")
        if item.get("tested") is not None:
            failed = item["failed"] or 0
            lines.append(f"Tested: {item['tested']:g} items, {failed:g} failed")
        if item.get("description"):
            lines.append(item["description"])
        signal = {
            "id": f"{item['id']}:{_slug(item['status'])}",
            "kind": "finding",
            "title": f"Finding {item['id']} ({item['severity']}, {item['status']}): "
            f"{item['title']}",
            "body": "\n".join(lines),
            "observed_at": now.isoformat(),
        }
        if item.get("facts"):
            signal["facts"] = item["facts"]
        out.append(signal)
    return out


# --- Nomos's feeds -----------------------------------------------------------------

FEED_SCHEMA = 1


def _envelopes(
    lines, feed: str, where: str, schema: int = FEED_SCHEMA
) -> tuple[list[tuple[int, dict]], str | None]:
    """The change lines of a feed in the convention's envelope, {feed, v,
    cursor, op, key, record, recorded_at, effective_at}, each with its line
    number, and the last cursor the lines state. A snapshot's trailer gives
    the position and is not a change."""
    out, cursor = [], None
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as e:
            raise AletheiaError("invalid_input", f"{where} line {number}: {e.msg}") from None
        if not isinstance(item, dict):
            raise AletheiaError("invalid_input", f"{where} line {number}: not an object")
        if item.get("feed", feed) != feed:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: a line of {item['feed']}, not {feed}"
            )
        if item.get("v") != schema:
            raise AletheiaError(
                "invalid_input",
                f"{where} line {number}: schema version {schema} is the one read",
            )
        if item.get("cursor") is not None:
            cursor = str(item["cursor"])
        if item.get("trailer"):
            continue
        if not isinstance(item.get("key"), dict) or not isinstance(item.get("record"), dict):
            raise AletheiaError("invalid_input", f"{where} line {number}: needs a key and a record")
        if item.get("op") not in ("upsert", "retire"):
            raise AletheiaError("invalid_input", f"{where} line {number}: op is upsert or retire")
        out.append((number, item))
    return out, cursor


def _when(where: str, number: int, value, what: str) -> str:
    """A time from a feed, as ISO 8601 in UTC."""
    try:
        if not isinstance(value, str):
            raise ValueError
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise AletheiaError("invalid_input", f"{where} line {number}: {what} is a time") from None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def nomos_findings(lines, where: str = "findings") -> tuple[list[dict], str | None]:
    """Findings from Nomos's `findings` feed (Nomos FEEDS 5), as the rows
    `parse_findings` reads from a CSV export, and the last cursor. A line is
    published at every change of a finding's state, and a resolved finding is
    published as retired with its last record, so every line is a row: its
    id and state make the signal, and a state already read is skipped."""
    envelopes, cursor = _envelopes(lines, "findings", where)
    rows = []
    for number, item in envelopes:
        record, finding = item["record"], item["key"].get("finding")
        severity = record.get("severity") or {}
        level = str(severity.get("effective") or severity.get("base") or "").lower()
        if not finding or level not in SEVERITY or not record.get("state"):
            raise AletheiaError(
                "invalid_input",
                f"{where} line {number}: needs a finding, a state and a severity of "
                "low, medium, high or critical",
            )
        norm = record.get("norm") or {}
        details = [f"Kind: {record.get('kind') or 'not given'}"]
        if norm.get("origin"):
            details.append(f"Norm: {norm.get('id')} v{norm.get('version')}, from {norm['origin']}")
        if severity.get("raised_for"):
            details.append(
                f"Severity raised from {severity.get('base')} for: "
                + ", ".join(severity["raised_for"])
            )
        items = record.get("items") or []
        if items:
            details.append(
                "Items: "
                + ", ".join(f"{i.get('item')} ({i.get('class')}, {i.get('type')})" for i in items)
            )
        cause = record.get("cause") or {}
        if cause.get("kind"):
            details.append(f"Cause: {cause['kind']}, at {cause.get('at')}")
        if record.get("waiver"):
            waiver = record["waiver"]
            details.append(f"Waived from {waiver.get('approved_at')} until {waiver.get('until')}")
        if record.get("remediation"):
            details.append(f"Remediation: {json.dumps(record['remediation'], sort_keys=True)}")
        if record.get("resolved_at"):
            details.append(f"Resolved at {record['resolved_at']}: {record.get('resolved_by')}")
        rows.append(
            {
                "id": str(finding),
                "title": str(norm.get("title") or record.get("kind") or finding),
                "severity": level,
                "status": str(record["state"]).lower(),
                "raised_on": (
                    _when(where, number, record["opened_at"], "opened_at")[:10]
                    if record.get("opened_at")
                    else ""
                ),
                "due_on": "",
                "tested": None,
                "failed": None,
                "control": ", ".join(record.get("sub_controls") or []),
                "system": str(record.get("system") or ""),
                "process": "",
                "description": "\n".join(details),
                # What a reading that counts findings matches on (DESIGN 10.9).
                "facts": {
                    "feed": "findings",
                    "system": record.get("system"),
                    "severity": level,
                },
            }
        )
    return rows, cursor


def horae_anomalies(
    lines,
    where: str = "anomalies",
    min_score: float | None = None,
    ignore: list[str] | tuple[str, ...] = (),
) -> tuple[list[dict], str | None]:
    """Signals from Horae's `anomalies` feed (Horae docs/feeds.md), and the
    last cursor. Horae publishes an anomaly when it opens and retires it when
    it closes; each is a signal, once for opening and once for closing, so a
    reread adds nothing. `min_score` keeps only anomalies whose peak departure
    from the forecast, in forecast standard deviations, is at least that; a
    closing line carries the final peak, so an anomaly that grew past it while
    open arrives as its close. `ignore` drops anomalies whose entity, entity
    name or series matches one of its shell-style patterns, case ignored
    (`sensor.sp500*`, `*charge*`). What Horae saw is observational: the
    signal says so, and says nothing about cause. An anomaly Horae ties to a
    change Nomos published names that change's event id (`nomos_events`), the
    id the same change has as an inventory signal, so it is weighed once."""
    patterns = [p.strip().lower() for p in ignore if p and p.strip()]
    envelopes, cursor = _envelopes(lines, "anomalies", where)
    out = []
    for number, item in envelopes:
        record = item["record"]
        key = item["key"].get("id") or record.get("id")
        status = str(record.get("status") or "").lower()
        score = record.get("peak_score")
        if (
            not key
            or status not in ("open", "closed")
            or isinstance(score, bool)
            or not isinstance(score, int | float)
        ):
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs an id, a status and a peak_score"
            )
        if min_score is not None and score < min_score:
            continue
        if patterns and _ignored(record, patterns):
            continue
        began = _when(where, number, record.get("start_time"), "start_time")
        what = record.get("entity_name") or record.get("entity") or record.get("series")
        lines_out = [
            f"Site: {record.get('site')}",
            f"System: {record.get('system') or 'not known'}",
            f"Entity: {record.get('entity') or 'none'} ({record.get('entity_kind') or 'kind not given'})",
            f"Series: {record.get('series')}",
            f"Direction: {record.get('direction')}; peak {score:g} standard deviations from the "
            f"forecast at {record.get('peak_time')} (observed {record.get('peak_observed')}, "
            f"expected {record.get('peak_expected')})",
            f"Began: {began}",
        ]
        if record.get("mac"):
            lines_out.append(f"MAC: {record['mac']}")
        events = [e for e in record.get("nomos_events") or [] if isinstance(e, str) and e]
        if events:
            lines_out.append(
                f"Same change as Nomos inventory event {', '.join(events)}: one change, "
                "already a signal of its own if that event was read; weigh it once."
            )
        if status == "closed" and record.get("end_time"):
            ended = _when(where, number, record["end_time"], "end_time")
            lines_out.append(f"Ended: {ended}")
            lasted = (
                datetime.fromisoformat(ended) - datetime.fromisoformat(began)
            ).total_seconds() / 3600
            if lasted > 0:
                # If it was an outage, these are the hours to report with it
                # (DESIGN 10.10). An anomaly by itself is not one.
                lines_out.append(f"Lasted: {lasted:.2g} hours")
        lines_out.append(
            "Observational: Horae saw this depart from its forecast; it has not been "
            "tested as a cause of anything."
        )
        observed = record.get("end_time") if status == "closed" else record.get("start_time")
        out.append(
            {
                "id": f"{key}:{status}",
                "kind": "anomaly",
                "title": f"Anomaly {status} on {what} ({record.get('direction')}, {score:g} sd)",
                "body": "\n".join(lines_out),
                "observed_at": _when(where, number, observed, "the anomaly's time"),
                # What a reading that counts anomalies matches on (DESIGN 10.9).
                "facts": {
                    "feed": "anomalies",
                    "system": record.get("system"),
                    "site": record.get("site"),
                },
            }
        )
    return out, cursor


# The inventory events read as signals unless the reader names others.
INVENTORY_TYPES = ("system.*",)


def nomos_inventory_changes(
    lines,
    where: str = "inventory-changes",
    types: list[str] | tuple[str, ...] = INVENTORY_TYPES,
) -> tuple[list[dict], str | None]:
    """Signals from Nomos's `inventory-changes` feed (Nomos FEEDS 6), and the
    last cursor. An event never changes once published, so each line is one
    signal, keyed by the event. `types` keeps only events whose type matches
    one of its shell-style patterns: by default the system's own events, since
    an asset event is raised for every item that joins or leaves a system and
    each signal costs an agent a look. An asset event marked `initial` (a
    member the system already had when it was confirmed) is never a signal."""
    patterns = [p.strip() for p in types if p and p.strip()] or list(INVENTORY_TYPES)
    envelopes, cursor = _envelopes(lines, "inventory-changes", where)
    out = []
    for number, item in envelopes:
        record, event = item["record"], item["key"].get("event")
        type_ = record.get("type")
        if not event or not isinstance(type_, str) or not type_:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs an event and a type"
            )
        if record.get("initial") or not any(fnmatch.fnmatchcase(type_, p) for p in patterns):
            continue
        system = record.get("system") or "no system"
        subject = record.get("subject") or {}
        details = [f"System: {system}", f"Event: {type_}"]
        if subject:
            details.append(
                f"Subject: {subject.get('label') or subject.get('item')} "
                f"({subject.get('class')}, {subject.get('type')})"
            )
            if subject.get("mac"):
                details.append(f"MAC: {subject['mac']}")
        if record.get("attribute"):
            details.append(f"Attribute: {record['attribute']}")
        for part in ("added", "removed"):
            if record.get(part):
                details.append(f"Classes {part}: {', '.join(map(str, record[part]))}")
        if record.get("sources"):
            details.append(f"Sources: {', '.join(map(str, record['sources']))}")
        what = subject.get("label") or subject.get("item") if subject else None
        title = f"{type_} on {system}" + (f": {what}" if what else "")
        at = item.get("effective_at") or item.get("recorded_at")
        out.append(
            {
                "id": str(event),
                "kind": "inventory",
                "title": title,
                "body": "\n".join(details),
                "observed_at": _when(where, number, at, "effective_at"),
            }
        )
    return out, cursor


def _ignored(record: dict, patterns: list[str]) -> bool:
    names = [str(record[k]).lower() for k in ("entity", "entity_name", "series") if record.get(k)]
    return any(fnmatch.fnmatchcase(n, p) for n in names for p in patterns)


def nomos_catalog(lines, where: str = "catalog") -> tuple[list[dict], str | None]:
    """Systems from Nomos's `catalog` feed (Nomos DESIGN 11.1), each as {id,
    name, owner, tier, tier_since, status, retired_at}, and the last cursor. A retired
    system stays in the feed marked retired; a line that retires the key is
    read the same way. Only what a risk or control needs is kept: the other
    attributes are Pallas's to scope by."""
    envelopes, cursor = _envelopes(lines, "catalog", where)
    out = []
    for number, item in envelopes:
        system, record = item["key"].get("system"), item["record"]
        if not isinstance(system, str) or not system.strip():
            raise AletheiaError("invalid_input", f"{where} line {number}: needs a system")
        owner = record.get("owner")
        criticality = (record.get("attributes") or {}).get("criticality")
        tier = criticality.get("value") if isinstance(criticality, dict) else None
        since = criticality.get("since") if tier in TIERS else None
        retired = item["op"] == "retire" or record.get("status") == "retired"
        at = record.get("retired_at") or item.get("effective_at") or item.get("recorded_at")
        out.append(
            {
                "id": system.strip(),
                "name": str(record.get("name") or ""),
                "owner": owner if isinstance(owner, dict) else None,
                "tier": tier if tier in TIERS else None,
                # When the owner last asserted it (DESIGN 10.10).
                "tier_since": _when(where, number, since, "criticality.since") if since else None,
                "status": "retired" if retired else "active",
                "retired_at": _when(where, number, at, "retired_at") if retired else None,
            }
        )
    return out, cursor


# Pallas serves its feeds in the family's line as its schema 2 (Pallas
# FEEDS 1.8), beside its own older schema 1.
PALLAS_SCHEMA = 2


def pallas_expected_controls(
    lines, where: str = "expected-controls"
) -> tuple[list[dict], str | None]:
    """Obligations from Pallas's `expected-controls` feed (Pallas FEEDS 2):
    one per system and sub-control expected of it, with what a risk owner
    needs to weigh it, and the last cursor. A closed one (op retire) repeats
    its last record and is kept, marked retired. Requirement text is never
    in the feed; the frameworks behind it are named by source and version."""
    envelopes, cursor = _envelopes(lines, "expected-controls", where, PALLAS_SCHEMA)
    out = []
    for number, item in envelopes:
        key, record = item["key"], item["record"]
        system, sub = key.get("system_id"), key.get("sub_control_id")
        if not isinstance(system, str) or not isinstance(sub, str) or not system or not sub:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs a system_id and a sub_control_id"
            )
        sub_control = record.get("sub_control") or {}
        frameworks = []
        for path in record.get("provenance") or []:
            source = (path or {}).get("source") if isinstance(path, dict) else None
            if isinstance(source, dict) and source.get("name"):
                name = " ".join(str(x) for x in (source["name"], source.get("version")) if x)
                if name not in frameworks:
                    frameworks.append(name)
        retired = item["op"] == "retire"
        at = record.get("effective_to") or item.get("effective_at") or item.get("recorded_at")
        exception = record.get("exception")
        out.append(
            {
                "system": system,
                "sub_control": sub,
                "statement": str(sub_control.get("statement") or ""),
                "type": sub_control.get("type"),
                "owner": sub_control.get("owner")
                if isinstance(sub_control.get("owner"), dict)
                else None,
                "common_control": record.get("common_control")
                if isinstance(record.get("common_control"), dict)
                else None,
                "basis": record.get("basis"),
                "effective_from": record.get("effective_from"),
                "provisional": bool(record.get("provisional")),
                "exception": exception if isinstance(exception, dict) else None,
                "frameworks": frameworks,
                "status": "retired" if retired else "active",
                "retired_at": _when(where, number, at, "effective_to") if retired else None,
            }
        )
    return out, cursor


def pallas_tiers(lines, where: str = "criticality-tiers") -> tuple[list[dict], str | None]:
    """What each criticality tier means, from Pallas's `criticality-tiers`
    feed (Pallas FEEDS 4), and the last cursor."""
    envelopes, cursor = _envelopes(lines, "criticality-tiers", where, PALLAS_SCHEMA)
    out = []
    for number, item in envelopes:
        tier, record = item["key"].get("tier"), item["record"]
        if tier not in TIERS or not isinstance(record.get("rank"), int):
            raise AletheiaError(
                "invalid_input",
                f"{where} line {number}: needs a tier of {', '.join(TIERS)} and a rank",
            )
        rules = record.get("rules")
        out.append(
            {
                "tier": tier,
                "rank": record["rank"],
                "definition": str(record.get("definition") or ""),
                "rules": [str(r) for r in rules] if isinstance(rules, list) else [],
                "version": int(record.get("version") or 0),
                "effective_from": record.get("effective_from"),
            }
        )
    return out, cursor


def _strings(value) -> list[str] | None:
    return [str(v) for v in value] if isinstance(value, list) else None


def pallas_third_parties(lines, where: str = "third-parties") -> tuple[list[dict], str | None]:
    """Third parties from Pallas's register (Pallas FEEDS 5), ended ones
    included, and the last cursor. Only legal facts and the systems that
    depend on each: nothing about how secure one is."""
    envelopes, cursor = _envelopes(lines, "third-parties", where, PALLAS_SCHEMA)
    out = []
    for number, item in envelopes:
        party, record = item["key"].get("third_party"), item["record"]
        if not isinstance(party, str) or not party or not record.get("name"):
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs a third_party and a name"
            )
        systems = []
        for link in record.get("systems") or []:
            if isinstance(link, dict) and isinstance(link.get("system_id"), str):
                systems.append({"system_id": link["system_id"], "service": link.get("service")})
        contract = record.get("contract")
        out.append(
            {
                "id": party,
                "name": str(record["name"]),
                "parent": record.get("parent") if isinstance(record.get("parent"), str) else None,
                "jurisdictions": _strings(record.get("jurisdictions")),
                "data_kinds": _strings(record.get("data_kinds")),
                "services": _strings(record.get("services")),
                "contract": contract if isinstance(contract, dict) else None,
                "systems": systems,
                "ended": bool(record.get("ended")),
            }
        )
    return out, cursor


def nomos_control_results(lines, where: str = "control-results") -> tuple[list[dict], str | None]:
    """Results from Nomos's `control-results` feed (Nomos FEEDS 4), one record
    per system and sub-control, and the last cursor. Each is {system,
    control, result, since}, or {system, control, retired_at} once Nomos no
    longer expects the sub-control of the system. What a result counts for is
    decided in control_results.py, not here."""
    from .control_results import RESULTS

    envelopes, cursor = _envelopes(lines, "control-results", where)
    out = []
    for number, item in envelopes:
        key, record = item["key"], item["record"]
        system, control = key.get("system"), key.get("sub_control")
        if not isinstance(system, str) or not isinstance(control, str) or not system or not control:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: needs a system and a sub_control"
            )
        if item["op"] == "retire":
            at = item.get("effective_at") or item.get("recorded_at")
            out.append(
                {
                    "system": system,
                    "control": control,
                    "retired_at": _when(where, number, at, "effective_at"),
                }
            )
            continue
        if record.get("result") not in RESULTS:
            raise AletheiaError(
                "invalid_input", f"{where} line {number}: result is one of {', '.join(RESULTS)}"
            )
        out.append(
            {
                "system": system,
                "control": control,
                "result": record["result"],
                "since": _when(where, number, record.get("since"), "since"),
            }
        )
    return out, cursor
