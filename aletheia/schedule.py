"""The worker's schedule: commands it runs on a cadence besides `tick`, such
as reading feeds and the monthly calibration (STACK 10).

A schedule is a TOML file of tasks, each a name, how often it runs, and the
command it runs, as it would be typed after `aletheia`:

    [[task]]
    name = "kev"
    every = "1d"
    run = ["ingest", "kev", "--match", "${ALETHEIA_KEV_MATCH}"]

`${NAME}` is taken from the environment when the task runs. A task that names
a variable that is not set, or is empty, is not configured and is skipped, so
one schedule can list every reader and run only those a deployment set up.
`${NAME:-default}` is a setting instead: when NAME is not set, or is empty,
the default (which may be empty) is used and the task still runs. A task may
also list `needs = ["NAME", ...]`: variables that must be set for it to run
although its command does not name them.

Only commands that need no person may be scheduled: reading signals and
feeds, publishing Aletheia's own, calibration, and queueing agent jobs. Nothing that is done `--as`
someone can be, since the worker is no one. When each task last ran is kept
in the store, so a restart does not run them all again; a task that failed is
tried again after an hour, or sooner if it runs more often than that."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

from .model import AletheiaError
from .store import Store

# The commands a schedule may run. None of them acts for a person.
ALLOWED = ("ingest", "calibrate", "plan-jobs", "publish-feeds")
RETRY = timedelta(hours=1)
_EVERY = re.compile(r"^\s*(\d+)\s*([mhd])\s*$")
_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


@dataclass(frozen=True)
class Task:
    name: str
    every: timedelta
    run: tuple[str, ...]
    needs: tuple[str, ...] = ()

    def argv(self, environ: dict[str, str]) -> list[str] | None:
        """The command with its variables filled in, or None when one of
        them, or of those it needs, is not set: the task is not configured
        here."""
        if any(not environ.get(n) for n in self.needs):
            return None
        out = []
        for arg in self.run:
            missing = [m.group(1) for m in _VAR.finditer(arg) if _value(m, environ) is None]
            if missing:
                return None
            out.append(_VAR.sub(lambda m: _value(m, environ), arg))
        return out


def _value(match: re.Match, environ: dict[str, str]) -> str | None:
    """A variable's value: the environment's, else its default, else None."""
    return environ.get(match.group(1)) or match.group(2)


def _defaults_only(run: list[str]) -> list[str]:
    """A command with each variable that has a default given it, and the
    others left as written, for checking that it parses."""
    return [_VAR.sub(lambda m: m.group(0) if m.group(2) is None else m.group(2), a) for a in run]


def parse_every(text: str) -> timedelta:
    match = _EVERY.match(str(text))
    if not match or int(match.group(1)) == 0:
        raise AletheiaError(
            "invalid_input", f"every must be a number of minutes, hours or days, like 15m: {text!r}"
        )
    return timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def parse(text: str, check: Callable[[list[str]], Any] | None = None) -> list[Task]:
    """The tasks in a schedule. `check`, given a task's command, raises if
    the command would not parse; it is called with its variables unfilled,
    except those with a default, which are given it."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise AletheiaError("invalid_input", f"the schedule is not valid TOML: {e}") from None
    tasks, names = [], set()
    for raw in data.get("task", []):
        name, run = raw.get("name"), raw.get("run")
        if not isinstance(name, str) or not name:
            raise AletheiaError("invalid_input", "every task needs a name")
        if name in names:
            raise AletheiaError("invalid_input", f"two tasks are named {name!r}")
        if not (isinstance(run, list) and run and all(isinstance(a, str) for a in run)):
            raise AletheiaError("invalid_input", f"{name}: run must be a list of arguments")
        if run[0] not in ALLOWED:
            raise AletheiaError(
                "invalid_input",
                f"{name}: only {', '.join(ALLOWED)} may be scheduled, not {run[0]!r}",
            )
        if "--as" in run:
            raise AletheiaError("invalid_input", f"{name}: the worker acts for no one")
        needs = raw.get("needs", [])
        if not (isinstance(needs, list) and all(isinstance(n, str) and n for n in needs)):
            raise AletheiaError("invalid_input", f"{name}: needs is a list of variable names")
        if check is not None:
            check(_defaults_only(run))
        names.add(name)
        tasks.append(Task(name, parse_every(raw.get("every", "")), tuple(run), tuple(needs)))
    return tasks


def default_text() -> str:
    return resources.files("aletheia").joinpath("schedule.toml").read_text()


def load(path: str | None, check: Callable[[list[str]], Any] | None = None) -> list[Task]:
    """The schedule at `path`; the one shipped with Aletheia when it is not
    given; none for `none`."""
    if path == "none":
        return []
    return parse(Path(path).read_text() if path else default_text(), check)


def is_due(store: Store, task: Task, now: datetime) -> bool:
    last = store.last_run(task.name)
    if last is None:
        return True
    wait = task.every if last.ok else min(task.every, RETRY)
    return last.at + wait <= now


def run_due(
    store: Store,
    tasks: list[Task],
    execute: Callable[[list[str]], Any],
    environ: dict[str, str] | None = None,
) -> dict[str, dict]:
    """Run each configured task that is due, one at a time, and record how
    it went. A failure is recorded and does not stop the others."""
    environ = os.environ if environ is None else environ
    done: dict[str, dict] = {}
    for task in tasks:
        argv = task.argv(environ)
        if argv is None or not is_due(store, task, store.clock()):
            continue
        try:
            result = execute(argv)
        except AletheiaError as e:
            ok, detail = False, f"{e.code}: {e.message}"
        except Exception as e:  # a feed down, a file missing: log it, try later
            ok, detail = False, f"{type(e).__name__}: {e}"
        else:
            ok, detail = True, _summary(result)
        store.record_run(task.name, store.clock(), ok, detail)
        done[task.name] = {"ok": ok, "detail": detail}
    return done


def _summary(result: Any) -> str:
    if isinstance(result, dict):
        keep = {k: v for k, v in result.items() if isinstance(v, int | float | str | bool)}
        return ", ".join(f"{k}={v}" for k, v in keep.items())[:500]
    return ""
