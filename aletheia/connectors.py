"""Connectors. A connector turns something outside the register into
signals; it decides nothing about what they mean.

- Cyber and technology: CISA's Known Exploited Vulnerabilities catalogue.
- Third parties and suppliers: the company's supplier register, and
  screening its suppliers against OFAC's sanctions list.
- Anything else: a file of JSON lines."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .model import AletheiaError

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"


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


def fetch_kev(url: str = KEV_URL, timeout: float = 30) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "aletheia-connector"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except OSError as e:
        raise AletheiaError("invalid_input", f"could not fetch the KEV catalogue: {e}") from None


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


def fetch_text(url: str, timeout: float = 60) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "aletheia-connector"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except OSError as e:
        raise AletheiaError("invalid_input", f"could not fetch {url}: {e}") from None
