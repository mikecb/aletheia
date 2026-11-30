"""Connectors for the cyber and technology pilot. A connector turns something
outside the register into signals; it decides nothing about what they mean."""

from __future__ import annotations

import json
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
