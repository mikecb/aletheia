"""Third parties as the subjects of risk (DESIGN 10.11)."""

import pytest

from aletheia.model import AletheiaError
from aletheia.state import fold
from tests.conftest import agent
from tests.test_nomos_catalog import catalog  # noqa: F401
from tests.test_nomos_feeds import publisher  # noqa: F401
from tests.test_pallas_register import end, party, read, register  # noqa: F401


def change(company, key, **changes):
    s = company.service
    out = s.propose_risk_change(
        agent("pat"), company.risks["outage"], "per the register", key, changes=changes
    )
    return s.decide_proposal(agent("pat"), out["proposal_id"], "accept", "ok", f"{key}-ok")


def parties(company, who="pat", **kw):
    listed = company.service.list_third_parties(agent(who), **kw)["third_parties"]
    return {p["third_party"]: p for p in listed}


def test_a_risk_names_third_parties_from_the_register(company, register):  # noqa: F811
    s, rid = company.service, company.risks["outage"]
    with pytest.raises(AletheiaError, match="not in Pallas's register"):
        change(company, "t0", third_parties=["ent_nobody"])
    with pytest.raises(AletheiaError, match="names a third party twice"):
        change(company, "t1", third_parties=["ent_acme", "ent_acme"])
    with pytest.raises(AletheiaError, match="has ended"):
        change(company, "t2", third_parties=["ent_old"])
    change(company, "t3", third_parties=["ent_acme"])
    view = s.get_risk(agent("pat"), rid)
    assert view["third_parties"] == [
        {"third_party": "ent_acme", "name": "Acme Payments Ltd", "ended": False}
    ]
    assert fold(company.store.entries()).risks[rid].spec.third_parties == ["ent_acme"]
    assert s.verify()["consistent"]


def test_no_register_read_says_so(company):
    with pytest.raises(AletheiaError, match="no register has been read yet"):
        change(company, "n0", third_parties=["ent_acme"])


def test_a_risk_reaches_a_third_party_by_name_or_through_a_system(company, register):  # noqa: F811
    s, rid = company.service, company.risks["outage"]
    scope = company.store.read().risks[rid].scope_id
    assert parties(company)["ent_acme"]["risks"] == []
    assert "ent_old" not in parties(company) and "ent_old" in parties(company, include_ended=True)

    # Acme serves sys_A: a risk that names sys_A reaches Acme through it.
    change(company, "r1", systems=["sys_A"])
    acme = parties(company)["ent_acme"]
    assert [(r["risk_id"], r["reaches"]) for r in acme["risks"]] == [(rid, "system")]
    assert acme["systems"] == [
        {"system_id": "sys_A", "name": "Payments", "tier": "tier_1", "owner": "per_0002",
         "retired": False, "service": "card processing"}
    ]  # fmt: skip
    assert acme["contract"]["end"] == "2027-02-28" and acme["jurisdictions"] == ["GB"]
    listed = s.list_risks(agent("pat"), scope, third_party="ent_acme")["risks"]
    assert [(r["risk_id"], r["reaches_third_party"]) for r in listed] == [(rid, "system")]

    # Naming it says so, and naming wins over the system.
    change(company, "r2", third_parties=["ent_acme"])
    assert parties(company)["ent_acme"]["risks"][0]["reaches"] == "named"
    change(company, "r3", systems=[])
    listed = s.list_risks(agent("pat"), scope, third_party="ent_acme")["risks"]
    assert [r["reaches_third_party"] for r in listed] == ["named"]
    change(company, "r4", third_parties=[])
    assert s.list_risks(agent("pat"), scope, third_party="ent_acme")["total"] == 0
    with pytest.raises(AletheiaError, match="unknown third party"):
        s.list_risks(agent("pat"), scope, third_party="ent_nobody")
    assert s.list_third_parties(agent("pat"))["register"]["read_at"] is not None


def test_an_ended_third_party_still_named_is_the_owners_action(company, register, capsys):  # noqa: F811
    s, rid = company.service, company.risks["outage"]
    change(company, "e1", third_parties=["ent_acme"])

    def ended(who):
        return [
            a for a in s.list_my_actions(agent(who))["actions"]
            if a["type"] == "review_ended_third_party"
        ]  # fmt: skip

    assert ended("pat") == []
    register.changes["third-parties"] = [
        party(6, "ent_acme", "Acme Payments Ltd", ["sys_A"], ended=True),
        end("third-parties", 6, 1),
    ]
    assert read(register, capsys, "third-parties")["ended"] == ["ent_acme"]
    (item,) = ended("pat")
    assert item["risk_id"] == rid and item["third_party"] == "ent_acme"
    assert ended("rita") == []
    # It may stay named while something else changes, and is then dropped.
    change(company, "e2", title="Outage of the payments platform", third_parties=["ent_acme"])
    change(company, "e3", third_parties=[])
    assert ended("pat") == []
    assert s.verify()["consistent"]


def test_a_parent_carries_what_reaches_its_subsidiaries(company, register, capsys):  # noqa: F811
    s, rid = company.service, company.risks["outage"]
    scope = company.store.read().risks[rid].scope_id
    # Acme belongs to Holdco, which belongs to Topco; an ended sibling carries nothing.
    register.changes["third-parties"] = [
        party(6, "ent_acme", "Acme Payments Ltd", ["sys_A"], parent="ent_holdco"),
        party(7, "ent_holdco", "Holdco plc", parent="ent_topco"),
        party(8, "ent_topco", "Topco SA", parent="ent_acme"),  # a loop in the register
        party(9, "ent_old", "Old Vendor Inc", ["sys_B"], ended=True, parent="ent_holdco"),
        end("third-parties", 9, 4),
    ]
    read(register, capsys, "third-parties")
    change(company, "p1", systems=["sys_A", "sys_B"])
    listed = parties(company)
    assert listed["ent_holdco"]["subsidiaries"] == ["ent_acme", "ent_topco"]
    assert [(r["risk_id"], r["reaches"]) for r in listed["ent_acme"]["risks"]] == [(rid, "system")]
    for above in ("ent_holdco", "ent_topco"):
        (risk,) = listed[above]["risks"]  # once, however many ways down
        assert (risk["reaches"], risk["through_subsidiary"]) == ("subsidiary", "ent_acme")
    (row,) = s.list_risks(agent("pat"), scope, third_party="ent_holdco")["risks"]
    assert row["reaches_third_party"] == "subsidiary" and row["through_subsidiary"] == "ent_acme"
    # Naming the parent itself is nearer than any subsidiary.
    change(company, "p2", third_parties=["ent_holdco"])
    (risk,) = parties(company)["ent_holdco"]["risks"]
    assert risk["reaches"] == "named" and "through_subsidiary" not in risk


def test_a_loss_names_the_third_party_behind_it(company, register, capsys):  # noqa: F811
    from tests.conftest import person

    s, rid = company.service, company.risks["outage"]

    def report(who, key, kind="loss", **kw):
        return s.report_loss_event(who, kind, "2026-12-01", "Card processing failed",
                                   "from the incident report", key, risk_id=rid, **kw)  # fmt: skip

    with pytest.raises(AletheiaError, match="unknown third party"):
        report(person("pat"), "l0", cost=1000, third_party="ent_nobody")
    assert parties(company)["ent_acme"]["record"] == {
        "losses": 0, "near_misses": 0, "cost": "0", "last": None, "through_subsidiaries": 0,
    }  # fmt: skip

    # An agent's report counts once a person confirms it, and shows who was behind it.
    pending = report(agent("pat"), "l1", cost=40_000, third_party="ent_acme")
    (waiting,) = [
        a for a in s.list_my_actions(person("pat"))["actions"]
        if a.get("event_id") == pending["event_id"]
    ]  # fmt: skip
    assert waiting["third_party"] == {
        "third_party": "ent_acme", "name": "Acme Payments Ltd", "ended": False,
    }  # fmt: skip
    assert parties(company)["ent_acme"]["record"]["losses"] == 0
    s.decide_loss(person("pat"), pending["event_id"], "confirm")
    report(person("pat"), "l2", kind="near_miss", third_party="ent_acme")
    report(person("pat"), "l3", cost=5_000)  # names no third party
    # An ended third party can still have been behind a loss.
    report(person("pat"), "l4", cost=2_000, third_party="ent_old")
    record = parties(company)["ent_acme"]["record"]
    assert record == {"losses": 1, "near_misses": 1, "cost": "40000", "last": "2026-12-01",
                      "through_subsidiaries": 0}  # fmt: skip
    assert parties(company, include_ended=True)["ent_old"]["record"]["cost"] == "2000"

    # A parent carries what its subsidiaries cost.
    register.changes["third-parties"] = [
        party(6, "ent_acme", "Acme Payments Ltd", ["sys_A"], parent="ent_holdco"),
        party(7, "ent_holdco", "Holdco plc"),
        end("third-parties", 7, 2),
    ]
    read(register, capsys, "third-parties")
    above = parties(company)["ent_holdco"]["record"]
    assert (above["losses"], above["cost"], above["through_subsidiaries"]) == (1, "40000", 2)
    assert fold(company.store.entries()).losses[pending["event_id"]].third_party == "ent_acme"
    assert s.verify()["consistent"]


def gaps(company, kind, who="rita"):
    return [a for a in company.service.list_my_actions(agent(who))["actions"] if a["type"] == kind]


def test_a_third_party_no_risk_reaches_is_the_risk_functions(company, register, capsys):  # noqa: F811
    register.changes["third-parties"] = [
        party(6, "ent_books", "Books & Co", ["sys_B"]),  # serves a tier 2 system
        party(7, "ent_zed", "A Cleaner Ltd"),  # serves none
        end("third-parties", 7, 2),
    ]
    read(register, capsys, "third-parties")
    found = gaps(company, "name_risks_for_third_party")
    # Most critical system served first; the ended one is not asked about.
    assert [a["third_party"] for a in found] == ["ent_acme", "ent_books", "ent_zed"]
    assert [a["most_critical_tier"] for a in found] == ["tier_1", "tier_2", None]
    assert gaps(company, "name_risks_for_third_party", "pat") == []
    change(company, "g1", systems=["sys_A"])  # reaches Acme through its system
    left = [a["third_party"] for a in gaps(company, "name_risks_for_third_party")]
    assert left == ["ent_books", "ent_zed"]


def test_a_third_party_behind_several_scopes_with_no_shared_driver(company, register):  # noqa: F811
    s, state = company.service, company.store.read()
    outage = state.risks[company.risks["outage"]]
    other = next(
        r
        for r in state.active_risks()
        if r.scope_id != outage.scope_id and r.spec.harm_class is None
    )
    owner = state.scopes[other.scope_id].owner

    def name(risk, who, key, **changes):
        out = s.propose_risk_change(agent(who), risk.id, "per the register", key, changes=changes)
        s.decide_proposal(agent(who), out["proposal_id"], "accept", "ok", f"{key}-ok")

    name(outage, "pat", "d1", third_parties=["ent_acme"])
    assert gaps(company, "model_third_party_as_driver") == []  # one scope only
    name(other, owner, "d2", third_parties=["ent_acme"])
    (item,) = gaps(company, "model_third_party_as_driver")
    assert item["third_party"] == "ent_acme"
    assert item["risks"] == sorted([outage.id, other.id])
    assert item["scopes"] == sorted([outage.scope_id, other.scope_id])
    assert gaps(company, "model_third_party_as_driver", "pat") == []

    # A driver linked from both scopes settles it.
    driver = next(iter(sorted(company.store.read().drivers)))
    link = [{"driver_id": driver, "frequency_multiplier": 2.0}]
    name(outage, "pat", "d3", drivers=link)
    assert len(gaps(company, "model_third_party_as_driver")) == 1  # only one scope so far
    name(other, owner, "d4", drivers=link)
    assert gaps(company, "model_third_party_as_driver") == []
    assert s.verify()["consistent"]


def test_the_risk_feed_says_what_is_at_stake_at_a_third_party(company, register, capsys):  # noqa: F811
    import json

    from aletheia import riskfeed
    from tests.conftest import person

    s, rid = company.service, company.risks["outage"]
    scope = company.store.read().risks[rid].scope_id
    register.changes["third-parties"] = [
        party(6, "ent_acme", "Acme Payments Ltd", ["sys_A"], parent="ent_holdco"),
        party(7, "ent_holdco", "Holdco plc"),
        end("third-parties", 7, 2),
    ]
    read(register, capsys, "third-parties")
    change(company, "f1", systems=["sys_A"])
    s.grant_feed(person("rita"), "pallas", "risk")
    s.publish_feeds()
    current, last = company.store.published_current("risk")
    assert '{"third_party":"ent_old"}' not in current  # ended: not in the feed
    acme = current['{"third_party":"ent_acme"}']["record"]
    assert acme == {
        "kind": "third_party", "name": "Acme Payments Ltd", "active_risks": 1, "named": 0,
        "through_systems": 1, "through_subsidiaries": 0, "subsidiaries": [],
        "scopes": [scope], "band": acme["band"], "breach_open": False,
        "figures": acme["figures"],
    }  # fmt: skip
    assert acme["figures"]["expected_loss"] > 0 and set(acme["figures"]) == {
        "currency", "expected_loss", "expected_shortfall_95",
    }  # fmt: skip
    # The same risk, and so the same money, as the system it comes through.
    system = current['{"system_id":"sys_A"}']["record"]
    assert acme["figures"] == system["figures"] and acme["band"] == system["band"]
    # The parent carries it, once, as through a subsidiary.
    above = current['{"third_party":"ent_holdco"}']["record"]
    assert (above["active_risks"], above["through_subsidiaries"]) == (1, 1)
    assert above["subsidiaries"] == ["ent_acme"] and above["figures"] == acme["figures"]
    # Money only under its own grant.
    line = riskfeed.for_reader({"record": acme}, ["risk"])
    assert "figures" not in line["record"] and line["record"]["active_risks"] == 1

    # A third party nothing reaches has no band; an ended one is retired from the feed.
    change(company, "f2", systems=[])
    register.changes["third-parties"] = [
        party(8, "ent_holdco", "Holdco plc", ended=True),
        end("third-parties", 8, 1),
    ]
    read(register, capsys, "third-parties")
    s.publish_feeds()
    lines = {json.dumps(x["key"]): x for x in company.store.published("risk", last, 100)}
    assert lines['{"third_party": "ent_holdco"}']["op"] == "retire"
    quiet = lines['{"third_party": "ent_acme"}']
    assert quiet["op"] == "upsert" and quiet["record"]["band"] is None
    assert quiet["record"]["active_risks"] == 0


def test_what_nomos_measures_about_a_third_party_is_shown_beside_it(company, register, capsys):  # noqa: F811
    from tests.test_nomos_feeds import trailer
    from tests.test_sibling_indicators import read as read_readings
    from tests.test_sibling_indicators import reading

    assert parties(company)["ent_acme"]["readings"] is None  # nobody measures it yet
    at = "2026-12-01T00:00:00Z"

    def posture(cursor, measure, value):
        line = reading(cursor, "ent_acme", measure, value, at, third_party="ent_acme")
        line["record"]["counts"] = {"feed": "third-parties", "system": None, "tier": None,
                                    "third_party": "ent_acme"}  # fmt: skip
        return line

    register.snapshots["readings"] = [
        posture(20, "thirdparty.systems", 1),
        posture(21, "thirdparty.connections_unrecorded", 2),
        reading(22, "all", "findings.open_high", 4),  # about no third party
        trailer("readings", 22, 3),
    ]
    register.changes["readings"] = []
    assert len(read_readings(register, capsys, company)["unregistered"]) == 3
    found = parties(company)["ent_acme"]["readings"]
    assert [(r["source_ref"], r["last_value"], r["indicator_id"]) for r in found] == [
        ("nomos:ent_acme:thirdparty.connections_unrecorded", 2, None),
        ("nomos:ent_acme:thirdparty.systems", 1, None),
    ]
    assert found[0]["unit"] == "count" and found[0]["last_at"].startswith("2026-12-01")


ACME_OUTAGE = {
    "id": "drv_acme_outage",
    "name": "Acme Payments: outage",
    "range": {"low": 0.02, "high": 0.2},
    "third_party": "ent_acme",
    "event": "outage",
    "tolerance": "down for more than four hours in business hours",
}


def test_a_third_partys_failure_is_held_as_a_driver(company, register):  # noqa: F811
    from tests.conftest import person

    s, state = company.service, company.store.read()
    outage = state.risks[company.risks["outage"]]
    other = next(
        r
        for r in state.active_risks()
        if r.scope_id != outage.scope_id and r.spec.harm_class is None
    )
    owner = state.scopes[other.scope_id].owner

    def name(risk, who, key, **changes):
        out = s.propose_risk_change(agent(who), risk.id, "per the register", key, changes=changes)
        s.decide_proposal(agent(who), out["proposal_id"], "accept", "ok", f"{key}-ok")
        return out

    name(outage, "pat", "d1", third_parties=["ent_acme"])
    name(other, owner, "d2", third_parties=["ent_acme"])
    (item,) = gaps(company, "model_third_party_as_driver")
    suggested = item["suggested_driver"]
    assert suggested["third_party"] == "ent_acme" and suggested["drivers_in_its_group"] == []
    assert gaps(company, "link_risks_to_third_party_driver") == []

    # What it is the failure of, and what counts as one, are both said.
    for bad, code in (
        (ACME_OUTAGE | {"event": None}, "invalid_input"),
        (ACME_OUTAGE | {"third_party": None}, "invalid_input"),
        (ACME_OUTAGE | {"tolerance": " "}, "invalid_input"),
        (ACME_OUTAGE | {"event": "strike"}, "invalid_input"),
        (ACME_OUTAGE | {"third_party": "ent_nobody"}, "invalid_input"),
        ({"id": "d", "name": "d", "probability": 0.1, "tolerance": "x"}, "invalid_input"),
    ):
        with pytest.raises(AletheiaError) as e:
            s.set_driver(person("rita"), bad, "t", f"bad:{bad}")
        assert e.value.code == code
    s.set_driver(person("rita"), ACME_OUTAGE, "one failure reaches both", "drv:acme")
    with pytest.raises(AletheiaError) as e:  # one driver for each failure of a third party
        s.set_driver(person("rita"), ACME_OUTAGE | {"id": "drv_again"}, "t", "drv:again")
    assert e.value.code == "conflict"
    s.set_driver(person("rita"), ACME_OUTAGE | {"tolerance": "down over two hours"}, "t", "drv:2")

    view = s.get_driver(agent("rita"), "drv_acme_outage")
    assert view["third_party"] == {
        "third_party": "ent_acme", "name": "Acme Payments Ltd", "ended": False, "event": "outage",
    }  # fmt: skip
    assert view["tolerance"] == "down over two hours"
    assert s.get_driver(agent("rita"), "drv_recession")["third_party"] is None
    assert parties(company)["ent_acme"]["drivers"] == [
        {"driver_id": "drv_acme_outage", "name": "Acme Payments: outage", "event": "outage"}
    ]

    # The risk function is shown the risks a failure would reach and the
    # model does not, with what each is linked to now.
    (todo,) = gaps(company, "link_risks_to_third_party_driver")
    assert (todo["driver_id"], todo["event"], todo["third_party"]) == (
        "drv_acme_outage", "outage", "ent_acme",
    )  # fmt: skip
    assert {r["risk_id"]: r["reaches"] for r in todo["risks"]} == {
        outage.id: "named", other.id: "named",
    }  # fmt: skip
    assert gaps(company, "link_risks_to_third_party_driver", "pat") == []
    now = next(r for r in todo["risks"] if r["risk_id"] == outage.id)["drivers_now"]
    link = now + [{"driver_id": "drv_acme_outage", "frequency_multiplier": 6.0}]

    # A link waits for the risk's owner like any other; once asked for, it
    # is no longer the risk function's to chase.
    asked = s.propose_risk_change(
        agent("rita"), outage.id, "Acme's outage is this risk's main cause", "l1",
        changes={"drivers": link},
    )  # fmt: skip
    (todo,) = gaps(company, "link_risks_to_third_party_driver")
    assert [r["risk_id"] for r in todo["risks"]] == [other.id]
    s.decide_proposal(agent("pat"), asked["proposal_id"], "accept", "ok", "l1-ok")
    name(other, owner, "l2", drivers=[{"driver_id": "drv_acme_outage", "requires": True}])
    assert gaps(company, "link_risks_to_third_party_driver") == []
    assert gaps(company, "model_third_party_as_driver") == []  # a driver both scopes share

    # One failure now reaches both in the same simulated year.
    top = s.get_dependence(agent("ceo"), company.root)
    cause = next(c for c in top["causes"] if c["id"] == "drv_acme_outage")
    assert cause["risks"] == 2 and int(cause["adds"]) > 0
    assert s.verify()["consistent"]
