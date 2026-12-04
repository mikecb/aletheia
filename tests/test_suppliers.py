"""Connectors for third parties and suppliers: the supplier register, and
screening it against OFAC's sanctions list."""

from datetime import UTC, datetime

import pytest

from aletheia import connectors
from aletheia.model import AletheiaError

NOW = datetime(2026, 12, 1, tzinfo=UTC)

REGISTER = """\
Name,Supplies,Depends_On,Criticality,Annual_Spend,Single_Source,Alternatives,Contract_Ends,Country,Aliases
Payflow Ltd,card payment processing,checkout,high,1200000,yes,,2027-06-30,GB,
Northwind Logistics GmbH,warehousing and delivery,orders,medium,800000,no,two regional carriers,,DE,Northwind Freight
Desk Supplies Inc,office stationery,,low,20000,no,many,,US,
,,,,,,,,,
"""

SDN = (
    '36,"NORTHWIND FREIGHT CO.","-0- ","RUSSIA-EO14024","-0- ","-0- ","-0- ","-0- ",'
    '"-0- ","-0- ","-0- ","Moscow, Russia."\n'
    '37,"PAYFLOW HOLDINGS","-0- ","SDGT","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- "\n'
    '38,"DOE, John","individual","CYBER2","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- "\n'
    '39,"OTHER TRADING LLC","-0- ","IRAN","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- ","-0- "\n'
)
ALT = '39,101,"aka","DESK SUPPLIES","-0- "\n'


@pytest.fixture
def register(tmp_path):
    path = tmp_path / "suppliers.csv"
    path.write_text(REGISTER)
    return connectors.read_suppliers(str(path))


def test_the_supplier_register_is_read_and_checked(register, tmp_path):
    assert [r["name"] for r in register] == [
        "Payflow Ltd",
        "Northwind Logistics GmbH",
        "Desk Supplies Inc",
    ]
    assert register[0]["single_source"] == "yes" and register[1]["aliases"] == "Northwind Freight"
    for text, problem in (
        ("name,supplies\nAcme,\n", "needs a name and supplies"),
        ("name,supplies,criticality\nAcme,bolts,vital\n", "criticality is low"),
    ):
        bad = tmp_path / "bad.csv"
        bad.write_text(text)
        with pytest.raises(AletheiaError) as e:
            connectors.read_suppliers(str(bad))
        assert problem in e.value.message and "line 2" in e.value.message


def test_a_supplier_is_read_again_only_when_its_row_changes(register, company):
    signals = connectors.parse_suppliers(register, NOW)
    pay = signals[0]
    assert (
        pay["kind"] == "supplier"
        and pay["title"] == "Supplier: Payflow Ltd, card payment processing"
    )
    assert "Single source: yes" in pay["body"] and "Relied on by: checkout" in pay["body"]
    s = company.service
    assert s.ingest("supplier-register", company.platform, signals)["new"] == 3
    assert s.ingest("supplier-register", company.platform, signals)["new"] == 0
    # The second processor is dropped: the row changes, so it is read again.
    changed = [dict(register[0], alternatives="", contract_ends="2026-12-31"), *register[1:]]
    assert (
        s.ingest("supplier-register", company.platform, connectors.parse_suppliers(changed, NOW))[
            "new"
        ]
        == 1
    )
    # Only the critical ones, where the register is long.
    assert [x["title"] for x in connectors.parse_suppliers(register, NOW, "medium")] == [
        "Supplier: Payflow Ltd, card payment processing",
        "Supplier: Northwind Logistics GmbH, warehousing and delivery",
    ]


def test_names_match_without_their_legal_form():
    assert connectors.name_key("Northwind Freight Co.") == connectors.name_key("NORTHWIND FREIGHT")
    assert connectors.name_key("Smith & Sons Ltd") == "smith sons"
    assert connectors.name_key("The Company") == "the company"


def test_suppliers_are_screened_against_the_sanctions_list(register):
    entries = connectors.parse_sdn(SDN, ALT)
    assert {e["ent_num"] for e in entries} == {"36", "37", "38", "39"}
    assert entries[0]["type"] == "entity" and entries[0]["remarks"] == "Moscow, Russia."
    hits = connectors.screen_suppliers(entries, register, NOW)
    # Northwind trades as a listed name; Desk Supplies shares a name with an
    # alias of a listed company. Payflow Ltd is not Payflow Holdings.
    assert [h["id"] for h in hits] == ["36:northwind-logistics-gmbh", "39:desk-supplies-inc"]
    north = hits[0]
    assert north["kind"] == "sanctions" and north["url"].endswith("id=36")
    assert "Matched on: Northwind Freight" in north["body"]
    assert "RUSSIA-EO14024" in north["body"] and "not proof" in north["body"]
    person = [{"name": "John Doe", "supplies": "consulting"}]
    (match,) = connectors.screen_suppliers(entries, person, NOW)
    assert match["id"] == "38:john-doe"
    assert connectors.screen_suppliers(entries, [], NOW) == []
    assert connectors.parse_sdn("not,a,list\n") == []
