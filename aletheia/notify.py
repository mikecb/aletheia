"""Telling people what they need to know (DESIGN 7).

`for_entry` decides, for one ledger entry, who should be told and what. It is
a pure function of the register, so what the engine tells people is as
reproducible as everything else. `deliver` posts what is waiting in the outbox
to a webhook."""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .model import Entry
from .state import RegisterState

MAX_ATTEMPTS = 5


def _limit(name: str) -> str:
    if name == "eal":
        return "expected annual loss"
    if name == "tail":
        return "tail loss"
    if name.startswith("intangible:"):
        return name.split(":", 1)[1].replace("_", " ") + " limit"
    if name.startswith("irreversible:"):
        return (
            "ten-year limit on "
            + name.split(":", 1)[1].replace("_", " ")
            + " that cannot be undone"
        )
    return "single-risk limit"


def _risk_function(state: RegisterState) -> list[str]:
    return sorted(who for who, roles in state.roles.items() if "risk_function" in roles)


def for_entry(state: RegisterState, entry: Entry) -> list[dict]:
    """Who to tell about one entry, given the register after it. Nobody is
    told about what they did themselves."""
    p, out = entry.payload, []

    def tell(to: str | None, kind: str, subject: str, body: str = "", **links: str) -> None:
        if to and to != entry.principal:
            out.append(
                {
                    "to": to,
                    "kind": kind,
                    "subject": subject,
                    "body": body,
                    "links": [{"type": k, "id": v} for k, v in links.items() if v],
                }
            )

    def scope(scope_id: str):
        return state.scopes.get(scope_id)

    if entry.type == "limit_warning":
        s = scope(p["scope_id"])
        if s:
            used = p["measure"] / p["value"]
            tell(
                s.owner,
                "warning",
                f"{s.name} has used {used:.0%} of its {_limit(p['limit'])} budget",
                "It is not over the limit. Nothing is required yet.",
                scope=s.id,
            )

    elif entry.type == "tier_flagged":
        found = p["evidence"]
        name = p.get("name") or p["system"]
        asserted, suggests = (t.replace("_", " ") for t in (found["asserted"], found["suggests"]))
        subject = f"{name}'s outages point to {suggests}, not {asserted}"
        basis = (
            f"{found['outages']} confirmed outages"
            + (f" since the tier was asserted on {found['since'][:10]}" if found["since"] else "")
            + f" cost what an hour down costs for a system of {suggests}."
        )
        # The owner, whose assertion it is, where the catalog gives an email
        # (DESIGN 10.10). Nothing is changed here: only they can.
        tell(
            p.get("owner"),
            "tier",
            subject,
            f"{basis} You assert the tier in Nomos: assert it again, the same or another, "
            "and only later outages will count.",
            system=p["system"],
        )
        for who in _risk_function(state):
            if who != p.get("owner"):
                tell(
                    who,
                    "tier",
                    subject,
                    f"{basis} The tier is its owner's to assert in Nomos; they have been "
                    "told where the catalog names them.",
                    system=p["system"],
                )

    elif entry.type == "breach_opened":
        b = p["breach"]
        s = scope(b["scope_id"])
        if s:
            subject = f"{s.name} is over its {_limit(b['limit'])}"
            tell(
                s.owner,
                "breach",
                subject,
                f"A response is due by {b['deadline'][:10]}: treat, transfer, avoid, or ask "
                "the owner above for budget or acceptance.",
                breach=b["id"],
                scope=s.id,
            )
            for who in {b["holder"], *b["informed"]} - {s.owner}:
                tell(
                    who,
                    "breach",
                    subject,
                    "For your attention as the owner above.",
                    breach=b["id"],
                    scope=s.id,
                )

    elif entry.type in ("breach_changed", "draft_committed"):
        changes = [p] if entry.type == "breach_changed" else p.get("breach_changes", [])
        for change in changes:
            b = state.breaches.get(change["breach_id"])
            s = scope(b.scope_id) if b else None
            if not s:
                continue
            about = f"{s.name}'s breach of its {_limit(b.limit)}"
            for event in change["events"]:
                kind = event["event"]
                if kind == "escalated":
                    tell(
                        event["to"],
                        "escalation",
                        f"Escalated to you: {about}",
                        f"Reason: {event['reason']}. You can accept the excess for a term, "
                        "reallocate budget, or direct the owner.",
                        breach=b.id,
                        scope=s.id,
                    )
                    tell(
                        s.owner,
                        "escalation",
                        f"{about} has been escalated to {event['to']}",
                        f"Reason: {event['reason']}.",
                        breach=b.id,
                    )
                elif kind in ("acceptance_expired", "acceptance_exceeded"):
                    why = (
                        "the term has ended"
                        if kind.endswith("expired")
                        else "it has grown past the accepted level"
                    )
                    tell(
                        s.owner,
                        "breach",
                        f"{about} is open again",
                        f"It was accepted, and {why}. A response is due.",
                        breach=b.id,
                    )
                elif kind in ("transferred", "owner_changed"):
                    tell(
                        event["to"],
                        "breach",
                        f"{about} is now yours",
                        "Please confirm the response.",
                        breach=b.id,
                        scope=s.id,
                    )
                elif kind == "accepted":
                    tell(
                        s.owner,
                        "acceptance",
                        f"The excess on {about} has been accepted",
                        f"Until {event['until'][:10]}. It reopens if the term ends or the "
                        "accepted level is exceeded.",
                        breach=b.id,
                    )
                elif kind == "responded" and b.request:
                    ask = (
                        "more budget"
                        if b.request["kind"] == "request_budget"
                        else "acceptance of the excess"
                    )
                    tell(
                        b.request["approver"],
                        "request",
                        f"{s.owner} asks you for {ask}: {about}",
                        breach=b.id,
                        scope=s.id,
                    )
                elif kind == "closed":
                    tell(
                        s.owner,
                        "breach",
                        f"{about} is closed",
                        event.get("reason", ""),
                        breach=b.id,
                    )
                elif kind == "unanswered_at_the_top":
                    tell(
                        s.owner,
                        "escalation",
                        f"{about} has gone unanswered at every level",
                        breach=b.id,
                    )

    elif entry.type == "risk_proposed":
        prop = p["proposal"]
        s = scope(prop["scope_id"])
        deciders = (
            _risk_function(state) if prop["kind"] == "driver_evidence" else ([s.owner] if s else [])
        )
        what = {
            "new_risk": "A new risk has been proposed",
            "evidence": "Evidence needs your decision",
            "estimate": "An estimate has been challenged",
            "withdrawal": "A judgement has been challenged",
            "driver_evidence": "Evidence about a driver needs your decision",
            "control": "A control change needs your decision",
            "risk_change": "A change to a risk needs your decision",
            "repool": "A risk's reference class has changed; re-pooling needs your decision",
        }[prop["kind"]]
        for who in deciders:
            tell(
                who,
                "proposal",
                f"{what} in {s.name if s else 'the company'}",
                f"Proposed by {prop['proposed_by']}.",
                proposal=prop["id"],
            )

    elif entry.type == "loss_reported" and p["event"]["status"] == "pending":
        s = scope(p["event"]["scope_id"])
        if s:
            tell(
                s.owner,
                "loss",
                f"A reported {p['event']['kind'].replace('_', ' ')} in {s.name} "
                "needs a person to confirm it",
                loss_event=p["event"]["id"],
            )

    elif entry.type == "decision_proposed":
        d = p["decision"]
        s = scope(d["scope_id"])
        if s:
            tell(
                s.owner,
                "decision",
                f"A decision is proposed for {s.name}: {d['title']}",
                decision=d["id"],
            )
            for row in d["evaluation_when_proposed"][1:]:
                if row["before"]["budget_state"] != row["after"]["budget_state"]:
                    above = scope(row["scope_id"])
                    if above:
                        tell(
                            above.owner,
                            "decision",
                            f"A decision in {s.name} would move {above.name} to "
                            f"{row['after']['budget_state']}: {d['title']}",
                            decision=d["id"],
                        )

    elif entry.type == "draft_created":
        d = p["draft"]
        tell(
            d["approver"],
            "approval",
            f"A {d['kind'].replace('_', ' ')} is waiting for you to commit in person",
            f"Prepared by {d['drafted_by']}.",
            draft=d["id"],
        )

    elif entry.type == "job_failed":
        job = state.jobs.get(p["job_id"])
        for who in _risk_function(state):
            tell(
                who,
                "agent",
                f"A {job.role if job else 'platform'} agent job failed",
                p.get("reason", ""),
                job=p["job_id"],
            )

    return out


# --- delivery ---------------------------------------------------------------


def webhook_for(to: str, environ=os.environ) -> str | None:
    """Where a person's notifications go: their own webhook if one is listed
    in the file named by ALETHEIA_WEBHOOKS, else ALETHEIA_WEBHOOK_URL."""
    path = environ.get("ALETHEIA_WEBHOOKS")
    if path and Path(path).exists():
        url = json.loads(Path(path).read_text()).get(to)
        if url:
            return url
    return environ.get("ALETHEIA_WEBHOOK_URL")


def payload(note) -> dict:
    """The JSON posted to the webhook. `text` alone is what a Slack incoming
    webhook needs; the rest is for anything that wants the structure."""
    lines = [f"*{note.subject}*"] + ([note.body] if note.body else [])
    refs = ", ".join(f"{link['type']} {link['id']}" for link in note.links)
    if refs:
        lines.append(refs)
    return {
        "text": "\n".join(lines),
        "aletheia": {
            "notification_id": note.id,
            "to": note.to,
            "kind": note.kind,
            "subject": note.subject,
            "body": note.body,
            "links": note.links,
            "created_at": note.created_at.isoformat(),
        },
    }


def post(url: str, body: dict, timeout: float = 10) -> None:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status >= 300:
            raise OSError(f"webhook answered {response.status}")


Sender = Callable[[str, dict], None]
