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
