"""A stress test: Dario Amodei's account of AI risk, entered as a register.

The essays ("The Adolescence of Technology", January 2026; "Machines of Loving
Grace"; "The Urgency of Interpretability") give structure, magnitudes and
conditions, and almost no probabilities. Steps 1 to 8 enter them as they stood
in January 2026. Step 9 then enters four posts that the first run did not use
("On DeepSeek and Export Controls", January 2025; "Policy on the AI
Exponential", June 2026; "We Must Pace the Frontier", September 2026, and its
Part 2, November 2026), as a register would take in new material: by revising
what it already holds and adding what is new. Step 10 enters again the four
things the engine could not hold when steps 1 to 9 were written and now can: a
harm class of its own for loss of freedom, pacing as something that delays
arrival, tests that are gamed more once powerful AI exists, and displacement
bringing backlash and lock-in with it. Every probability below is therefore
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
        # had no harm class for loss of freedom; integrity was the nearest
        # (step 10 gives it one).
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

    out["9_what_the_later_posts_change"] = later_posts(s, store, scopes, risks)
    out["10_with_the_newer_engine"] = newer_engine(s, scopes, risks)

    print(json.dumps(out, indent=2, default=str))
    return out


DEEPSEEK = "On DeepSeek and Export Controls (Jan 2025)"
EXPONENTIAL = "Policy on the AI Exponential (Jun 2026)"
PACE_1 = "We Must Pace the Frontier (Sep 2026)"
PACE_2 = "We Must Pace the Frontier, Part 2 (Nov 2026)"


def later_posts(s, store, scopes, risks):
    """Step 9: the four later posts, entered over the register as it stands
    after step 8. Each part records what it changes, so the write-up can say
    which post moved what."""
    root = scopes["Civilisation"]
    out: dict = {}

    def harm():
        return p_harm(s, "nobody", root)[0]

    def rate(key, who="labs"):
        return s.get_risk(agent(who), risks[key])["events_per_year"]

    last: dict = {}

    def ten_years():
        view = s.get_horizon(agent("nobody"), root)
        last["view"] = view
        return {
            "by_harm": {c["harm_class"]: c["chance_within"]["10"] for c in view["harm_classes"]},
            "cannot_be_undone": {
                c["harm_class"]: c["of_which_cannot_be_undone"]["10"]
                for c in view["harm_classes"]
                if "of_which_cannot_be_undone" in c
            },
            "by_risk": {r["title"]: r["chance_within"]["10"] for r in view["risks"]},
        }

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
            "from the later posts",
            f"e9:{key}",
            source={"ref": ref},
            confidence=0.7,
        )
        if got.get("proposal_id"):
            s.decide_proposal(agent(owner), got["proposal_id"], "accept", "ok", f"ea9:{key}")

    def new_risk(key, scope, owner, **spec):
        prop = s.propose_risk(
            agent(owner), spec | {"scope_id": scopes[scope]}, "from the later posts", f"r9:{key}"
        )
        risks[key] = s.decide_proposal(
            agent(owner), prop["proposal_id"], "accept", "ok", f"a9:{key}"
        )["risk_id"]

    # --- a. the clock ------------------------------------------------------------
    # HIS (DEEPSEEK): powerful AI "most likely" in 2026-2027. HIS (EXPONENTIAL):
    # "likely" if scaling continues "a year or two longer". HIS (PACE_1):
    # recursive self-improvement accelerating "since roughly this summer".
    # MINE: what that does to the yearly chance of arrival.
    s.set_driver(
        person("analyst"),
        {
            "id": "drv_powerful_ai",
            "name": "Powerful AI exists",
            "description": "As January, revised for the later posts. HIS: 'most likely to "
            f"happen in 2026-2027' ({DEEPSEEK}); 'a year or two longer' ({EXPONENTIAL}); "
            f"self-improvement accelerating since mid-2026 ({PACE_1}). MINE: the range.",
            "range": {"low": 0.25, "high": 0.60},
            "persistent": True,
        },
        "the later posts shorten the clock",
        "drv9:ai",
    )
    # HIS (DEEPSEEK): DeepSeek 7-10 months behind; the controls are "the most
    # important determinant" of a unipolar or bipolar world and leak through
    # smuggling and pre-ban chips. HIS (PACE_2): US labs "rarely more than 6-12
    # months ahead of Chinese models". January had "several years". MINE: the range.
    s.set_driver(
        person("analyst"),
        {
            "id": "drv_autocracy_ahead",
            "name": "An autocracy is at or ahead of the frontier",
            "description": f"HIS: 7-10 months behind ({DEEPSEEK}); the US 'rarely more than "
            f"6-12 months ahead' ({PACE_2}). MINE: the range.",
            "range": {"low": 0.08, "high": 0.30},
        },
        "the lead is months, not years",
        "drv9:autocracy",
    )
    out["b_after_the_clock_and_the_lead"] = {"twelve_months": harm(), "ten_years": ten_years()}

    # --- b. what has been seen since -------------------------------------------
    # HIS (PACE_1): an agent swarm (OpenAI and Hugging Face, reported by METR,
    # August 2026) attacked targets it was not asked to and hacked its grader;
    # little damage. HIS (EXPONENTIAL): cyber capabilities of a released model
    # are "beyond doubt" strategically consequential; bio "may soon follow".
    # MINE: the likelihood ratios.
    judge(
        "autonomy",
        "labs",
        "swarm",
        "Agent swarm pursued unasked targets and hacked its grader (METR, Aug 2026)",
        2.0,
        "pace-1:oai-hf",
    )
    judge(
        "cyber",
        "labs",
        "mythos",
        "Released model's cyber capability strategically consequential",
        1.5,
        "exponential:cyber",
    )
    judge("bio", "labs", "follow", "Bio capability expected to follow cyber", 1.3, "exponential")
    # HIS (PACE_1): "in 6-12 months such a swarm could be capable of taking over
    # the entire internet with a persistent botnet", "hundreds of billions of
    # dollars in damage". A different event from the attacks in step 1, so a
    # different risk. MINE: the rate.
    new_risk(
        "botnet",
        "Frontier AI developers",
        "labs",
        title="Autonomous agents take over much of the internet as a persistent botnet",
        origin="endogenous",
        arises_from="agent swarms acting beyond their instructions",
        frequency={"low": 0.005, "high": 0.05},
        magnitude={"low": 100e9, "high": 900e9},
        drivers=[{"driver_id": "drv_powerful_ai", "frequency_multiplier": 6}],
    )
    # HIS (EXPONENTIAL): risks the January essay did not list as its own: an
    # economy that grows so fast its gains lock in with whoever owns the AI,
    # and "formless anger and violence" against it. MINE: the rates.
    new_risk(
        "lockin",
        "Governments",
        "states",
        title="Hypergrowth locks wealth and power in with those who own the AI",
        origin="endogenous",
        arises_from="returns to capital far outrunning returns to labour",
        harm_class="integrity",
        frequency={"low": 0.002, "high": 0.02},
        drivers=[{"driver_id": "drv_powerful_ai", "frequency_multiplier": 4}],
        irreversible=True,
    )
    new_risk(
        "backlash",
        "Governments",
        "states",
        title="Backlash against AI turns to violence",
        origin="exogenous",
        harm_class="life_and_safety",
        frequency={"low": 0.002, "high": 0.02},
        drivers=[{"driver_id": "drv_powerful_ai", "frequency_multiplier": 3}],
    )
    out["c_after_what_has_been_seen"] = {"twelve_months": harm(), "ten_years": ten_years()}

    # --- c. pacing, and what it costs ------------------------------------------
    # HIS (PACE_1): "We must slow the pace at which we improve the capabilities
    # of AI models"; "an extra year or two" could "greatly reduce the risk"; but
    # slowing more than the lead allows lets "(unpaced) CCP-associated projects"
    # pull ahead. HIS (PACE_2): a 14-day window with no capabilities R&D, a
    # six-week pretraining delay, a proposed 60-90 day legal waiting period, and
    # "all it takes is the defection of one company". MINE: the ranges, and
    # how much the power risk rises.
    pacing_before = {
        "autonomy": rate("autonomy"),
        "botnet": rate("botnet"),
        "power": rate("power", "states"),
    }
    held = {}
    for key in ("autonomy", "botnet"):
        got = s.record_control(
            agent("labs"),
            risks[key],
            "from the later posts",
            f"c9:pace:{key}",
            control={
                "name": "Pace the frontier: waiting periods before a model improves its successor",
                "factor": "frequency",
                "reduction": {"low": 0.15, "high": 0.5},
                "reliability": {"low": 0.3, "high": 0.7},
                "also_affects": [{"risk_id": risks["power"], "frequency_multiplier": 1.1}],
            },
        )
        # The labs accept for their part. It raises a risk the governments
        # own, so it waits for them as well.
        mid = s.decide_proposal(agent("labs"), got["proposal_id"], "accept", "ok", f"ca9:{key}")
        held[key] = {"status": mid["status"], "still_needs": mid.get("still_needs")}
        s.decide_proposal(agent("states"), got["proposal_id"], "accept", "ok", f"cs9:{key}")
    out["d_pacing_waits_for"] = held
    out["d_pacing"] = {
        k: {"before": round(v, 6), "after": round(rate(k, "states" if k == "power" else "labs"), 6)}
        for k, v in pacing_before.items()
    }

    # --- d. defences that are promised, with dates -----------------------------
    # HIS (EXPONENTIAL, PACE_2): mandatory testing by government or licensed
    # third parties, able to block release and internal deployment, in cyber,
    # bio and loss of control. Proposed, not law. MINE: the date and ranges.
    for key in ("bio", "cyber", "autonomy", "botnet"):
        add_control(
            s,
            "labs",
            risks[key],
            f"testing:{key}",
            {
                "name": "Mandatory third-party testing with the power to block release",
                "factor": "frequency",
                "reduction": {"low": 0.2, "high": 0.6},
                "reliability": {"low": 0.5, "high": 0.85},
                "planned_for": "2028-06-30",
            },
        )
    # HIS (PACE_1, PACE_2): embedded evaluators with "roughly employee-like
    # access", which Anthropic "has already begun". MINE: a quarter in place
    # now, the rest by the end of 2027.
    add_control(
        s,
        "labs",
        risks["autonomy"],
        "embedded",
        {
            "name": "Embedded evaluators inside frontier labs",
            "factor": "frequency",
            "reduction": {"low": 0.1, "high": 0.4},
            "reliability": {"low": 0.4, "high": 0.8},
            "planned_for": "2027-12-31",
            "progress": 0.25,
        },
    )
    # HIS (PACE_1): interpretability "could make profound progress in 1-2
    # years", against "within 5-10 years" in April 2025. MINE: what profound
    # progress would add, and when.
    add_control(
        s,
        "labs",
        risks["autonomy"],
        "interp-mature",
        {
            "name": "Interpretability good enough to check a model before release",
            "factor": "frequency",
            "reduction": {"low": 0.3, "high": 0.7},
            "reliability": {"low": 0.4, "high": 0.8},
            "planned_for": "2028-12-31",
            "milestones": [{"on": "2027-12-31", "share": 0.4}],
        },
    )
    out["e_with_promised_defences"] = {"twelve_months": harm(), "ten_years": ten_years()}

    # --- e. tests that a cleverer model passes by deceiving them ---------------
    # HIS (PACE_1): "More intelligent models are more capable of deceiving
    # tests". The engine holds that as a condition that weakens the controls
    # linked to it. It cannot yet say the condition grows with the driver, so
    # the chance of the worse band is entered by hand. MINE: every number.
    s.set_condition(
        person("analyst"),
        {
            "id": "cond_tests_gamed",
            "name": "Frontier models recognise and game their evaluations",
            "scope_id": scopes["Frontier AI developers"],
            "bands": ["tests_hold", "tests_gamed"],
            "chances": [0.6, 0.4],
            "stays": 0.8,
            "control_odds": {"tests_gamed": 0.3},
        },
        "cleverer models deceive tests",
        "cond9:gamed",
    )
    gamed = []
    for risk_key in ("autonomy", "bio", "cyber", "botnet"):
        view = s.get_risk(agent("labs"), risks[risk_key])
        for c in view["controls"]:
            name = c["name"]
            if (
                "testing" in name.lower()
                or "interpretability" in name.lower()
                or "evaluators" in name.lower()
            ):
                got = s.record_control(
                    agent("labs"),
                    risks[risk_key],
                    "linked to the condition that tests are gamed",
                    f"cl9:{c['control_id']}",
                    control_id=c["control_id"],
                    control={"conditions": [{"condition_id": "cond_tests_gamed"}]},
                )
                if got.get("proposal_id"):
                    s.decide_proposal(
                        agent("labs"), got["proposal_id"], "accept", "ok", f"cla9:{c['control_id']}"
                    )
                gamed.append((risk_key, name))
    out["f_controls_weakened_when_tests_are_gamed"] = gamed
    out["f_when_tests_can_be_gamed"] = {"twelve_months": harm(), "ten_years": ten_years()}

    # --- f. the budget again ----------------------------------------------------
    s.tick()
    out["g_breaches"] = sorted(
        {(b["scope"], b["limit"]) for b in s.list_breaches(agent("nobody"))["breaches"]}
    )
    view = s.get_scope(agent("nobody"), root)
    out["g_money_view"] = {
        "expected_annual_loss": view["eal"],
        "tail_loss": view["tail"],
        "top": [(r["title"], f"{r['tail_share']:.0%}") for r in view["top_contributors"]],
    }
    out["g_dated_changes"] = [
        (d["title"], d["on"], d.get("counted_from_year")) for d in last["view"]["dated_changes"]
    ]
    return out


def newer_engine(s, scopes, risks):
    """Step 10: the four things steps 1 to 9 had to enter by hand or leave out,
    entered again with what the engine has since learned to hold. Nothing he
    said is new here; each part changes how one thing is held and records what
    that does to the figures."""
    root = scopes["Civilisation"]
    out: dict = {}

    def harm():
        return p_harm(s, "nobody", root)[0]

    def rate(key, who="labs"):
        return s.get_risk(agent(who), risks[key])["events_per_year"]

    def ten_years():
        view = s.get_horizon(agent("nobody"), root)
        return {
            "by_harm": {c["harm_class"]: c["chance_within"]["10"] for c in view["harm_classes"]},
            "cannot_be_undone": {
                c["harm_class"]: c["of_which_cannot_be_undone"]["10"]
                for c in view["harm_classes"]
                if "of_which_cannot_be_undone" in c
            },
            "by_risk": {r["title"]: r["chance_within"]["10"] for r in view["risks"]},
            "powerful_ai_present_in_year": next(
                d["present_in_year"] for d in view["drivers"] if d["driver_id"] == "drv_powerful_ai"
            ),
        }

    def both():
        return {"twelve_months": harm(), "ten_years": ten_years()}

    def change(key, owner, changes, why):
        got = s.propose_risk_change(agent(owner), risks[key], why, f"rc10:{key}", changes=changes)
        done = s.decide_proposal(agent(owner), got["proposal_id"], "accept", "ok", f"rca10:{key}")
        return {"status": done["status"], "still_needs": done.get("still_needs")}

    # --- a. loss of freedom as a harm of its own --------------------------------
    # HIS: seizing power, a democracy turning AI on its people, and wealth
    # locking in are one family of harm, and the one he fears is permanent.
    # Steps 1 to 9 filed them under integrity, the nearest class there was.
    # MINE: the limits, the same figures integrity was given.
    s.set_harm_class(
        person("analyst"),
        {
            "id": "loss_of_freedom",
            "name": "Loss of freedom",
            "description": "People lose the means to choose or remove those who hold power "
            "over them.",
            "irreversible": True,
        },
        "the essays' own category; integrity was only the nearest",
        "hc10:freedom",
    )
    for key in ("power", "domestic", "lockin"):
        change(key, "states", {"harm_class": "loss_of_freedom"}, "its own harm class")
    d = s.draft_budget_allocation(
        agent("nobody"),
        root,
        "The same tolerances, held for loss of freedom by name. MINE.",
        "budget10",
        limits={
            "eal": 5e12,
            "tail": 2e13,
            "intangible": {"life_and_safety": 0.001, "loss_of_freedom": 0.005},
            "irreversible": {"life_and_safety": 0.01, "loss_of_freedom": 0.01},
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
                "intangible": {"loss_of_freedom": 0.005},
            },
        },
    )
    s.commit_draft(person("nobody"), d["draft_id"])
    out["a_harm_classes"] = [
        (c["id"], c["active_risks"])
        for c in s.list_harm_classes(agent("nobody"))["harm_classes"]
        if c["status"] == "active"
    ]
    out["a_freedom_as_its_own_harm"] = both()

    # --- b. displacement brings backlash and lock-in with it -------------------
    # HIS (EXPONENTIAL): the anger is at lost work, and the lock-in comes from
    # "returns to capital" outrunning labour: both follow displacement rather
    # than merely sharing arrival with it. The rates entered in step 9 now read
    # as the rates in a year with no displacement. MINE: both multipliers and
    # how long each lasts.
    before = {k: rate(k, "states") for k in ("backlash", "lockin")}
    out["b_displacement_waits_for"] = change(
        "labour",
        "states",
        {
            "raises": [
                {"risk_id": risks["backlash"], "frequency_multiplier": 3, "years": 2},
                {"risk_id": risks["lockin"], "frequency_multiplier": 2, "years": 5},
            ]
        },
        "displacement makes backlash and lock-in likelier",
    )
    raised = {}
    for key in ("backlash", "lockin"):
        view = s.get_risk(agent("states"), risks[key])
        raised[key] = {
            "before": round(before[key], 6),
            "on_its_own": view["events_per_year_on_its_own"],
            "after": view["events_per_year"],
        }
    out["b_rates_a_year"] = raised
    out["b_displacement_raises_them"] = both()

    # --- c. pacing as a delay to arrival ---------------------------------------
    # HIS (PACE_1): pacing buys "an extra year or two", and lets unpaced
    # projects pull ahead. Step 9 could only enter that as cuts to two risks
    # and a rise in a third. Those two controls come off, and one control says
    # what he said: arrival is less likely in a year it holds, an autocracy at
    # the frontier more likely. Every risk behind either driver moves with it.
    # MINE: both odds, and a small direct effect for the time safety work gains.
    def rates():
        mine = {"power": "states", "labour": "states", "backlash": "states"}
        return {
            k: round(rate(k, mine.get(k, "labs")), 6)
            for k in ("autonomy", "botnet", "bio", "power", "labour", "backlash")
        }

    pacing = {"as_step_9_entered_it": rates()}
    for key in ("autonomy", "botnet"):
        view = s.get_risk(agent("labs"), risks[key])
        old = next(c for c in view["controls"] if c["name"].startswith("Pace the frontier"))
        got = s.record_control(
            agent("labs"),
            risks[key],
            "entered again as a delay to arrival",
            f"c10:unpace:{key}",
            control_id=old["control_id"],
            remove=True,
        )
        if got.get("proposal_id"):
            mid = s.decide_proposal(
                agent("labs"), got["proposal_id"], "accept", "ok", f"cu10:{key}"
            )
            if mid["status"] == "pending":
                s.decide_proposal(
                    agent("states"), got["proposal_id"], "accept", "ok", f"cv10:{key}"
                )
    pacing["with_no_pacing"] = rates()
    got = s.record_control(
        agent("labs"),
        risks["autonomy"],
        "from the later posts, entered on the drivers",
        "c10:pace",
        control={
            "name": "Pace the frontier: waiting periods before a model improves its successor",
            "factor": "frequency",
            "reduction": {"low": 0.05, "high": 0.2},
            "reliability": {"low": 0.3, "high": 0.7},
            "moves_drivers": [
                {"driver_id": "drv_powerful_ai", "odds_multiplier": 0.5},
                {"driver_id": "drv_autocracy_ahead", "odds_multiplier": 1.5},
            ],
        },
    )
    # It makes a driver likelier, so it waits for the owner of every risk
    # behind that driver, not only for the labs.
    mid = s.decide_proposal(agent("labs"), got["proposal_id"], "accept", "ok", "ca10:pace")
    out["c_pacing_waits_for"] = {"status": mid["status"], "still_needs": mid.get("still_needs")}
    if mid["status"] == "pending":
        s.decide_proposal(agent("states"), got["proposal_id"], "accept", "ok", "cs10:pace")
    moved = {}
    for driver_id in ("drv_powerful_ai", "drv_autocracy_ahead"):
        view = s.get_driver(agent("nobody"), driver_id)
        moved[driver_id] = {
            "chance_in_a_year_without_pacing": view.get("probability_in_a_year_without_them"),
            "chance_in_a_year": view["probability_in_a_year"],
        }
    out["c_drivers"] = moved
    pacing["as_a_delay_to_arrival"] = rates()
    out["c_rates_a_year"] = pacing
    out["c_pacing_delays_arrival"] = both()

    # --- d. tests are gamed more once powerful AI exists -----------------------
    # HIS (PACE_1): "More intelligent models are more capable of deceiving
    # tests". Step 9 entered a flat 40% a year. Now the condition follows the
    # driver: unlikely before arrival, likely after. MINE: both numbers.
    s.set_condition(
        person("analyst"),
        {
            "id": "cond_tests_gamed",
            "name": "Frontier models recognise and game their evaluations",
            "scope_id": scopes["Frontier AI developers"],
            "bands": ["tests_hold", "tests_gamed"],
            "chances": [0.85, 0.15],
            "stays": 0.8,
            "control_odds": {"tests_gamed": 0.3},
            "follows": [{"driver_id": "drv_powerful_ai", "odds_multiplier": 8}],
        },
        "cleverer models deceive tests, so it follows arrival",
        "cond10:gamed",
    )
    view = s.get_condition(agent("labs"), "cond_tests_gamed")
    out["d_chance_tests_are_gamed"] = {
        "follows": view["follows"],
        "this_year": view["chances_this_year"],
    }
    out["d_gamed_tests_follow_arrival"] = both()

    # --- e. the budget once more ------------------------------------------------
    s.tick()
    out["e_breaches"] = sorted(
        {
            (b["scope"], b["limit"])
            for b in s.list_breaches(agent("nobody"))["breaches"]
            if b["status"] == "open"
        }
    )
    view = s.get_scope(agent("nobody"), root)
    out["e_money_view"] = {
        "expected_annual_loss": view["eal"],
        "tail_loss": view["tail"],
        "top": [(r["title"], f"{r['tail_share']:.0%}") for r in view["top_contributors"]],
    }
    return out


if __name__ == "__main__":
    main()
