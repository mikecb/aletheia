"""Notifications and integrity. Part of Service (service.py)."""

from __future__ import annotations

import os
from typing import Any

from . import (
    escalation,
    notify,
    svcbase,
)
from .model import (
    AletheiaError,
    Job,
    Notification,
    Principal,
)
from .state import RegisterState, fold
from .svcbase import (
    _not_found,
)


class NotifyMixin:
    # --- notifications -------------------------------------------------------

    @staticmethod
    def _briefable(state: RegisterState, job: Job) -> list[str]:
        """Who a briefing agent may write to: the owners of its job's scope
        and of every scope above, and whoever holds its breaches."""
        people = {state.scopes[s].owner for s in (job.scope_id, *state.ancestors(job.scope_id))}
        for bid in job.breach_ids:
            if bid in state.breaches:
                people |= {state.breaches[bid].holder, *state.breaches[bid].informed}
        return sorted(people)

    def post_briefing(
        self,
        principal: Principal,
        to: str,
        subject: str,
        body: str,
        idempotency_key: str,
        links: list[dict] | None = None,
    ) -> dict:
        """A briefing agent's explanation to a person concerned with its job."""
        if principal.job_id is None:
            raise _not_found("job; this tool is for platform agents")
        if not str(subject or "").strip() or not str(body or "").strip():
            raise AletheiaError("invalid_input", "a briefing needs a subject and a body")
        clean = []
        for link in links or []:
            if not isinstance(link, dict) or set(link) != {"type", "id"}:
                raise AletheiaError("invalid_input", "each link is {type, id}")
            clean.append({"type": str(link["type"]), "id": str(link["id"])})

        def run(tx, record):
            job = tx.state.jobs[principal.job_id]
            allowed = self._briefable(tx.state, job)
            if to not in allowed:
                raise AletheiaError(
                    "not_permitted_for_tier",
                    f"this job may brief only {', '.join(allowed)}",
                )
            note = Notification(
                id=svcbase._new("note"),
                to=to,
                kind="briefing",
                subject=str(subject).strip(),
                body=str(body),
                links=clean,
                sent_by=principal.id,
                created_at=self.store.clock(),
            )
            result = {"notification_id": note.id, "status": "queued", "to": to}
            record("notification_queued", {"notification": note.model_dump(mode="json")}, result)
            return result

        return self._write(principal, idempotency_key, subject or "briefing", run, "post_briefing")

    @staticmethod
    def _note_view(n: Notification) -> dict:
        return {
            "notification_id": n.id,
            "to": n.to,
            "kind": n.kind,
            "subject": n.subject,
            "untrusted_body": n.body,
            "links": n.links,
            "sent_by": n.sent_by,
            "created_at": n.created_at.isoformat(),
            "status": n.status,
            "attempts": n.attempts,
            "last_error": n.last_error,
        }

    def list_notifications(self, principal: Principal, status: str | None = None) -> dict:
        """What you have been told. The risk function and audit see everyone's."""
        state = self.store.read()
        everything = self._sees_all(state, principal)
        notes = [
            self._note_view(n)
            for n in sorted(state.notifications.values(), key=lambda n: n.created_at, reverse=True)
            if (everything or n.to == principal.id) and (status is None or n.status == status)
        ]
        return {"notifications": notes}

    def deliver(self, send: notify.Sender = notify.post, environ=None) -> dict:
        """Post what is waiting in the outbox. Each notification is tried up
        to a few times; one with nowhere to go waits until somewhere is
        configured."""
        environ = os.environ if environ is None else environ
        waiting = [n for n in self.store.read().notifications.values() if n.status == "queued"]
        sent = failed = held = 0
        for note in sorted(waiting, key=lambda n: n.created_at):
            url = notify.webhook_for(note.to, environ)
            if not url:
                held += 1
                continue
            try:
                send(url, notify.payload(note))
                outcome: dict[str, Any] = {"status": "sent"}
                sent += 1
            except Exception as e:  # a failed delivery must not stop the rest
                last = note.attempts + 1 >= notify.MAX_ATTEMPTS
                outcome = {"status": "failed" if last else "queued", "error": str(e)[:300]}
                failed += 1
            with self.store.transaction() as tx:
                self._system(
                    tx,
                    escalation.ENGINE,
                    "notification_delivered",
                    {"notification_id": note.id, **outcome},
                )
        return {"sent": sent, "failed": failed, "no_destination": held}

    # --- integrity -----------------------------------------------------------

    def verify(self) -> dict:
        """Check that the register equals a replay of the ledger."""
        entries = self.store.entries()
        replayed = fold(entries).model_dump(mode="json")
        current = self.store.read().model_dump(mode="json")
        return {"entries": len(entries), "consistent": replayed == current}
