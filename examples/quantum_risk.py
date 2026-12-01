"""A second stress test: quantum computers and a company's cryptography.

Unlike the AI test, this one is a company's own risk, so it sits where the
engine was designed to sit. What is unusual is the shape in time: nothing
happens until a machine exists that can break today's public-key cryptography
(a "CRQC"), the data it would expose is being collected now, and the defence
is a migration that takes years and has regulatory dates attached.

Figures marked SURVEY or GOOGLE, and the NIST and 2029 dates, come from published sources as reported
by secondary coverage (see docs/quantum-risk-test.md); they were not checked
against the primary documents. Everything marked MINE is this file's.

Run it:  uv run python examples/quantum_risk.py"""

from __future__ import annotations

import json

from aletheia.service import Service
from aletheia.store import MemoryStore
from examples.ai_risk import Clock, add_control, agent, person

CRQC = "drv_crqc"


def build():
    store = MemoryStore(Clock())
    s = Service(store)
    root = s.bootstrap(person("ceo"), "Acme", "ceo", {"trials": 20000})["scope_id"]
    s.grant_role(person("ceo"), "rita", "risk_function")
    scopes = {"Acme": root}
    for name, owner in (("Platform", "pat"), ("Data", "dee")):
        d = s.draft_scope_change(
            agent("ceo"), "add", "setup", name, parent_id=root, name=name, owner=owner
        )
        scopes[name] = s.commit_draft(person("ceo"), d["draft_id"])["scopes"][0]["id"]

    # SURVEY (Global Risk Institute, 2025 edition): experts put a CRQC within
    # 10 years at 28% to 49%. Once such a machine exists it goes on existing,
    # so the driver is persistent, and the survey's 10-year midpoint is entered
    # as published. MINE: the next 12 months (0.1% to 1%) and the 5-year point
    # (8%), chosen to be far lower than a constant yearly chance would give.
    s.set_driver(
        person("rita"),
        {
            "id": CRQC,
            "name": "A quantum computer that breaks RSA and elliptic curves exists",
            "range": {"low": 0.001, "high": 0.01},
            "persistent": True,
            "arrives_within": {"5": 0.08, "10": 0.385},
        },
        "expert survey",
        "crqc",
    )

    def risk(key, scope, owner, **spec):
        prop = s.propose_risk(agent(owner), spec | {"scope_id": scopes[scope]}, "setup", f"r:{key}")
        return s.decide_proposal(agent(owner), prop["proposal_id"], "accept", "ok", f"a:{key}")[
            "risk_id"
        ]

    # These cannot happen without the machine, so each is linked as requiring
    # it and its frequency is its rate in a year when the machine exists.
    # MINE: all the rates below.
    only_with = [{"driver_id": CRQC, "requires": True}]
    risks = {
        # Traffic recorded today is read once the machine exists.
        "harvest": risk(
            "harvest",
            "Data",
            "dee",
            title="Recorded traffic is decrypted: long-lived customer data exposed",
            origin="exogenous",
            frequency={"low": 0.1, "high": 0.6},
            magnitude={"low": 5e6, "high": 300e6},
            drivers=only_with,
            # MINE: what is in the traffic stays worth reading for seven years.
            exposure_lasts_years=7,
            # MINE: what it costs the customers whose data it is.
            loss_to_others={"low": 20e6, "high": 2e9},
        ),
        # Signatures can be forged: software updates, certificates, firmware.
        "forgery": risk(
            "forgery",
            "Platform",
            "pat",
            title="Forged signatures: code signing and certificates can no longer be trusted",
            origin="exogenous",
            harm_class="integrity",
            frequency={"low": 0.2, "high": 1.0},
            drivers=only_with,
        ),
        # NIST disallows quantum-vulnerable public-key algorithms after 2035,
        # but the dates organisations now hold themselves and their suppliers
        # to are earlier: Google and Cloudflare have both set 2029. So the
        # deadline that bites is the end of 2029. A date, not a chance.
        # MINE: the rate.
        "deadline": risk(
            "deadline",
            "Platform",
            "pat",
            title="Still on old cryptography after the 2029 deadline",
            origin="endogenous",
            arises_from="the pace of our own migration",
            harm_class="licence_to_operate",
            # If we are still on them then, trouble most years. It cannot
            # happen before the date.
            frequency={"low": 0.3, "high": 0.9},
            starts_on="2030-01-01",
        ),
        # The ordinary one: the migration breaks something.
        "migration": risk(
            "migration",
            "Platform",
            "pat",
            title="Outage caused by the cryptography migration itself",
            origin="endogenous",
            arises_from="changing key exchange and certificates across every service",
            frequency={"low": 0.3, "high": 3},
            magnitude={"low": 50e3, "high": 2e6},
        ),
    }
    return s, store, scopes, risks


def main():
    s, store, scopes, risks = build()
    root = scopes["Acme"]
    out: dict = {}

    def horizon(label):
        view = s.get_horizon(agent("ceo"), root)
        harvest = next(r for r in view["priced_risks"] if r["risk_id"] == risks["harvest"])
        out[label] = {
            "crqc_exists_in_year": view["drivers"][0]["present_in_year"],
            "by_harm": {c["harm_class"]: c["chance_within"] for c in view["harm_classes"]},
            "harvested_traffic_read_within": harvest["chance_of_a_loss_within"],
            "expected_loss_in_year": view["money"]["expected_loss_in_year"],
            "tail_loss_in_year": view["money"]["tail_loss_in_year"],
        }
        return view

    money = s.get_scope(agent("ceo"), root)
    out["1_twelve_months"] = {
        "expected_annual_loss": money["eal"],
        "tail_loss": money["tail"],
        "share_of_tail": {r["title"][:40]: r["tail_share"] for r in money["top_contributors"]},
        "intangible": money["intangible"],
        "loss_to_others": {k: money["loss_to_others"][k] for k in ("eal", "tail")},
    }
    horizon("2_horizon_no_migration")

    # GOOGLE (March 2026): the estimate of what it takes to break 256-bit
    # elliptic curves fell about twenty-fold, to under 500,000 physical qubits.
    # MINE: reading that as twice as likely if arrival is sooner than believed.
    median = s.get_driver(agent("rita"), CRQC)["chain"][-1]["summary"]["p50"]
    got = s.submit_driver_evidence(
        agent("rita"),
        CRQC,
        "judged",
        "Resource estimate for breaking 256-bit elliptic curves cut about twenty-fold",
        "published estimate",
        "google-2026",
        likelihood_ratio=2.0,
        threshold=median,
        reasoning="A cheaper attack brings the date forward.",
        source={"ref": "google-ecc-2026"},
        confidence=0.7,
    )
    if got.get("proposal_id"):
        s.decide_proposal(agent("rita"), got["proposal_id"], "accept", "ok", "google-ok")
    horizon("3_horizon_after_the_resource_estimate")

    # The defence is a plan with dates. MINE: the ranges and the dates.
    def plan(owner, risk, key, name, planned_for, **more):
        return add_control(
            s,
            owner,
            risks[risk],
            key,
            {
                "name": name,
                "factor": "frequency",
                "reduction": {"low": 0.9, "high": 0.99},
                "reliability": {"low": 0.7, "high": 0.95},
                "planned_for": planned_for,
            }
            | more,
        )

    migration = plan(
        "pat", "forgery", "pq-signatures", "Post-quantum signatures everywhere", "2029-06-30"
    )
    # New key exchange protects new traffic. What was recorded before it stays
    # readable for as long as it matters.
    plan(
        "dee",
        "harvest",
        "pq-kex",
        "Post-quantum key exchange on customer traffic",
        "2027-12-31",
        from_now_on=True,
    )
    # Planned with a quarter in hand before the deadline.
    plan("pat", "deadline", "retire", "Old algorithms retired", "2029-09-30")
    out["4_twelve_months_with_the_plan"] = s.get_scope(agent("ceo"), root)["intangible"]
    horizon("4_horizon_with_migration_as_planned")

    # An inventory scan finds 14 of 40 signing keys already migrated: the plan
    # is 35% done, and that part counts today. MINE: the scan.
    got = s.record_control(
        agent("pat"),
        risks["forgery"],
        "Inventory scan: 14 of 40 signing keys migrated",
        "scan",
        control_id=migration,
        control={"progress": 0.35},
    )
    s.decide_proposal(agent("pat"), got["proposal_id"], "accept", "ok", "scan-ok")
    out["5_twelve_months_after_the_inventory_scan"] = s.get_scope(agent("ceo"), root)["intangible"]
    horizon("5_horizon_after_the_inventory_scan")

    out["dated_changes"] = [
        (d["title"], d["on"], d.get("counted_from_year"))
        for d in s.get_horizon(agent("ceo"), root)["dated_changes"]
    ]
    d = s.draft_budget_allocation(
        agent("ceo"),
        root,
        "MINE",
        "budget",
        limits={
            "eal": 20e6,
            "tail": 100e6,
            "intangible": {"integrity": 0.005, "licence_to_operate": 0.03},
        },
    )
    s.commit_draft(person("ceo"), d["draft_id"])
    view = s.get_horizon(agent("ceo"), root)
    scope = s.get_scope(agent("ceo"), root)
    out["6_against_limits"] = {
        "state_this_year": {k: v["state"] for k, v in scope["limits"].items()},
        "over_what_the_limit_allows": {
            c["harm_class"]: c["over_what_the_limit_allows"] for c in view["harm_classes"]
        },
        "money_over_the_yearly_limit": view["money"]["over_the_yearly_limit"],
    }
    print(json.dumps(out, indent=2, default=str))
    return out


if __name__ == "__main__":
    main()
