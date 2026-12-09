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
