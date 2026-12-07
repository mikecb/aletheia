"""Control results from outside, as tests of the controls in the register.

A publisher such as Nomos says, for each system and each control it checks,
whether the control holds there now: a result that stands from when it began
until it changes. That is a state, not a test. The publisher evaluates
continuously and publishes a line only when something changes, so how many
lines there are says nothing about how often the control was checked, and
successive days are not independent observations.

So one test is counted per system, outside control and week (Monday to
Monday, UTC), as the publisher suggests (Nomos FEEDS 4): passed if the result
was `conforms` throughout the week, failed if it was `deviates` at any point,
and no test otherwise. A week that was `unknown`, `partial` or `unbound` for
any part, and never `deviates`, is not a pass; nor is a week the reader did
not see whole.

A week is counted once it ended at least SETTLE before the read, and each
week is counted once for a publisher, in one transaction, so a test can be
keyed by the week and never recorded twice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .model import OutsideResult, ResultChange

RESULTS = ("conforms", "deviates", "unknown", "partial", "unbound")
RETIRED = "retired"
WEEK = timedelta(days=7)
# A change is published a little after it began; a week is left open this
# long after it ends so that such a change still falls in it.
SETTLE = timedelta(days=1)


def week_start(at: datetime) -> datetime:
    """The Monday, 00:00 UTC, that begins the week `at` falls in."""
    day = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())


def counted_through(now: datetime) -> datetime:
    """The end of the last week that may be counted at `now`."""
    return week_start(now - SETTLE)


def key(source: str, system: str, control: str) -> str:
    return f"{source}\x1f{system}\x1f{control}"


def refs(source: str, system: str, control: str) -> tuple[str, str]:
    """The two ways a control in the register can name an outside one: on
    every system, or on this one."""
    return f"{source}:{control}", f"{source}:{system}/{control}"


def take(tracks: dict[str, OutsideResult], source: str, line: dict, read_at: datetime) -> None:
    """Add one line read from the publisher: {system, control, result, since}
    for a result, or {system, control, retired_at} once the publisher no
    longer expects the control of the system. A result repeated with a
    change elsewhere in its record adds nothing."""
    k = key(source, line["system"], line["control"])
    track = tracks.get(k)
    if line.get("retired_at"):
        at = datetime.fromisoformat(line["retired_at"])
        if track is not None and track.changes[-1].result != RETIRED:
            track.changes.append(ResultChange(at=max(at, track.changes[-1].at), result=RETIRED))
        return
    since = datetime.fromisoformat(line["since"])
    if track is None:
        # Before the reader first saw it, all that is known is that the result
        # began at `since`; how long the week it was read in was covered is
        # known only from that week's start.
        tracks[k] = OutsideResult(
            source=source,
            system=line["system"],
            control=line["control"],
            known_from=max(since, week_start(read_at)),
            changes=[ResultChange(at=since, result=line["result"])],
        )
        return
    last = track.changes[-1]
    if line["result"] != last.result:
        track.changes.append(ResultChange(at=max(since, last.at), result=line["result"]))


def outcome(track: OutsideResult, start: datetime) -> str | None:
    """The week from `start`: "passed", "failed", or None for no test."""
    end = start + WEEK
    if track.known_from > start:
        return None
    before = [c.result for c in track.changes if c.at <= start]
    if not before:
        return None
    held = {before[-1], *(c.result for c in track.changes if start < c.at < end)}
    if "deviates" in held:
        return "failed"
    if held == {"conforms"}:
        return "passed"
    return None


def trim(tracks: dict[str, OutsideResult], source: str, through: datetime) -> None:
    """Forget what no week still to be counted needs: changes before the
    result in force at `through`, and runs that ended in retirement by then."""
    for k in [k for k, t in tracks.items() if t.source == source]:
        track = tracks[k]
        last = track.changes[-1]
        if last.result == RETIRED and last.at <= through:
            del tracks[k]
            continue
        before = [i for i, c in enumerate(track.changes) if c.at <= through]
        if len(before) > 1:
            track.changes = track.changes[before[-1] :]
