"""The years a driver is on record for, and what was stated about it scored
against them (DESIGN 10.12)."""

from datetime import UTC, datetime, timedelta

import pytest

from aletheia import driverrecord, inference
from aletheia.model import Driver, Evidence, Range
from tests.conftest import add_risk, agent, person
from tests.test_driver_network import believed, err


def driver(present: dict[int, bool], **extra) -> Driver:
    belief = Range(low=0.05, high=0.3)
    return Driver(
        id="d",
        name="D",
        range=belief,
        prior=inference.fit_beta(belief),
        evidence=[
            Evidence(
                id=f"ev{y}", factor="probability", observations={"years": 1, "occurred": int(x)},
                year=y, summary="", submitted_by="t", recorded_at=datetime(2030, 1, 1, tzinfo=UTC),
            )
            for y, x in present.items()
        ],
        **extra,
    )  # fmt: skip


def test_whether_it_stays_is_scored_against_the_years_after_a_year_present():
    # Present three years running, then gone: two of three stayed.
    run = {2020: False, 2021: True, 2022: True, 2023: True, 2024: False}
    assert driverrecord.years(driver(run)) == run
    stated = driverrecord.stays(driver(run, stays=0.6))
    assert (stated["years_after_a_year_present"], stated["present_again_in"]) == (3, 2)
    assert stated["expected_as_stated"] > stated["expected_if_drawn_afresh"]
    assert stated["log_ratio_for_what_was_stated"] > 0 and not stated["flagged"]
    # Nothing stated, and it stayed more than a year drawn afresh would.
    unstated = driverrecord.stays(driver(run))
    assert unstated["chance_of_so_many_if_drawn_afresh"] < 0.1
    long_run = dict.fromkeys(range(2015, 2021), True)
    assert driverrecord.stays(driver(long_run))["flagged"]
    # Stated to stay, and it never has.
    never = {2018: True, 2019: False, 2020: True, 2021: False, 2022: True, 2023: False}
    found = driverrecord.stays(driver(never, stays=0.8))
    assert found["present_again_in"] == 0 and found["flagged"]
    assert "less often" in found["why"]
    assert driverrecord.stays(driver(never, persistent=True))["flagged"]
    # Too few years to say, and none after a year present.
    assert not driverrecord.stays(driver({2020: True, 2021: False}, stays=0.8))["flagged"]
    assert driverrecord.stays(driver({2020: False, 2021: False, 2023: True})) is None


def year(s, y, present, key=""):
    return s.submit_driver_evidence(
        agent("rita"), "drv_recession", "observed", f"{y}", "national statistics", f"year:{y}{key}",
        observations={"years": 1, "occurred": int(present)}, year=y,
    )  # fmt: skip


def test_a_year_is_recorded_once_and_moves_the_belief(company):
    s = believed(company)
    before = s.get_driver(agent("pat"), "drv_recession")
    assert "years_on_record" not in before
    out = year(s, 2025, True)
    assert (
        out["outcome"] == "applied" and out["probability"]["after"] > out["probability"]["before"]
    )
    year(s, 2024, False)
    year(s, 2026, True)  # the year still running: it has happened
    view = s.get_driver(agent("pat"), "drv_recession")
    assert view["years_on_record"] == {"present": [2025, 2026], "absent": [2024]}
    assert view["stays_record"]["present_again_in"] == 1
    assert err(year, s, 2025, False, key="again").code == "conflict"

    def bad(**kw):
        fields = {"observations": {"years": 1, "occurred": 0}, "year": 2020} | kw
        return err(
            s.submit_driver_evidence, agent("rita"), "drv_recession",
            fields.pop("kind", "observed"), "x", "r", f"bad:{sorted(kw.items())}", **fields,
        )  # fmt: skip

    assert "not over" in bad(year=2026).message
    assert "up to 2026" in bad(year=2027).message
    assert "up to 2026" in bad(year=True).message
    assert "one year" in bad(observations={"years": 2, "occurred": 1}).message
    judged = bad(
        kind="judged", confidence=0.5, reasoning="r", observations={"years": 1, "occurred": 1}
    )
    assert "one year" in judged.message
    assert s.verify()["consistent"]


def test_a_links_strength_is_scored_against_the_years_the_driver_was_present(company):
    s = believed(company)
    supplier = company.risks["supplier"]  # three times as frequent in a recession
    follows = add_risk(
        s, "pat", company.platform, "Customers default", origin="exogenous", arises_from=None,
        drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 3.0}],
    )  # fmt: skip
    needs = add_risk(
        s, "pat", company.platform, "Only in a recession", origin="exogenous", arises_from=None,
        drivers=[{"driver_id": "drv_recession", "requires": True}],
    )  # fmt: skip
    assert "record" not in s.get_risk(agent("pat"), supplier)["drivers"][0]
    company.store.clock.now += timedelta(days=1523)  # early 2031
    for y, present in ((2027, False), (2028, True), (2029, True), (2030, False)):
        year(s, y, present)

    def loss(rid, on, key):
        s.report_loss_event(
            person("pat"), "loss", on, "it happened", "seen", key, risk_id=rid, cost=10_000
        )

    # The supplier risk's five events all fell in years without a recession;
    # the other's in the years with one.
    for n, on in enumerate(("2027-03-01", "2027-06-01", "2027-09-01", "2030-02-01", "2030-07-01")):
        loss(supplier, on, f"s{n}")
    for n, on in enumerate(("2028-03-01", "2028-09-01", "2029-02-01", "2029-07-01")):
        loss(follows, on, f"f{n}")
    loss(needs, "2030-05-01", "n0")

    against = s.get_risk(agent("pat"), supplier)["drivers"][0]["record"]
    assert against == {
        "years_present": 2.0,
        "events_in_them": 0,
        "years_absent": 2.0,
        "events_in_them_absent": 5,
        "flagged": True,
        "log_ratio_for_the_link": pytest.approx(-3.466, abs=0.001),
        "why": "its events have not fallen in the years the link says",
    }
    held = s.get_risk(agent("pat"), follows)["drivers"][0]["record"]
    assert held["log_ratio_for_the_link"] > 0 and not held["flagged"]
    broken = s.get_risk(agent("pat"), needs)["drivers"][0]["record"]
    assert broken["flagged"] and "absent" in broken["why"]

    def flagged(who):
        return {
            a.get("risk_id"): a
            for a in s.list_my_actions(agent(who))["actions"]
            if a["type"] == "review_driver_link"
        }

    assert set(flagged("rita")) == {supplier, needs} and flagged("pat") == {}
    item = flagged("rita")[supplier]
    assert item["driver"] == "Recession" and item["owner"] == "pat" and item["record"] == against
    assert s.verify()["consistent"]


def test_a_driver_that_keeps_staying_is_put_to_the_risk_function(company):
    s = believed(company)
    for y in range(2021, 2026):
        year(s, y, True)

    def asked(who):
        return [
            a
            for a in s.list_my_actions(agent(who))["actions"]
            if a["type"] == "review_driver_stays"
        ]

    (item,) = asked("rita")
    assert item["driver_id"] == "drv_recession" and item["record"]["present_again_in"] == 4
    assert "more often" in item["record"]["why"] and asked("pat") == []
    # Once it is said to stay, the record agrees with what is stated.
    s.set_driver(
        person("rita"),
        {"id": "drv_recession", "name": "Recession", "range": {"low": 0.05, "high": 0.3}, "stays": 0.8},
        "the record", "stays",
    )  # fmt: skip
    assert asked("rita") == []
    assert s.get_driver(agent("pat"), "drv_recession")["years_on_record"]["present"] == [
        2021, 2022, 2023, 2024, 2025,
    ]  # fmt: skip
