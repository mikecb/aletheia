"""Reading Horae's feeds: its anomalies as signals (connectors)."""

import json

import pytest

from aletheia import cli, connectors
from aletheia.model import AletheiaError


def line(cursor, op, status, n=412, score=6.2, **more):
    record = {
        "id": f"horae:default:anomaly:{n}",
        "anomaly": n,
        "site": "default",
        "system": "sys_01JE6Z3K8Q",
        "entity": "sensor.nas_cpu",
        "entity_kind": "host",
        "entity_name": "NAS",
        "mac": "aa:bb:cc:00:11:22",
        "series": "reading:sensor.nas_cpu",
        "status": status,
        "direction": "high",
        "peak_score": score,
        "peak_time": "2026-12-09T11:55:00+00:00",
        "peak_observed": 91.0,
        "peak_expected": 34.5,
        "start_time": "2026-12-09T11:45:00+00:00",
        "end_time": "2026-12-09T12:30:00+00:00" if status == "closed" else None,
        "model": "baseline",
    } | more
    return json.dumps(
        {
            "feed": "anomalies",
            "v": 1,
            "cursor": str(cursor),
            "op": op,
            "recorded_at": "2026-12-09T12:00:00.000000Z",
            "effective_at": record["start_time"],
            "key": {"id": record["id"]},
            "record": record,
        }
    )


def test_anomalies_become_one_signal_when_opened_and_one_when_closed():
    trailer = json.dumps({"feed": "anomalies", "v": 1, "trailer": True, "cursor": "9", "count": 2})
    lines = [
        line(3, "upsert", "open"),
        line(7, "upsert", "open", n=413, score=4.1, system=None, mac=None),
        line(8, "retire", "closed"),
        trailer,
    ]
    signals, cursor = connectors.horae_anomalies(lines)
    assert cursor == "9"
    assert [s["id"] for s in signals] == [
        "horae:default:anomaly:412:open",
        "horae:default:anomaly:413:open",
        "horae:default:anomaly:412:closed",
    ]
    opened, unknown, closed = signals
    assert opened["kind"] == "anomaly"
    assert opened["title"] == "Anomaly open on NAS (high, 6.2 sd)"
    assert "System: sys_01JE6Z3K8Q" in opened["body"] and "MAC: aa:bb:cc:00:11:22" in opened["body"]
    assert "Observational" in opened["body"]
    assert opened["observed_at"] == "2026-12-09T11:45:00+00:00"
    assert "System: not known" in unknown["body"] and "MAC" not in unknown["body"]
    assert closed["observed_at"] == "2026-12-09T12:30:00+00:00" and "Ended:" in closed["body"]

    kept, _ = connectors.horae_anomalies(lines, min_score=5)
    assert [s["id"] for s in kept] == [
        "horae:default:anomaly:412:open",
        "horae:default:anomaly:412:closed",
    ]


def test_an_anomaly_names_the_nomos_change_it_follows():
    """nomos#104: one change reaches Aletheia as an inventory signal and as
    the anomaly that follows it; the anomaly names the event, to be weighed once."""
    follows = line(3, "upsert", "open", nomos_events=["evt_01JF0A"])
    plain = line(4, "upsert", "open", n=413, nomos_events=[])
    (named, unnamed), _ = connectors.horae_anomalies([follows, plain])
    assert "Same change as Nomos inventory event evt_01JF0A" in named["body"]
    assert "Nomos inventory event" not in unnamed["body"]


@pytest.mark.parametrize(
    "bad",
    [
        line(1, "upsert", "pending"),
        line(1, "upsert", "open", score=None),
        line(1, "upsert", "open", start_time="soon"),
        json.dumps(
            {"feed": "readings", "v": 1, "cursor": "1", "op": "upsert", "key": {}, "record": {}}
        ),
    ],
)
def test_a_bad_line_is_refused(bad):
    with pytest.raises(AletheiaError):
        connectors.horae_anomalies([bad])


def test_the_reader_takes_anomalies():
    args = cli.build_parser().parse_args(
        [
            "ingest",
            "feed",
            "--url",
            "https://horae.internal",
            "--source",
            "horae",
            "--feed",
            "anomalies",
            "--kind",
            "anomalies",
            "--min-score",
            "5",
        ]
    )
    assert args.kind == "anomalies" and args.min_score == 5.0


def test_anomalies_on_ignored_entities_are_dropped():
    lines = [
        line(
            1,
            "upsert",
            "open",
            n=1,
            entity="sensor.sp500_index",
            entity_name="S&P 500",
            series="reading:sensor.sp500_index",
        ),
        line(
            2,
            "upsert",
            "open",
            n=2,
            entity="sensor.car",
            entity_name="Car Charge Estimate",
            series="reading:sensor.car",
        ),
        line(3, "upsert", "open", n=3),
    ]
    kept, _ = connectors.horae_anomalies(lines, ignore=["SENSOR.SP500*", " *charge* ", ""])
    assert [s["id"] for s in kept] == ["horae:default:anomaly:3:open"]
    by_series, _ = connectors.horae_anomalies(lines, ignore=["reading:sensor.nas_*"])
    assert [s["id"] for s in by_series] == [
        "horae:default:anomaly:1:open",
        "horae:default:anomaly:2:open",
    ]
    everything, _ = connectors.horae_anomalies(lines, ignore=[])
    assert len(everything) == 3


def test_the_schedule_passes_the_noise_settings_and_runs_without_them():
    from aletheia import schedule

    task = next(t for t in schedule.load(None, cli._check_scheduled) if t.name == "horae-anomalies")
    parser = cli.build_parser()
    unset = parser.parse_args(task.argv({"ALETHEIA_HORAE_URL": "https://horae.internal"}))
    assert unset.min_score is None and unset.ignore == ""
    argv = task.argv(
        {
            "ALETHEIA_HORAE_URL": "https://horae.internal",
            "ALETHEIA_HORAE_MIN_SCORE": "6",
            "ALETHEIA_HORAE_IGNORE": "sensor.sp500*,*charge*",
        }
    )
    args = parser.parse_args(argv)
    assert args.min_score == 6.0 and args.ignore == "sensor.sp500*,*charge*"
