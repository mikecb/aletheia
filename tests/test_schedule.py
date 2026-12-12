"""The worker's schedule: reading feeds and calibrating on a cadence, with
nothing done for a person (schedule, cli worker)."""

import json
from datetime import timedelta

import pytest

from aletheia import cli, connectors, schedule
from aletheia.model import AletheiaError
from aletheia.service import Service


def tasks(text: str) -> list[schedule.Task]:
    return schedule.parse(text, cli._check_scheduled)


def test_every_reads_minutes_hours_and_days():
    assert schedule.parse_every("15m") == timedelta(minutes=15)
    assert schedule.parse_every("2h") == timedelta(hours=2)
    assert schedule.parse_every(" 30d ") == timedelta(days=30)
    for bad in ("", "0m", "1w", "fortnightly", "-1d"):
        with pytest.raises(AletheiaError):
            schedule.parse_every(bad)


@pytest.mark.parametrize(
    "text, says",
    [
        ('[[task]]\nname="x"\nevery="1d"\nrun=["grant-role"]', "may be scheduled"),
        ('[[task]]\nname="x"\nevery="1d"\nrun=["approve", "d1"]', "may be scheduled"),
        ('[[task]]\nname="x"\nevery="1d"\nrun=["ingest", "kev", "--as", "ceo"]', "no one"),
        ('[[task]]\nname="x"\nevery="1d"\nrun=["ingest", "nope"]', "does not parse"),
        ('[[task]]\nname="x"\nevery="1d"\nrun="calibrate"', "list of arguments"),
        ('[[task]]\nevery="1d"\nrun=["calibrate"]', "needs a name"),
        ('[[task]]\nname="x"\nrun=["calibrate"]', "every must be"),
        (
            '[[task]]\nname="x"\nevery="1d"\nrun=["calibrate"]\n'
            '[[task]]\nname="x"\nevery="1d"\nrun=["calibrate"]',
            "two tasks",
        ),
        ("[[task]", "not valid TOML"),
    ],
)
def test_a_schedule_that_would_act_for_someone_or_not_run_is_refused(text, says):
    with pytest.raises(AletheiaError) as e:
        tasks(text)
    assert says in e.value.message


def test_the_shipped_schedule_parses_and_runs_nothing_until_configured():
    shipped = schedule.load(None, cli._check_scheduled)
    assert {t.name for t in shipped} == {
        "nomos-findings",
        "nomos-control-results",
        "nomos-inventory-changes",
        "nomos-catalog",
        "nomos-readings",
        "pallas-expected-controls",
        "pallas-criticality-tiers",
        "pallas-third-parties",
        "horae-readings",
        "horae-anomalies",
        "kev",
        "sanctions",
        "sanctions-register",
        "risk-feed",
        "calibrate",
    }
    every = {t.name: t.every for t in shipped}
    assert every["nomos-findings"] == timedelta(minutes=15)
    assert every["kev"] == every["sanctions"] == timedelta(days=1)
    assert every["calibrate"] == timedelta(days=30)
    configured = [t.name for t in shipped if t.argv({}) is not None]
    assert configured == ["risk-feed", "calibrate"]
    nomos = next(t for t in shipped if t.name == "nomos-findings")
    argv = nomos.argv({"ALETHEIA_NOMOS_URL": "https://nomos.internal"})
    assert argv[argv.index("--url") + 1] == "https://nomos.internal"
    assert "--client-env" in argv
    register = next(t for t in shipped if t.name == "sanctions-register")
    assert register.argv({"ALETHEIA_SUPPLIERS": "x.csv"}) is None
    assert register.argv({"ALETHEIA_PALLAS_URL": "https://pallas.internal"}) == [
        "ingest",
        "sanctions",
    ]
    horae = next(t for t in shipped if t.name == "horae-readings")
    argv = horae.argv({"ALETHEIA_HORAE_URL": "https://horae.internal"})
    assert argv[argv.index("--source") + 1] == "horae"
    assert argv[argv.index("--client-env") + 1] == "ALETHEIA_HORAE"
    assert every["horae-readings"] == timedelta(minutes=15)
    assert schedule.load("none") == []


def test_a_variable_that_is_empty_counts_as_unset():
    (task,) = tasks('[[task]]\nname="kev"\nevery="1d"\nrun=["ingest","kev","--match","${M}"]')
    assert task.argv({"M": ""}) is None
    assert task.argv({"M": "acme,widget"}) == ["ingest", "kev", "--match", "acme,widget"]


def test_a_variable_with_a_default_is_a_setting_and_never_skips_the_task():
    (task,) = tasks(
        '[[task]]\nname="kev"\nevery="1d"\nrun=["ingest","kev","--match","${M}:${S:-}:${D:-7}"]'
    )
    assert task.argv({}) is None
    assert task.argv({"M": "acme"}) == ["ingest", "kev", "--match", "acme::7"]
    assert task.argv({"M": "acme", "S": "s", "D": ""}) == ["ingest", "kev", "--match", "acme:s:7"]


def test_tasks_run_when_due_and_failures_are_retried_within_the_hour(store):
    calls: list[list[str]] = []
    fail = {"on": False}

    def execute(argv):
        calls.append(argv)
        if fail["on"]:
            raise AletheiaError("invalid_input", "the feed is down")
        return {"added": 2, "nested": {"skipped": True}}

    plan = tasks(
        '[[task]]\nname="often"\nevery="15m"\nrun=["calibrate"]\n'
        '[[task]]\nname="daily"\nevery="1d"\nrun=["ingest","kev","--match","${M}"]\n'
        '[[task]]\nname="unset"\nevery="15m"\nrun=["ingest","kev","--match","${UNSET}"]'
    )
    env = {"M": "acme"}
    done = schedule.run_due(store, plan, execute, env)
    assert done == {
        "often": {"ok": True, "detail": "added=2"},
        "daily": {"ok": True, "detail": "added=2"},
    }
    assert schedule.run_due(store, plan, execute, env) == {}

    store.clock.now += timedelta(minutes=15)
    fail["on"] = True
    done = schedule.run_due(store, plan, execute, env)
    assert done == {"often": {"ok": False, "detail": "invalid_input: the feed is down"}}
    last = store.last_run("often")
    assert not last.ok and last.detail == "invalid_input: the feed is down"

    # A failed daily task is tried again after an hour, not a day.
    store.clock.now += timedelta(days=1)
    assert set(schedule.run_due(store, plan, execute, env)) == {"often", "daily"}
    store.clock.now += timedelta(minutes=30)
    fail["on"] = False
    assert set(schedule.run_due(store, plan, execute, env)) == {"often"}
    store.clock.now += timedelta(minutes=31)
    assert set(schedule.run_due(store, plan, execute, env)) == {"often", "daily"}
    assert store.last_run("daily").ok
    assert all(c[0] in ("calibrate", "ingest") for c in calls)


def test_an_unexpected_error_is_recorded_and_does_not_stop_the_others(store):
    plan = tasks(
        '[[task]]\nname="a"\nevery="1h"\nrun=["calibrate"]\n'
        '[[task]]\nname="b"\nevery="1h"\nrun=["plan-jobs"]'
    )

    def execute(argv):
        if argv == ["calibrate"]:
            raise OSError("connection reset")
        return {"queued": 1}

    done = schedule.run_due(store, plan, execute, {})
    assert done["a"] == {"ok": False, "detail": "OSError: connection reset"}
    assert done["b"] == {"ok": True, "detail": "queued=1"}


def test_the_worker_waits_for_the_company_then_reads_and_calibrates(store, tmp_path, monkeypatch):
    signals = tmp_path / "incidents.jsonl"
    signals.write_text(json.dumps({"id": "INC-1", "title": "Disk failure on db-2"}) + "\n")
    monkeypatch.setenv("ALETHEIA_TEST_INCIDENTS", str(signals))
    monkeypatch.setattr(
        connectors,
        "fetch_kev",
        lambda: {
            "vulnerabilities": [
                {
                    "cveID": "CVE-2026-0001",
                    "dateAdded": "2026-11-30",
                    "vendorProject": "Acme",
                    "product": "Widget",
                }
            ]
        },
    )
    monkeypatch.setenv("ALETHEIA_KEV_MATCH", "widget")
    plan = tasks(
        '[[task]]\nname="tickets"\nevery="1h"\n'
        'run=["ingest","file","${ALETHEIA_TEST_INCIDENTS}","--source","tickets"]\n'
        '[[task]]\nname="kev"\nevery="1d"\nrun=["ingest","kev","--match","${ALETHEIA_KEV_MATCH}"]\n'
        '[[task]]\nname="calibrate"\nevery="30d"\nrun=["calibrate"]'
    )
    service = Service(store)
    # No company yet: there is no scope to record anything in.
    assert cli._run_scheduled(service, store, plan) == {}
    assert store.last_run("tickets") is None

    from tests.conftest import person

    service.bootstrap(person("ceo"), "Acme", "ceo", {"trials": 500})
    done = cli._run_scheduled(service, store, plan)
    assert {name: r["ok"] for name, r in done.items()} == {
        "tickets": True,
        "kev": True,
        "calibrate": True,
    }, done
    state = store.read()
    assert "tickets:INC-1" in state.signals
    assert "cisa-kev:CVE-2026-0001" in state.signals
    assert state.calibration
    # Read again an hour later: the signal already recorded is skipped.
    store.clock.now += timedelta(hours=1)
    again = cli._run_scheduled(service, store, plan)
    assert set(again) == {"tickets"} and again["tickets"]["ok"]
    assert len([s for s in store.read().signals if s.startswith("tickets:")]) == 1


def test_the_worker_refuses_a_bad_schedule_before_it_starts(tmp_path, monkeypatch):
    path = tmp_path / "schedule.toml"
    path.write_text('[[task]]\nname="x"\nevery="1d"\nrun=["grant-role","--to","eve"]')
    monkeypatch.setattr(cli, "_service", lambda: (None, None))
    with pytest.raises(SystemExit):
        cli.main(["worker", "--schedule", str(path)])
