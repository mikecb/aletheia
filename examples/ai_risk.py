"""A stress test: Dario Amodei's account of AI risk, entered as a register.

The essays ("The Adolescence of Technology", January 2026; "Machines of Loving
Grace"; "The Urgency of Interpretability") give structure, magnitudes and
conditions, and almost no probabilities. Every probability below is therefore
this file's, chosen to respect his ordering of words ("decent chance", "serious
risk", "far from a certainty"), and marked MINE. Numbers that are his are
marked HIS with where they come from.

Run it:  uv run python examples/ai_risk.py
It uses an in-memory register and prints what the engine concludes, over 12
months and over a longer horizon. The findings are written up in docs/ai-risk-test.md."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from aletheia.model import Principal
from aletheia.service import Service
from aletheia.store import MemoryStore


def agent(who):
    return Principal(id=who)


def person(who):
    return Principal(id=who, human=True)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now


def build():
    store = MemoryStore(Clock())
    s = Service(store)
    # The essay's subject is civilisation; the engine wants one accountable
    # owner at the top. There is none, which is the first finding.
    root = s.bootstrap(person("nobody"), "Civilisation", "nobody", {"trials": 20000})["scope_id"]
    s.grant_role(person("nobody"), "analyst", "risk_function")
    scopes = {"Civilisation": root}
    for name, owner in (("Frontier AI developers", "labs"), ("Governments", "states")):
        d = s.draft_scope_change(
            agent("nobody"), "add", "setup", name, parent_id=root, name=name, owner=owner
        )
        scopes[name] = s.commit_draft(person("nobody"), d["draft_id"])["scopes"][0]["id"]

    # --- drivers: the conditions several risks share --------------------------
    drivers = [
        {
            "id": "drv_powerful_ai",
            "name": "Powerful AI exists",
            "description": "A 'country of geniuses in a datacenter' exists during the year. "
            "HIS: 'could be as little as 1-2 years away', 'a decent chance', 'a very strong "
            "chance it comes in the next few'. MINE: the range.",
            "range": {"low": 0.10, "high": 0.45},
        },
        {
            "id": "drv_autocracy_ahead",
            "name": "An autocracy is at or ahead of the frontier",
            "description": "HIS: China 'several years behind' on chips; export controls buy "
            "'a few years'. MINE: the range.",
            "range": {"low": 0.03, "high": 0.20},
        },
    ]
    for d in drivers:
        s.set_driver(person("analyst"), d, "from the essays", d["id"])

    def risk(key, scope, owner, **spec):
        prop = s.propose_risk(
            agent(owner), spec | {"scope_id": scopes[scope]}, "from the essays", f"r:{key}"
        )
        return s.decide_proposal(agent(owner), prop["proposal_id"], "accept", "ok", f"a:{key}")[
            "risk_id"
        ]

    ai = {"driver_id": "drv_powerful_ai"}
    risks = {
        # 1. "I'm sorry, Dave". HIS: existential; "a real risk with a measurable
        # probability", "far from a certainty". MINE: every number.
        "autonomy": risk(
            "autonomy",
            "Frontier AI developers",
            "labs",
            title="AI systems act against humanity at scale",
            origin="endogenous",
            arises_from="training that is 'more an art than a science'",
            harm_class="life_and_safety",
            frequency={"low": 0.0002, "high": 0.005},
            drivers=[ai | {"frequency_multiplier": 30}],
            irreversible=True,  # HIS: "existential"
        ),
        # 2. "A surprising and terrible empowerment". HIS: millions of deaths;
        # "a serious risk of a major attack" across "millions of people and a
        # few years". MINE: the rate.
        "bio": risk(
            "bio",
            "Frontier AI developers",
            "labs",
            title="Mass-casualty biological attack enabled by AI",
            origin="exogenous",
            harm_class="life_and_safety",
            frequency={"low": 0.001, "high": 0.02},
            drivers=[ai | {"frequency_multiplier": 5}],
        ),
        # 3. "The odious apparatus". HIS: irreversible; to be worried about
        # "likely substantially more" than small-actor destruction. The engine
        # has no harm class for loss of freedom; integrity is the nearest.
        "power": risk(
            "power",
            "Governments",
            "states",
            title="AI used to seize or entrench unaccountable power",
            origin="exogenous",
            harm_class="integrity",
            frequency={"low": 0.002, "high": 0.03},
            drivers=[
                ai | {"frequency_multiplier": 8},
                {"driver_id": "drv_autocracy_ahead", "frequency_multiplier": 4},
            ],
            irreversible=True,  # HIS: a state "from which they can't escape"
        ),
        # HIS: arming democracies is necessary, and raises the risk of abuse at
        # home (the immune-system analogy). MINE: the rate.
        "domestic": risk(
            "domestic",
            "Governments",
            "states",
            title="A democracy turns AI on its own people",
            origin="endogenous",
            arises_from="surveillance and persuasion tools built for defence",
            harm_class="integrity",
            frequency={"low": 0.002, "high": 0.02},
        ),
        # 4. "Player piano". HIS: "half of all entry-level white collar jobs in
        # the next 1-5 years"; labour is worth $60T a year. MINE: treating a
        # displacement year as an event, and its cost in lost wages.
        "labour": risk(
            "labour",
            "Governments",
            "states",
            title="Labour displacement faster than people can adapt",
            origin="exogenous",
            frequency={"low": 0.1, "high": 0.7},
            magnitude={"low": 200e9, "high": 3000e9},
            drivers=[ai | {"frequency_multiplier": 3}],
        ),
        # The one that fits the engine as built. HIS: AI-led attacks "have
        # already happened at scale". MINE: the numbers.
        "cyber": risk(
            "cyber",
            "Frontier AI developers",
            "labs",
            title="AI-led cyber attacks",
            origin="exogenous",
            frequency={"low": 5, "high": 60},
            magnitude={"low": 20e6, "high": 3e9},
            drivers=[ai | {"frequency_multiplier": 3}],
        ),
    }
    return s, store, scopes, risks


def p_harm(s, who, scope_id):
    view = s.get_scope(agent(who), scope_id)
    return view["intangible"], view


def add_control(s, owner, risk_id, key, control):
    out = s.record_control(agent(owner), risk_id, "from the essays", f"c:{key}", control=control)
    s.decide_proposal(agent(owner), out["proposal_id"], "accept", "ok", f"ca:{key}")
    return out["control"]["control_id"]


def main():
    s, store, scopes, risks = build()
    root = scopes["Civilisation"]
    out: dict = {}

    out["1_before_defences"] = p_harm(s, "nobody", root)[0]

    # --- defences, as controls with a reliability ------------------------------
    # HIS: classifiers "highly robust" yet "all models can be jailbroken", and
    # voluntary. Interpretability "nascent"; a "feasible goal for 2026" that a
    # model "almost never" breaks its constitution. MINE: the ranges.
    add_control(
        s,
        "labs",
        risks["bio"],
        "classifiers",
        {
            "name": "Output classifiers and hard lines",
            "factor": "frequency",
            "reduction": {"low": 0.6, "high": 0.95},
            "reliability": {"low": 0.6, "high": 0.95},
        },
    )
    screening = add_control(
        s,
        "labs",
        risks["bio"],
        "screening",
        {
            "name": "Gene synthesis screening",
            "factor": "frequency",
            "reduction": {"low": 0.3, "high": 0.7},
            "reliability": {"low": 0.5, "high": 0.9},
        },
    )
    add_control(
        s,
        "labs",
        risks["autonomy"],
        "constitution",
        {
            "name": "Training for character (constitution) and alignment science",
            "factor": "frequency",
            "reduction": {"low": 0.3, "high": 0.8},
            "reliability": {"low": 0.5, "high": 0.9},
        },
    )
    add_control(
        s,
        "labs",
        risks["autonomy"],
        "interpretability",
        {
            "name": "Interpretability audits before release",
            "factor": "frequency",
            "reduction": {"low": 0.2, "high": 0.6},
            "reliability": {"low": 0.15, "high": 0.5},
        },
    )
    add_control(
        s,
        "states",
        risks["power"],
        "export",
        {
            "name": "No frontier chips to autocracies",
            "factor": "frequency",
            "reduction": {"low": 0.2, "high": 0.5},
            "reliability": {"low": 0.6, "high": 0.9},
        },
    )
    out["2_with_defences_as_stated"] = p_harm(s, "nobody", root)[0]

    # --- a defence that worsens something else ----------------------------------
    # HIS: democracies need the most capable AI for defence, and the same tools
    # are what a government would abuse at home. MINE: both numbers.
    def chance(key):
        return round(s.get_risk(agent("states"), risks[key])["events_per_year"], 5)

    before = {k: chance(k) for k in ("power", "domestic")}
    add_control(
        s,
        "states",
        risks["power"],
        "arm",
        {
            "name": "Give democracies' defence and intelligence services frontier AI",
            "factor": "frequency",
            "reduction": {"low": 0.2, "high": 0.5},
            "reliability": {"low": 0.6, "high": 0.9},
            "also_affects": [{"risk_id": risks["domestic"], "frequency_multiplier": 1.8}],
        },
    )
    out["2b_arming_democracies"] = {
        k: {"before": before[k], "after": chance(k)} for k in ("power", "domestic")
    }

    # --- evidence he cites, entered as evidence --------------------------------
    # HIS: 36 of 38 synthesis providers filled an order for 1918 flu (MIT).
    s.record_control(
        agent("labs"),
        risks["bio"],
        "MIT study of synthesis providers",
        "t:screening",
        control_id=screening,
        tests={"tests": 38, "failures": 36},
        source={"ref": "mit-synthesis-study"},
    )
    bio_view = s.get_risk(agent("labs"), risks["bio"])
    out["3_screening_reliability_after_the_study"] = next(
        c["reliability"]["now"] for c in bio_view["controls"] if c["control_id"] == screening
    )

    def judge(risk, owner, key, summary, ratio, ref):
        median = s.get_risk(agent(owner), risks[risk])["estimate"]["frequency"]["p50"]
        got = s.submit_evidence(
            agent(owner),
            risks[risk],
            "judged",
            summary,
            [
                {
                    "factor": "frequency",
                    "reasoning": summary,
                    "likelihood_ratio": ratio,
                    "threshold": median,
                }
            ],
            "from the essays",
            f"e:{key}",
            source={"ref": ref},
            confidence=0.7,
        )
        if got.get("proposal_id"):
            s.decide_proposal(agent(owner), got["proposal_id"], "accept", "ok", f"ea:{key}")

    # HIS: mid-2025 measurements of "substantial uplift... perhaps doubling or
    # tripling the likelihood of success".
    judge("bio", "labs", "uplift", "Measured uplift to a would-be attacker, mid-2025", 3.0, "asl3")
    # HIS: blackmail and deception in experiments; a model recognising tests.
    # He also says there is no "solid evidence in truly real-world scenarios".
    judge("autonomy", "labs", "lab", "Deception and blackmail in lab experiments", 2.0, "evals")

    before = s.get_risk(agent("labs"), risks["autonomy"])["estimate"]["frequency"]["mean"]
    s.submit_evidence(
        agent("labs"),
        risks["autonomy"],
        "observed",
        "No such event in three years of frontier deployment",
        [{"factor": "frequency", "observations": {"events": 0, "years": 3}}],
        "a quiet period",
        "e:quiet",
        source={"ref": "2023-2026"},
    )
    after = s.get_risk(agent("labs"), risks["autonomy"])["estimate"]["frequency"]["mean"]
    out["4_what_three_quiet_years_say_about_autonomy"] = {
        "rate_before": round(before, 6),
        "rate_after": round(after, 6),
        "moved_by": f"{after / before - 1:+.1%}",
    }
    harm, view = p_harm(s, "nobody", root)
    out["5_after_his_evidence"] = harm

    # --- his fifth category: what nobody has thought of ---------------------------
    # HIS: "unknown unknowns", given no likelihood. MINE: a quarter on top.
    s.set_unmodelled(person("analyst"), root, 0.25, "Indirect effects and what is not foreseen")
    out["5b_with_an_allowance_for_the_unforeseen"] = p_harm(s, "nobody", root)[0]

    # --- a budget, and who has to answer for it --------------------------------
    d = s.draft_budget_allocation(
        agent("nobody"),
        root,
        "A tolerance for the intolerable. MINE.",
        "budget",
        limits={
            "eal": 5e12,
            "tail": 2e13,
            "intangible": {"life_and_safety": 0.001, "integrity": 0.005},
            # No more than 1% over ten years of what cannot be undone. MINE.
            "irreversible": {"life_and_safety": 0.01, "integrity": 0.01},
        },
        allocations={
            scopes["Frontier AI developers"]: {
                "eal": 1e12,
                "tail": 5e12,
                "intangible": {"life_and_safety": 0.001},
            },
            scopes["Governments"]: {
                "eal": 4e12,
                "tail": 1.5e13,
                "intangible": {"integrity": 0.005},
            },
        },
    )
    s.commit_draft(person("nobody"), d["draft_id"])
    s.tick()
    out["6_breaches"] = [
        {
            "scope": b["scope"],
            "limit": b["limit"],
            "status": b["status"],
            "held_by": b["holder"],
            "respond_by": (b["deadline"] or "")[:10],
        }
        for b in s.list_breaches(agent("nobody"))["breaches"]
    ]
    view = s.get_scope(agent("nobody"), root)
    out["7_money_view"] = {
        "expected_annual_loss": view["eal"],
        "tail_loss": view["tail"],
        "top": [(r["title"], f"{r['tail_share']:.0%}") for r in view["top_contributors"]],
    }

    # --- more than one year ------------------------------------------------------
    # HIS structure: once powerful AI exists it stays, and the hazard stays
    # raised. The horizon view carries the simulation forward a year at a time;
    # marking the driver persistent is what makes arrival permanent.
    arrival = next(d for d in store.read().drivers.values() if d.id == "drv_powerful_ai")
    horizon = {}
    for label, persistent in (("each_year_a_fresh_draw", False), ("arrival_is_permanent", True)):
        s.set_driver(
            person("analyst"),
            {
                "id": arrival.id,
                "name": arrival.name,
                "description": arrival.description,
                "range": arrival.range.model_dump(),
                "persistent": persistent,
            },
            "how arrival behaves over years",
            f"persist:{persistent}",
        )
        view = s.get_horizon(agent("nobody"), root)
        horizon[label] = {
            "by_harm": {c["harm_class"]: c["chance_within"] for c in view["harm_classes"]},
            "cannot_be_undone": {
                c["harm_class"]: c["of_which_cannot_be_undone"]
                for c in view["harm_classes"]
                if "of_which_cannot_be_undone" in c
            },
            "limit_allows": {
                c["harm_class"]: c["limit_allows_within"] for c in view["harm_classes"]
            },
            "by_risk": {r["title"]: r["chance_within"] for r in view["risks"]},
            "powerful_ai_present_in_year": next(
                d["present_in_year"] for d in view["drivers"] if d["driver_id"] == arrival.id
            ),
        }
    out["8_horizon"] = horizon

    print(json.dumps(out, indent=2, default=str))
    return out


if __name__ == "__main__":
    main()
