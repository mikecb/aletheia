"""Reading Nomos's inventory changes as signals (connectors)."""

import json

import pytest

from aletheia import cli, connectors, schedule
from aletheia.model import AletheiaError


def line(cursor, type_, n=None, **more):
    record = {"type": type_, "system": "sys_01JE6Z3K8Q", "subject": None, "sources": []} | more
    return json.dumps(
        {
            "feed": "inventory-changes",
            "v": 1,
            "cursor": str(cursor),
            "op": "upsert",
            "recorded_at": "2026-12-09T12:00:00Z",
            "effective_at": "2026-12-09T11:58:00Z",
            "key": {"event": f"evt_{n or cursor:04d}"},
            "record": record,
        }
    )


DEVICE = {
    "item": "unifi:client:default/aa:bb:cc:00:11:22",
    "class": "Host",
    "type": "unifi_client",
    "label": "unifi:client:default/aa:bb:cc:00:11:22",
    "mac": "aa:bb:cc:00:11:22",
}

LINES = [
    line(1, "system.confirmed"),
    line(2, "asset.added", subject=DEVICE, initial=True),
    line(3, "system.attribute_changed", attribute="criticality"),
    line(4, "asset.added", subject=DEVICE | {"item": "x", "label": "new-laptop"}, initial=False),
    line(5, "asset.removed", subject=DEVICE, initial=False),
    line(6, "tenant.added", system=None),
    json.dumps({"feed": "inventory-changes", "v": 1, "trailer": True, "cursor": "9", "count": 6}),
]


def test_system_events_are_signals_by_default():
    signals, cursor = connectors.nomos_inventory_changes(LINES)
    assert cursor == "9"
    assert [s["id"] for s in signals] == ["evt_0001", "evt_0003"]
    confirmed, attribute = signals
    assert confirmed["kind"] == "inventory"
    assert confirmed["title"] == "system.confirmed on sys_01JE6Z3K8Q"
    assert confirmed["observed_at"] == "2026-12-09T11:58:00+00:00"
    assert "Attribute: criticality" in attribute["body"]


def test_asset_events_are_read_when_asked_and_initial_ones_never():
    signals, _ = connectors.nomos_inventory_changes(LINES, types=["system.*", "asset.*"])
    assert [s["id"] for s in signals] == ["evt_0001", "evt_0003", "evt_0004", "evt_0005"]
    added, removed = signals[2:]
    assert added["title"] == "asset.added on sys_01JE6Z3K8Q: new-laptop"
    assert "MAC: aa:bb:cc:00:11:22" in removed["body"]
    everything, _ = connectors.nomos_inventory_changes(LINES, types=["*"])
    assert everything[-1]["title"] == "tenant.added on no system"


@pytest.mark.parametrize(
    "bad",
    [
        line(1, ""),
        json.dumps(
            {"feed": "findings", "v": 1, "cursor": "1", "op": "upsert", "key": {}, "record": {}}
        ),  # fmt: skip
        json.dumps(
            {
                "feed": "inventory-changes",
                "v": 1,
                "cursor": "1",
                "op": "upsert",
                "key": {},
                "record": {"type": "system.confirmed"},
            }
        ),  # fmt: skip
    ],
)
def test_a_bad_line_is_refused(bad):
    with pytest.raises(AletheiaError):
        connectors.nomos_inventory_changes([bad])


def test_the_schedule_reads_system_events_unless_told_otherwise():
    task = next(
        t for t in schedule.load(None, cli._check_scheduled) if t.name == "nomos-inventory-changes"
    )
    parser = cli.build_parser()
    assert task.argv({}) is None
    args = parser.parse_args(task.argv({"ALETHEIA_NOMOS_URL": "https://nomos.internal"}))
    assert args.kind == "inventory-changes" and args.feed == "inventory-changes"
    assert args.types == "" and args.client_env == "ALETHEIA_NOMOS"
    args = parser.parse_args(
        task.argv(
            {
                "ALETHEIA_NOMOS_URL": "https://nomos.internal",
                "ALETHEIA_NOMOS_CHANGE_TYPES": "system.*,asset.*",
            }
        )
    )
    assert args.types == "system.*,asset.*"
