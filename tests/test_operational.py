"""Connectors for operational risk: the internal loss-event log, key risk
indicators, and audit and control-test findings."""

from datetime import UTC, datetime

import pytest

from aletheia import connectors
from aletheia.model import AletheiaError

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def write(tmp_path, text, name="x.csv"):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def bad(reader, tmp_path, text, problem):
    with pytest.raises(AletheiaError) as e:
        reader(write(tmp_path, text, "bad.csv"))
    assert problem in e.value.message and "line 2" in e.value.message, e.value.message


LOSSES = """\
id,occurred_on,event_type,description,gross_loss,recoveries,process,business_line,root_cause
L-101,2026-11-03,execution_and_process,Supplier invoice paid to the wrong account,"48,000",30000,supplier payments,finance,bank details changed by email without call-back
L-102,2026-11-20,,Courier lost a laptop,1500,,,,
"""


def test_the_loss_log_becomes_one_signal_per_event(tmp_path, company):
    rows = connectors.read_losses(write(tmp_path, LOSSES))
    assert rows[0]["gross_loss"] == 48000 and rows[1]["recoveries"] is None
    signals = connectors.parse_losses(rows, NOW)
    first = signals[0]
    assert first["id"] == "L-101" and first["kind"] == "loss_event"
    assert first["observed_at"] == "2026-11-03T00:00:00+00:00"
    for line in (
        "Event type: execution, delivery and process management",
        "Gross loss: 48,000",
        "Net loss: 18,000",
        "Root cause: bank details changed",
    ):
        assert line in first["body"]
    assert company.service.ingest("loss-log", company.platform, signals)["new"] == 2
    assert company.service.ingest("loss-log", company.platform, signals)["new"] == 0
    bad(connectors.read_losses, tmp_path, "id,occurred_on\nL-1,2026-01-01\n", "needs description")
    bad(connectors.read_losses, tmp_path, "id,occurred_on,description\nL,yesterday,x\n", "date")
    bad(
        connectors.read_losses,
        tmp_path,
        "id,occurred_on,description,event_type\nL,2026-01-01,x,theft\n",
        "event_type is one of",
    )
    bad(
        connectors.read_losses,
        tmp_path,
        "id,occurred_on,description,gross_loss\nL,2026-01-01,x,lots\n",
        "gross_loss is a number",
    )


KRIS = """\
kri,period,value,amber,red,direction,previous,process,unit
Manual payment overrides,2026-11,14,10,20,,6,supplier payments,a month
Staff turnover in operations,2026-11,4,8,12,,5,,%
Reconciliations completed on time,2026-11,82,95,90,lower_is_worse,97,month-end close,%
Backups restored in test,2026-11,0,1,0,lower_is_worse,,,
"""


def test_only_indicators_at_amber_or_red_are_signals(tmp_path):
    rows = connectors.read_kris(write(tmp_path, KRIS))
    assert [connectors.kri_status(r) for r in rows] == ["amber", "green", "red", "red"]
    signals = connectors.parse_kris(rows, NOW)
    assert [s["id"] for s in signals] == [
        "manual-payment-overrides:2026-11",
        "reconciliations-completed-on-time:2026-11",
        "backups-restored-in-test:2026-11",
    ]
    overrides = signals[0]
    assert overrides["kind"] == "kri" and overrides["title"].startswith(
        "Key risk indicator at amber"
    )
    assert "Value: 14 a month (amber)" in overrides["body"]
    assert "Previous period: 6 a month" in overrides["body"]
    assert "lower is worse" in signals[1]["body"]
    bad(connectors.read_kris, tmp_path, "kri,period,value,amber,red\nX,1,2,10,5\n", "red is beyond")
    bad(
        connectors.read_kris,
        tmp_path,
        "kri,period,value,amber,red,direction\nX,1,2,5,10,sideways\n",
        "direction is",
    )


FINDINGS = """\
id,title,severity,status,control,process,raised_on,due_on,tested,failed,description
IA-26-014,Payments released without a second approval,high,open,Dual approval of supplier payments,supplier payments,2026-11-15,2027-02-28,40,6,Six of forty sampled payments had one approval.
IA-26-002,Visitor log not kept,low,closed,,facilities,2026-03-01,,,,
"""


def test_findings_are_read_when_raised_and_when_their_status_changes(tmp_path, company):
    rows = connectors.read_findings(write(tmp_path, FINDINGS))
    signals = connectors.parse_findings(rows, NOW)
    first = signals[0]
    assert first["id"] == "IA-26-014:open" and first["kind"] == "finding"
    assert "Tested: 40 items, 6 failed" in first["body"]
    assert "Control: Dual approval of supplier payments" in first["body"]
    s = company.service
    assert s.ingest("findings", company.platform, signals)["new"] == 2
    closed = [dict(rows[0], status="closed"), rows[1]]
    assert (
        s.ingest("findings", company.platform, connectors.parse_findings(closed, NOW))["new"] == 1
    )
    assert [x["id"] for x in connectors.parse_findings(rows, NOW, "medium")] == ["IA-26-014:open"]
    bad(
        connectors.read_findings,
        tmp_path,
        "id,title,severity,status\nF,x,urgent,open\n",
        "severity is",
    )
    bad(
        connectors.read_findings,
        tmp_path,
        "id,title,severity,status,tested,failed\nF,x,low,open,4,5\n",
        "failed needs tested",
    )


@pytest.mark.parametrize("text", ["nan", "inf", "-Infinity", "twelve"])
def test_an_amount_in_an_export_is_a_finite_number(tmp_path, text):
    # Issue #53: float() reads "nan" and "inf", which no export means.
    path = tmp_path / "losses.csv"
    path.write_text(f"id,occurred_on,description,gross_loss\nL1,2026-01-02,outage,{text}\n")
    with pytest.raises(AletheiaError, match="gross_loss is a number"):
        connectors.read_losses(str(path))
