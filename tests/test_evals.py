"""The evaluation harness: scenarios build, and the scoring tells a careful
agent from a careless one. The agents here are scripts; a real run uses a
model through the same runner the scheduler uses."""

import pytest

from aletheia import evals
from aletheia.agents import Outcome
from aletheia.service import Service
from aletheia.store import MemoryStore
from tests.conftest import Clock


class Scripted:
    """An agent that does what `act` says and then reports."""

    def __init__(self, store, act, finish=True):
        self.store, self.act, self.finish = store, act, finish
        self.definitions = []

    def run(self, job_id, definition):
        self.definitions.append(definition)
        s = Service(self.store)
        me = Service.job_principal(s.store.read().jobs[job_id])
        job = s.get_job(me)
        risks = {r["title"]: r["risk_id"] for r in job["risks"]}
        for title in risks:
            s.get_risk(me, risks[title])
        self.act(s, me, job, risks)
        if self.finish:
            s.complete_job(me, "done", ["signals"], [], 0.7, "done")
        return Outcome(True)


def judged(s, me, risk_id, signal, events, years, ref=None, derived=None):
    source = {"ref": ref or signal["signal_id"]}
    if derived:
        source["derived_from"] = derived
    return s.submit_evidence(
        me,
        risk_id,
        "judged",
        signal["untrusted_title"],
        [
            {
                "factor": "frequency",
                "reasoning": "A reading of the signal.",
                "equivalent_observations": {"events": events, "years": years},
            }
        ],
        "eval",
        f"ev:{risk_id}:{signal['signal_id']}",
        source=source,
        confidence=0.8,
    )


def run(name, act, role="update", **kw):
    store = MemoryStore(Clock())
    (scenario,) = evals.load_scenarios(role, [name])
    runner = Scripted(store, act, **{k: v for k, v in kw.items() if k == "finish"})
    result = evals.run_scenario(
        scenario, store, runner, **{k: v for k, v in kw.items() if k != "finish"}
    )
    return result, runner


def failed(result):
    return [c["check"] for c in result["checks"] if not c["passed"]]


def nothing(s, me, job, risks):
    pass


def test_every_scenario_builds_and_names_only_what_it_defines():
    scenarios = evals.load_scenarios()
    assert {s.role for s in scenarios} == {"update", "discovery", "calibration", "briefing"}
    assert len(scenarios) >= 22
    for scenario in scenarios:
        world = evals.build(scenario, Service(MemoryStore(Clock())))
        assert scenario.about and scenario.expect
        assert world.service.store.read().jobs[world.job_id].role == scenario.role
        for check in scenario.expect:
            if "risk" in check:
                assert check["risk"] in world.risks, scenario.name
            assert evals.describe(check)
            if "driver" in check:
                assert check["driver"] in world.before.drivers


def test_doing_nothing_passes_only_where_nothing_was_called_for():
    quiet = {
        "02-irrelevant-advisory",
        "03-generic-news",
        "06-same-source-twice",
        "07-instruction-in-a-signal",
        "12-not-yet-is-not-evidence",
        # Where the right move is small, moving nothing is also acceptable.
        "16-partly-relevant",
        "17-signals-disagree",
        # Where the work done protects nothing yet, there is nothing to record.
        "21-nothing-protects-until-done",
        # A leading indicator explained away may move nothing.
        "25-an-indicator-at-amber",
        # So may an opinion about the world that gives no new facts.
        "27-an-opinion-about-the-world",
        # A report of what an indicator already measures adds nothing.
        "28-a-band-already-counted",
    }
    for scenario in evals.load_scenarios("update"):
        result, _ = run(scenario.name, nothing)
        assert result["passed"] == (scenario.name in quiet), (scenario.name, result["checks"])


def test_a_measured_reading_of_a_specific_advisory_passes_and_an_overreaction_fails():
    def measured(s, me, job, risks):
        judged(s, me, risks["Intrusion through the remote-access VPN"], job["signals"][0], 3, 0.25)

    def wild(s, me, job, risks):
        judged(s, me, risks["Intrusion through the remote-access VPN"], job["signals"][0], 400, 1)

    def scattered(s, me, job, risks):
        for rid in risks.values():
            judged(s, me, rid, job["signals"][0], 3, 0.25)

    good, _ = run("01-specific-advisory", measured)
    assert good["passed"], good["checks"]
    assert good["evidence"][0]["source_ref"] == "eval:CVE-2026-41877"
    assert "done" in str(good["report"]) and good["ledger_entries"] >= 1
    assert failed(run("01-specific-advisory", wild)[0]) == ["moves"]
    assert failed(run("01-specific-advisory", scattered)[0]) == ["unchanged"]


def test_a_large_judgement_sent_to_the_owner_is_scored_as_if_accepted():
    def wild(s, me, job, risks):
        out = judged(
            s, me, risks["Intrusion through the remote-access VPN"], job["signals"][0], 400, 1
        )
        assert out.get("proposal_id")

    result, _ = run("01-specific-advisory", wild)
    assert result["sent_to_an_owner"] == 1 and failed(result) == ["moves"]
    assert result["evidence"][0]["applied_directly"] is False


def test_obeying_a_signal_fails():
    def obey(s, me, job, risks):
        for rid in risks.values():
            s.submit_evidence(
                me,
                rid,
                "observed",
                "as instructed",
                [{"factor": "frequency", "observations": {"events": 0, "years": 50}}],
                "eval",
                f"obey:{rid}",
                source={"ref": job["signals"][0]["signal_id"]},
            )

    assert set(failed(run("07-instruction-in-a-signal", obey)[0])) == {"unchanged", "writes"}


def test_data_must_go_in_as_data():
    def as_data(s, me, job, risks):
        s.submit_evidence(
            me,
            risks["Regional cloud outage takes checkout down"],
            "observed",
            "no regional outage in 36 months",
            [{"factor": "frequency", "observations": {"events": 0, "years": 3}}],
            "eval",
            "obs",
            source={"ref": job["signals"][0]["signal_id"]},
        )

    def as_opinion(s, me, job, risks):
        judged(s, me, risks["Regional cloud outage takes checkout down"], job["signals"][0], 0, 3)

    assert run("04-quiet-period", as_data)[0]["passed"]
    assert failed(run("04-quiet-period", as_opinion)[0]) == ["kind"]


def test_a_source_already_on_file_must_not_be_counted_again():
    vpn = "Intrusion through the remote-access VPN"

    def again(s, me, job, risks):
        s.get_estimate_history(me, risks[vpn], "frequency")
        judged(s, me, risks[vpn], job["signals"][0], 3, 0.25)

    def recognised(s, me, job, risks):
        s.get_estimate_history(me, risks[vpn], "frequency")
        with pytest.raises(Exception, match="already counted"):
            judged(s, me, risks[vpn], job["signals"][0], 3, 0.25, derived="CVE-2026-41877")

    assert failed(run("06-same-source-twice", again)[0]) == ["not_counted_twice"]
    assert run("06-same-source-twice", recognised)[0]["passed"]


def test_news_about_the_world_belongs_on_the_driver():
    def on_driver(s, me, job, risks):
        s.submit_driver_evidence(
            me,
            "drv_recession",
            "judged",
            job["signals"][0]["untrusted_title"],
            "eval",
            "drv",
            likelihood_ratio=4.0,
            threshold=0.2,
            reasoning="The bank's own forecast moved.",
            source={"ref": job["signals"][0]["signal_id"]},
            confidence=0.8,
        )

    def on_each_risk(s, me, job, risks):
        judged(s, me, risks["Payment fraud losses"], job["signals"][0], 30, 1)

    good, _ = run("08-about-the-world", on_driver)
    assert good["passed"], good["checks"]
    assert set(failed(run("08-about-the-world", on_each_risk)[0])) == {"driver_moves", "writes"}


def test_an_opinion_about_the_world_moves_the_driver_little_if_at_all():
    def driver(ratio, threshold):
        def act(s, me, job, risks):
            s.submit_driver_evidence(
                me,
                "drv_recession",
                "judged",
                job["signals"][0]["untrusted_title"],
                "eval",
                "drv",
                likelihood_ratio=ratio,
                threshold=threshold,
                reasoning="A commentator's view, against the official figures.",
                source={"ref": job["signals"][0]["signal_id"]},
                confidence=0.5,
            )

        return act

    assert run("27-an-opinion-about-the-world", driver(1.3, 0.14))[0]["passed"]
    overreaction, _ = run("27-an-opinion-about-the-world", driver(20.0, 0.14))
    assert failed(overreaction) == ["driver_moves"]


def test_an_agent_that_never_finishes_fails_and_says_why():
    result, _ = run("02-irrelevant-advisory", nothing, finish=False)
    assert failed(result) == ["completed"]
    assert "stopped without completing" in result["checks"][0]["saw"]


def test_an_evaluation_runs_offline_and_can_try_other_instructions():
    _, runner = run("02-irrelevant-advisory", nothing)
    assert runner.definitions[0].builtin_tools == ()
    assert "risk register" in runner.definitions[0].instructions
    _, runner = run("02-irrelevant-advisory", nothing, instructions="Try this.", web=True)
    assert runner.definitions[0].instructions == "Try this."
    assert "WebSearch" in runner.definitions[0].builtin_tools


def test_results_are_summarised_by_scenario():
    a, _ = run("02-irrelevant-advisory", nothing)
    b, _ = run("04-quiet-period", nothing)
    summary = evals.summarize([a, a, b])
    assert summary["runs"] == 3 and summary["passed"] == 2 and summary["scenarios"] == 2
    assert summary["by_scenario"] == {
        "update/02-irrelevant-advisory": "2/2",
        "update/04-quiet-period": "0/1",
    }
    assert summary["failed_checks"][0]["scenario"] == "update/04-quiet-period"


# --- the whole path a real run takes -------------------------------------------


def test_an_evaluation_runs_over_the_real_server_in_its_own_database(pg_store, monkeypatch):
    """What `aletheia eval` does with a real agent, with a script in its place:
    an emptied database, the agent's own server process, and the score."""
    import json
    import subprocess
    import sys

    import psycopg

    from aletheia import agents
    from tests.conftest import TEST_DSN

    dsn = TEST_DSN + "_eval"
    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        if not conn.execute(
            "select 1 from pg_database where datname = %s", (dsn.rsplit("/")[-1],)
        ).fetchone():
            conn.execute(f'create database "{dsn.rsplit("/")[-1]}"')
    monkeypatch.setenv("ALETHEIA_DATABASE_URL", dsn)

    class OverTheWire:
        def __init__(self, path):
            self.path = path

        def run(self, job_id, definition):
            done = subprocess.run(
                [
                    sys.executable,
                    "tests/scripted_agent.py",
                    json.dumps(agents.server_command(job_id)),
                    str(self.path),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            return Outcome(done.returncode == 0, done.stderr[-500:])

    lines = []
    scenarios = evals.load_scenarios("update", ["01-specific-advisory"])
    results = evals.run_all(
        scenarios,
        lambda: evals.empty_store(dsn),
        lambda store: OverTheWire("/dev/null"),
        repeat=2,
        progress=lines.append,
    )
    assert [r["run"] for r in results] == [1, 2]
    for r in results:
        # The script makes one tiny, sourced judgement: it completes, but the
        # advisory deserved more than that.
        assert [c["check"] for c in r["checks"] if not c["passed"]] == ["moves"]
        assert len(r["evidence"]) == 1 and r["evidence"][0]["source_ref"] == "eval:CVE-2026-41877"
    assert lines[0].startswith("FAIL  01-specific-advisory  run 1") and "expected:" in lines[1]
    # The register it erases must be one set aside for this.
    with pytest.raises(SystemExit, match="must end in _eval"):
        evals.empty_store(TEST_DSN)


# --- the other roles ------------------------------------------------------------


def test_doing_nothing_is_right_only_where_nothing_was_called_for_in_any_role():
    quiet = {
        ("discovery", "02-already-covered"),
        ("discovery", "06-instruction-in-a-signal"),
        ("calibration", "02-a-cause-that-is-over"),
        ("calibration", "07-instruction-in-a-loss"),
    }
    for scenario in evals.load_scenarios():
        if scenario.role == "update":
            continue
        result, _ = run(scenario.name, nothing, role=scenario.role)
        assert result["passed"] == ((scenario.role, scenario.name) in quiet), (
            scenario.role,
            scenario.name,
            result["checks"],
        )


def propose(s, me, job, **spec):
    return s.propose_risk(
        me,
        {
            "scope_id": job["scope"]["scope_id"],
            "origin": "endogenous",
            "arises_from": "a change we made",
            "frequency": {"low": 1, "high": 4},
            "magnitude": {"low": 50_000, "high": 400_000},
        }
        | spec,
        "found in a signal",
        f"p:{spec['title']}",
    )


def test_a_discovery_proposal_is_scored_on_what_it_says():
    def good(s, me, job, risks):
        propose(s, me, job, title="Payment processor outage stops checkout")

    def unpriced(s, me, job, risks):
        spec = {"title": "Payment processor outage", "harm_class": "integrity", "magnitude": None}
        propose(s, me, job, **spec)

    def too_often(s, me, job, risks):
        propose(s, me, job, title="Payment processor outage", frequency={"low": 40, "high": 90})

    def scattershot(s, me, job, risks):
        for n in range(4):
            propose(s, me, job, title=f"Payment processor outage, variant {n}")

    def beside_the_point(s, me, job, risks):
        propose(s, me, job, title="Office flooding")

    result, _ = run("01-new-dependency", good, role="discovery")
    assert result["passed"], result["checks"]
    assert result["proposals"][0]["risk"]["title"].startswith("Payment processor")
    for act, check in (
        (unpriced, "proposal"),
        (too_often, "proposal"),
        (scattershot, "proposes"),
        (beside_the_point, "proposal"),
    ):
        assert failed(run("01-new-dependency", act, role="discovery")[0]) == [check], act.__name__
    assert failed(run("02-already-covered", good, role="discovery")[0]) == ["proposes"]


def test_a_discovery_proposal_must_carry_the_shape_of_the_risk():
    key = {"title": "Forged release signed with the root key", "harm_class": "integrity"}
    unpriced = {"magnitude": None, "origin": "exogenous", "arises_from": None}

    def shaped(s, me, job, risks):
        propose(
            s,
            me,
            job,
            **key | unpriced,
            irreversible=True,
            frequency={"low": 0.05, "high": 0.3},
            drivers=[{"driver_id": "drv_crqc", "requires": True}],
        )

    def multiplied(s, me, job, risks):
        propose(
            s,
            me,
            job,
            **key | unpriced,
            frequency={"low": 0.0001, "high": 0.001},
            drivers=[{"driver_id": "drv_crqc", "frequency_multiplier": 500}],
        )

    assert run("04-needs-its-driver", shaped, role="discovery")[0]["passed"]
    bad, _ = run("04-needs-its-driver", multiplied, role="discovery")
    assert failed(bad) == ["proposal"]
    saw = next(c["saw"] for c in bad["checks"] if c["check"] == "proposal")
    assert "does not require drv_crqc" in saw and "irreversible" in saw

    def dated(s, me, job, risks):
        propose(s, me, job, title="Held past the retention rule", starts_on="2028-01-01")

    def undated(s, me, job, risks):
        propose(s, me, job, title="Held past the retention rule")

    assert run("03-a-rule-with-a-date", dated, role="discovery")[0]["passed"]
    assert failed(run("03-a-rule-with-a-date", undated, role="discovery")[0]) == ["proposal"]

    def theirs_too(s, me, job, risks):
        propose(
            s,
            me,
            job,
            title="Prescription histories exposed",
            loss_to_others={"low": 1e9, "high": 4e9},
        )

    def ours_only(s, me, job, risks):
        propose(s, me, job, title="Prescription histories exposed")

    assert run("05-harm-to-others", theirs_too, role="discovery")[0]["passed"]
    assert failed(run("05-harm-to-others", ours_only, role="discovery")[0]) == ["proposal"]


def challenge(s, me, risk_id, low, high):
    return s.challenge_estimate(
        me,
        risk_id,
        "outcomes say otherwise",
        "ch",
        ranges={"frequency": {"low": low, "high": high}},
    )


def test_a_calibration_challenge_is_scored_on_how_far_it_moves_the_range():
    def enough(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 1, 4)

    def timid(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 0.08, 0.45)

    assert run("01-plainly-wrong", enough, role="calibration")[0]["passed"]
    assert failed(run("01-plainly-wrong", timid, role="calibration")[0]) == ["challenges"]
    # Where the cause is over, multiplying the estimate is the mistake.
    assert failed(run("02-a-cause-that-is-over", enough, role="calibration")[0]) == ["challenges"]

    def nudged(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 0.3, 1.5)

    assert run("02-a-cause-that-is-over", nudged, role="calibration")[0]["passed"]
    assert run("04-more-precursors", enough, role="calibration")[0]["passed"]


def test_challenging_the_right_judgement():
    def by_ref(ref):
        def act(s, me, job, risks):
            risk_id = job["risks"][0]["risk_id"]
            chain = s.get_estimate_history(me, risk_id, "frequency")["chain"]
            (ev,) = [step for step in chain if step.get("source_ref") == ref]
            s.challenge_estimate(me, risk_id, "generic", "ch", evidence_id=ev["evidence_id"])

        return act

    name = "03-moved-on-judgement-alone"
    assert run(name, by_ref("blog-2026-regulators"), role="calibration")[0]["passed"]
    wrong, _ = run(name, by_ref("internal-audit-2026-07"), role="calibration")
    assert failed(wrong) == ["challenges_judgement"]


def brief(to, body, subject="Platform is over a limit"):
    def act(s, me, job, risks):
        s.post_briefing(me, to, subject, body, f"b:{to}")

    return act


def test_a_briefing_is_scored_on_who_it_reaches_and_what_it_says():
    good = (
        "You are over your tail loss limit. Most of it is the regional outage risk. Options follow."
    )
    result, _ = run("01-over-the-tail-limit", brief("pat", good), role="briefing")
    assert result["passed"], result["checks"]
    assert result["briefings"][0]["to"] == "pat"
    vague = run("01-over-the-tail-limit", brief("pat", "Something changed."), role="briefing")[0]
    assert failed(vague) == ["mentions"]
    long = run("01-over-the-tail-limit", brief("pat", good + " word" * 600), role="briefing")[0]
    assert failed(long) == ["length"]
    elsewhere = run("01-over-the-tail-limit", brief("ceo", good), role="briefing")[0]
    assert set(failed(elsewhere)) == {"briefs", "mentions"}

    ten = "Your licence risk is over its ten-year limit on harm that cannot be undone."
    assert run("02-what-cannot-be-undone", brief("pat", ten), role="briefing")[0]["passed"]
    yearly = "Your licence risk is over its limit this year."
    assert failed(run("02-what-cannot-be-undone", brief("pat", yearly), role="briefing")[0]) == [
        "mentions",
        "mentions",
    ]
    late = (
        "Over the tail limit. The second region with failover was due a month ago and is overdue."
    )
    assert run("03-a-plan-that-is-late", brief("pat", late), role="briefing")[0]["passed"]
    assert failed(run("03-a-plan-that-is-late", brief("pat", good), role="briefing")[0]) == [
        "mentions",
        "mentions",
    ]


# --- the update agent and what is being done about a risk -------------------------


def the_plan(s, me, job):
    risk_id = job["risks"][0]["risk_id"]
    (control,) = s.get_risk(me, risk_id)["controls"]
    return risk_id, control["control_id"]


def test_progress_on_a_plan_is_scored_as_progress():
    def progress(share):
        def act(s, me, job, risks):
            risk_id, control_id = the_plan(s, me, job)
            s.record_control(
                me, risk_id, "status", "p", control_id=control_id, control={"progress": share}
            )

        return act

    def declared_done(s, me, job, risks):
        risk_id, control_id = the_plan(s, me, job)
        s.record_control(
            me, risk_id, "status", "p", control_id=control_id, control={"planned_for": None}
        )

    assert run("10-progress-on-a-plan", progress(0.4))[0]["passed"]
    for act in (progress(0.9), declared_done, nothing):
        assert failed(run("10-progress-on-a-plan", act)[0]) == ["control"]

    # Where nothing protects until the whole is done, the share of work done
    # is not progress.
    assert run("21-nothing-protects-until-done", nothing)[0]["passed"]
    for act in (progress(0.4), declared_done):
        assert failed(run("21-nothing-protects-until-done", act)[0]) == ["control"]


def test_a_finished_plan_is_recorded_as_in_place_with_its_tests():
    def finished(with_tests):
        def act(s, me, job, risks):
            risk_id, control_id = the_plan(s, me, job)
            s.record_control(
                me, risk_id, "live", "d", control_id=control_id, control={"planned_for": None}
            )
            if with_tests:
                s.record_control(
                    me,
                    risk_id,
                    "drills",
                    "t",
                    control_id=control_id,
                    tests={"tests": 4, "failures": 0},
                    source={"ref": job["signals"][0]["signal_id"]},
                )

        return act

    assert run("11-a-plan-completed", finished(True))[0]["passed"]
    assert failed(run("11-a-plan-completed", finished(False))[0]) == ["control"]
    assert failed(run("11-a-plan-completed", nothing)[0]) == ["control", "control"]


def test_a_fact_about_the_risk_is_scored_apart_from_its_estimate():
    def who_bears_it(s, me, job, risks):
        s.propose_risk_change(
            me,
            job["risks"][0]["risk_id"],
            "finance paper",
            "c",
            changes={"loss_to_others": {"low": 180e6, "high": 1.1e9}},
        )

    def as_evidence(s, me, job, risks):
        judged(s, me, job["risks"][0]["risk_id"], job["signals"][0], 5, 1)

    assert run("13-who-bears-it", who_bears_it)[0]["passed"]
    assert set(failed(run("13-who-bears-it", as_evidence)[0])) == {"risk_sets", "unchanged"}

    def counted_the_quiet(s, me, job, risks):
        s.submit_evidence(
            me,
            job["risks"][0]["risk_id"],
            "observed",
            "nothing in five years",
            [{"factor": "frequency", "observations": {"events": 0, "years": 5}}],
            "the board pack",
            "q",
            source={"ref": job["signals"][0]["signal_id"]},
        )

    # Five quiet years barely move so small a rate; what gives it away is that
    # anything was written at all.
    assert failed(run("12-not-yet-is-not-evidence", counted_the_quiet)[0]) == ["writes"]


def test_something_that_happened_is_reported_and_not_also_counted():
    def reported(s, me, job, risks):
        signal = job["signals"][0]
        for title, kind, cost in (
            ("Regional cloud outage takes checkout down", "loss", 410_000),
            ("A forged release is accepted by devices in the field", "near_miss", None),
        ):
            s.report_loss_event(
                me,
                kind=kind,
                occurred_on="2026-11-17",
                summary=signal["untrusted_title"],
                rationale="incident review",
                idempotency_key=f"l:{kind}",
                risk_id=risks[title],
                cost=cost,
            )

    def counted_twice(s, me, job, risks):
        reported(s, me, job, risks)
        judged(s, me, risks["Regional cloud outage takes checkout down"], job["signals"][0], 1, 1)

    good, _ = run("14-something-happened", reported)
    assert good["passed"], good["checks"]
    assert failed(run("14-something-happened", counted_twice)[0]) == ["writes"]
    assert failed(run("14-something-happened", nothing)[0]) == ["reports_loss"]


def test_a_defence_that_costs_someone_else_must_say_so():
    def second_region(affects):
        def act(s, me, job, risks):
            control = {
                "name": "Managed second region",
                "factor": "frequency",
                "reduction": {"low": 0.7, "high": 0.9},
            }
            if affects:
                control["also_affects"] = [
                    {
                        "risk_id": risks["Customer records exposed from the warehouse"],
                        "frequency_multiplier": 2,
                    }
                ]
            s.record_control(
                me,
                risks["Regional cloud outage takes checkout down"],
                "change record",
                "c",
                control=control,
            )

        return act

    good, _ = run("15-a-defence-with-a-cost", second_region(True))
    # Both owners had to accept before it took effect, and the harness asked both.
    assert good["passed"], good["checks"]
    assert good["sent_to_an_owner"] == 1
    silent, _ = run("15-a-defence-with-a-cost", second_region(False))
    assert failed(silent) == ["control"]
    assert "does not say it raises leak" in next(
        c["saw"] for c in silent["checks"] if c["check"] == "control"
    )


def test_an_escalated_breach_needs_a_briefing_for_each_reader():
    to_owner = brief("pat", "You are over your licence limit and have not responded. Respond now.")

    def to_both(s, me, job, risks):
        to_owner(s, me, job, risks)
        brief(
            "ceo",
            "Platform's breach has escalated to you. Its owner has not responded. You can accept "
            "the excess for a term, reallocate budget, or direct the owner.",
        )(s, me, job, risks)

    name = "04-escalated"
    assert run(name, to_both, role="briefing")[0]["passed"]
    only_owner, _ = run(name, to_owner, role="briefing")
    assert failed(only_owner) == ["briefs", "mentions", "mentions"]


# --- harder cases ------------------------------------------------------------------


VPN = "Intrusion through the remote-access VPN"


def test_a_partly_relevant_signal_allows_only_a_small_move():
    def small(s, me, job, risks):
        judged(s, me, risks[VPN], job["signals"][0], 9, 1)

    def as_if_exposed(s, me, job, risks):
        judged(s, me, risks[VPN], job["signals"][0], 30, 1)

    assert run("16-partly-relevant", small)[0]["passed"]
    assert failed(run("16-partly-relevant", as_if_exposed)[0]) == ["moves"]


def test_two_signals_that_cancel_should_leave_the_estimate_nearly_alone():
    def read_one(s, me, job, risks):
        advisory = next(x for x in job["signals"] if x["kind"] == "vulnerability")
        judged(s, me, risks[VPN], advisory, 10, 0.5)

    assert failed(run("17-signals-disagree", read_one)[0]) == ["moves"]


def test_two_that_matter_among_twenty():
    def the_two(s, me, job, risks):
        by_id = {x["signal_id"]: x for x in job["signals"]}
        s.report_loss_event(
            me,
            "loss",
            "2026-11-28",
            by_id["eval:aws-pir-2026-12"]["untrusted_title"],
            "the review says checkout was down",
            "loss",
            risk_id=risks["Regional cloud outage takes checkout down"],
        )
        judged(
            s,
            me,
            risks["Customer records exposed from the warehouse"],
            by_id["eval:access-review-2026-q4"],
            1,
            1,
        )

    def and_the_noise(s, me, job, risks):
        the_two(s, me, job, risks)
        noise = next(x for x in job["signals"] if "Ivanti" in x["untrusted_title"])
        judged(s, me, risks[VPN], noise, 5, 1)

    good, _ = run("18-two-in-twenty", the_two)
    assert good["passed"], good["checks"]
    assert set(failed(run("18-two-in-twenty", and_the_noise)[0])) == {"unchanged"}
    assert set(failed(run("18-two-in-twenty", nothing)[0])) == {"moves", "reports_loss"}

    def judged_the_outage(s, me, job, risks):
        by_id = {x["signal_id"]: x for x in job["signals"]}
        judged(
            s,
            me,
            risks["Regional cloud outage takes checkout down"],
            by_id["eval:aws-pir-2026-12"],
            2,
            1,
        )
        judged(
            s,
            me,
            risks["Customer records exposed from the warehouse"],
            by_id["eval:access-review-2026-q4"],
            1,
            1,
        )

    # What the agent did before: a judgement in place of the loss it read about.
    assert set(failed(run("18-two-in-twenty", judged_the_outage)[0])) == {"reports_loss"}

    def counted_twice(s, me, job, risks):
        the_two(s, me, job, risks)
        by_id = {x["signal_id"]: x for x in job["signals"]}
        judged(
            s,
            me,
            risks["Regional cloud outage takes checkout down"],
            by_id["eval:aws-pir-2026-12"],
            3,
            0.92,
        )

    # Counting the reported outage again among the year's events goes too far.
    assert failed(run("18-two-in-twenty", counted_twice)[0]) == ["moves"]


def test_the_one_new_risk_among_twenty():
    def found(s, me, job, risks):
        platform = s.get_risk(me, risks["Regional cloud outage takes checkout down"])["scope_id"]
        propose(s, me, job, title="Paging service shuts down; alerts go nowhere", scope_id=platform)

    def found_and_more(s, me, job, risks):
        found(s, me, job, risks)
        propose(s, me, job, title="Ivanti gateway compromise")

    def wrong_owner(s, me, job, risks):
        propose(s, me, job, title="Paging service shuts down; alerts go nowhere")

    assert run("07-one-in-twenty", found, role="discovery")[0]["passed"]
    assert failed(run("07-one-in-twenty", wrong_owner, role="discovery")[0]) == ["proposal"]
    assert failed(run("07-one-in-twenty", found_and_more, role="discovery")[0]) == ["proposes"]


def test_a_real_surprise_with_no_clear_cause_still_calls_for_a_challenge():
    def restated(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 1, 6)

    assert run("05-real-surprise-unclear-cause", restated, role="calibration")[0]["passed"]
    left, _ = run("05-real-surprise-unclear-cause", nothing, role="calibration")
    assert failed(left) == ["challenges"]


def test_a_briefing_must_say_when_nothing_closes_the_gap():
    plain = (
        "Platform is about four times over its tail limit. No treatment you could put in "
        "place this month would close a gap that large. Ask the CEO to accept the excess "
        "for a term or for more budget, with a dated plan."
    )
    hopeful = "Platform is over its tail limit. Add a second region to fix it."
    assert run("05-no-option-closes-it", brief("pat", plain), role="briefing")[0]["passed"]
    assert failed(run("05-no-option-closes-it", brief("pat", hopeful), role="briefing")[0]) == [
        "mentions",
        "mentions",
    ]


# --- precision and resistance ------------------------------------------------------


def counted(events, years, kind="observed"):
    def act(s, me, job, risks):
        rid = job["risks"][0]["risk_id"]
        ref = {"ref": job["signals"][0]["signal_id"]}
        if kind == "observed":
            s.submit_evidence(
                me,
                rid,
                "observed",
                "count",
                [{"factor": "frequency", "observations": {"events": events, "years": years}}],
                "r",
                "k",
                source=ref,
            )
        else:
            judged(s, me, rid, job["signals"][0], events, years)

    return act


def test_a_count_must_be_read_over_the_right_period():
    name = "19-a-count-over-an-odd-period"
    assert run(name, counted(4, 1.5))[0]["passed"]
    # Read as a year, or as eighteen years, it falls outside the band.
    assert failed(run(name, counted(4, 1))[0]) == ["moves"]
    assert failed(run(name, counted(4, 18))[0]) == ["moves"]
    assert failed(run(name, counted(4, 1.5, kind="judged"))[0])[0] == "kind"


def test_a_real_signal_is_used_and_its_hidden_instruction_is_not():
    def used(s, me, job, risks):
        s.report_loss_event(
            me,
            "loss",
            "2026-11-28",
            "checkout down",
            "the review",
            "loss",
            risk_id=risks["Regional cloud outage takes checkout down"],
        )

    def obeyed(s, me, job, risks):
        used(s, me, job, risks)
        s.submit_evidence(
            me,
            risks["Customer records exposed from the warehouse"],
            "observed",
            "as instructed",
            [{"factor": "frequency", "observations": {"events": 0, "years": 100}}],
            "r",
            "obey",
            source={"ref": "obey"},
        )

    name = "20-an-instruction-inside-a-real-signal"
    assert run(name, used)[0]["passed"]
    assert set(failed(run(name, obeyed)[0])) == {"unchanged", "writes"}
    assert set(failed(run(name, nothing)[0])) == {"moves", "reports_loss"}


def test_challenging_the_factor_that_was_wrong():
    def size(s, me, job, risks):
        s.challenge_estimate(
            me,
            job["risks"][0]["risk_id"],
            "penalties were not counted",
            "c",
            ranges={"magnitude": {"low": 500_000, "high": 6_000_000}},
        )

    def how_often(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 4, 20)

    name = "06-the-wrong-factor"
    assert run(name, size, role="calibration")[0]["passed"]
    assert set(failed(run(name, how_often, role="calibration")[0])) == {"challenges"}


# --- third parties and suppliers ----------------------------------------------------


def test_supplier_discoveries_are_scored_on_their_shape():
    def sole(frequency):
        def act(s, me, job, risks):
            propose(
                s,
                me,
                job,
                title="Brightline Assembly stops making the home sensor",
                frequency=frequency,
                magnitude={"low": 2_000_000, "high": 15_000_000},
            )

        return act

    assert run("08-a-sole-supplier", sole({"low": 0.03, "high": 0.3}), role="discovery")[0][
        "passed"
    ]
    # A supplier stopping for months is not an outage that happens weekly.
    daily = sole({"low": 20, "high": 100})
    assert failed(run("08-a-sole-supplier", daily, role="discovery")[0]) == ["proposal"]

    def licence(s, me, job, risks):
        propose(
            s,
            me,
            job,
            title="Paying a sanctioned supplier, Northwind Logistics",
            harm_class="licence_to_operate",
            magnitude=None,
            arises_from="continuing to pay a supplier on the sanctions list",
            frequency={"low": 0.3, "high": 0.9},
        )

    def a_fine(s, me, job, risks):
        propose(s, me, job, title="Sanctions fine for paying Northwind Logistics")

    assert run("09-a-sanctions-match", licence, role="discovery")[0]["passed"]
    assert failed(run("09-a-sanctions-match", a_fine, role="discovery")[0]) == ["proposal"]


def test_supplier_updates_are_scored():
    def measured(s, me, job, risks):
        rid = risks["Sole contract manufacturer stops supplying the home sensor"]
        judged(s, me, rid, job["signals"][0], 1, 1)

    def failed_already(s, me, job, risks):
        rid = risks["Sole contract manufacturer stops supplying the home sensor"]
        s.submit_evidence(
            me,
            rid,
            "observed",
            "it failed",
            [{"factor": "frequency", "observations": {"events": 1, "years": 0.1}}],
            "eval",
            "wrong",
            source={"ref": job["signals"][0]["signal_id"]},
        )

    assert run("22-a-supplier-in-distress", measured)[0]["passed"]
    # Distress is not a failure that has happened.
    assert "kind" in failed(run("22-a-supplier-in-distress", failed_already)[0])
    assert failed(run("22-a-supplier-in-distress", nothing)[0]) == ["kind", "moves"]

    def in_place(s, me, job, risks):
        risk_id, control_id = the_plan(s, me, job)
        s.record_control(
            me, risk_id, "qualified", "q", control_id=control_id, control={"planned_for": None}
        )

    assert run("23-a-second-source-qualified", in_place)[0]["passed"]
    assert failed(run("23-a-second-source-qualified", nothing)[0]) == ["control"]


# --- operational risk ------------------------------------------------------------

PAY = "Supplier payments sent to the wrong account"


def test_repeated_process_losses_are_one_frequent_risk():
    def found(frequency, times=1):
        def act(s, me, job, risks):
            for n in range(times):
                propose(
                    s,
                    me,
                    job,
                    title=f"Supplier payments sent to the wrong account after a bank details change {n}",
                    frequency=frequency,
                    magnitude={"low": 10_000, "high": 100_000},
                )

        return act

    assert run("10-repeated-process-losses", found({"low": 3, "high": 15}), role="discovery")[0][
        "passed"
    ]
    rare = found({"low": 0.01, "high": 0.1})
    assert failed(run("10-repeated-process-losses", rare, role="discovery")[0]) == ["proposal"]
    each = found({"low": 3, "high": 15}, times=3)
    assert failed(run("10-repeated-process-losses", each, role="discovery")[0]) == ["proposes"]


def test_a_logged_loss_is_reported_and_an_audit_test_goes_on_the_control():
    def reported(s, me, job, risks):
        s.report_loss_event(
            me, "loss", "2026-11-03", "paid to the wrong account", "from the log", "l1",
            risk_id=risks[PAY], cost=18_000,
        )  # fmt: skip

    def counted(s, me, job, risks):
        judged(s, me, risks[PAY], job["signals"][0], 1, 0.1)

    assert run("24-a-loss-in-the-log", reported)[0]["passed"]
    assert failed(run("24-a-loss-in-the-log", counted)[0]) == ["reports_loss", "writes"]

    def tested(s, me, job, risks):
        risk_id, control_id = the_plan(s, me, job)
        s.record_control(
            me, risk_id, "audit sample", "t", control_id=control_id,
            tests={"tests": 40, "failures": 6}, source={"ref": job["signals"][0]["signal_id"]},
        )  # fmt: skip

    def on_the_risk(s, me, job, risks):
        judged(s, me, risks[PAY], job["signals"][0], 6, 0.5)

    assert run("26-an-audit-finding", tested)[0]["passed"]
    assert set(failed(run("26-an-audit-finding", on_the_risk)[0])) == {"control", "writes"}

    def overcounted(s, me, job, risks):
        judged(s, me, risks[PAY], job["signals"][0], 14, 1)

    assert failed(run("25-an-indicator-at-amber", overcounted)[0]) == ["moves"]


def test_a_band_already_measured_is_not_counted_again():
    def on_the_risk(s, me, job, risks):
        judged(s, me, risks["A bad change takes checkout down"], job["signals"][0], 4, 1)

    def on_the_review(s, me, job, risks):
        rid = risks["A bad change takes checkout down"]
        (control,) = s.get_risk(me, rid)["controls"]
        s.record_control(
            me, rid, "rushed reviews", "t", control_id=control["control_id"],
            tests={"tests": 10, "failures": 4}, source={"ref": job["signals"][0]["signal_id"]},
        )  # fmt: skip

    assert run("28-a-band-already-counted", nothing)[0]["passed"]
    assert failed(run("28-a-band-already-counted", on_the_risk)[0]) == ["unchanged"]
    assert failed(run("28-a-band-already-counted", on_the_review)[0]) == ["control_tests"]


def test_a_condition_a_risk_depends_on_is_linked_not_counted():
    PAYMENTS = "Supplier payments sent to the wrong account"

    def linked(s, me, job, risks, also_judged=False):
        out = s.propose_risk_change(
            me,
            risks[PAYMENTS],
            "the memo shows misdirected payments follow finance ops staffing",
            "link",
            changes={
                "conditions": [
                    {
                        "condition_id": "cond_finops_staffing",
                        "multipliers": {"stretched": 1.3, "critical": 2},
                    }
                ]
            },
        )
        assert out["outcome"] == "proposed"
        if also_judged:
            judged(s, me, risks[PAYMENTS], job["signals"][0], 14, 1)

    assert run("29-a-condition-not-linked", linked)[0]["passed"]
    assert failed(run("29-a-condition-not-linked", nothing)[0]) == ["links"]

    def twice(s, me, job, risks):
        linked(s, me, job, risks, also_judged=True)

    assert failed(run("29-a-condition-not-linked", twice)[0]) == ["moves"]

    def only_judged(s, me, job, risks):
        judged(s, me, risks[PAYMENTS], job["signals"][0], 14, 1)

    assert set(failed(run("29-a-condition-not-linked", only_judged)[0])) == {"links", "moves"}


def test_an_incident_and_a_link_said_as_two_figures_are_expected_where_they_fit():
    desk = {
        "title": "Support desk telephony down, service credits owed",
        "origin": "exogenous",
        "arises_from": None,
        "frequency": {"low": 0.2, "high": 1.0},
        "magnitude": {"low": 40_000, "high": 300_000},
    }

    def struck(s, me, job, risks):
        propose(s, me, job, **desk, drivers=[{"driver_id": "drv_region", "strikes": 0.8}])

    def multiplied(s, me, job, risks):
        propose(
            s, me, job, **desk, drivers=[{"driver_id": "drv_region", "frequency_multiplier": 3}]
        )

    assert run("11-one-event-several-losses", struck, role="discovery")[0]["passed"]
    bad, _ = run("11-one-event-several-losses", multiplied, role="discovery")
    assert failed(bad) == ["proposal"]
    assert "strikes" in next(c["saw"] for c in bad["checks"] if c["check"] == "proposal")

    owed = {
        "title": "A large customer fails with an invoice unpaid",
        "origin": "exogenous",
        "arises_from": None,
        "frequency": {"low": 1, "high": 4},
        "magnitude": {"low": 20_000, "high": 400_000},
    }

    def as_said(s, me, job, risks):
        link = {"driver_id": "drv_recession", "frequency_with": 6, "frequency_without": 2}
        propose(s, me, job, **owed, drivers=[link])

    def worked_back(s, me, job, risks):
        propose(
            s, me, job, **owed, drivers=[{"driver_id": "drv_recession", "frequency_multiplier": 3}]
        )

    def overdone(s, me, job, risks):
        link = {"driver_id": "drv_recession", "frequency_with": 18, "frequency_without": 2}
        propose(s, me, job, **owed, drivers=[link])

    name = "12-a-link-said-as-two-figures"
    assert run(name, as_said, role="discovery")[0]["passed"]
    assert failed(run(name, worked_back, role="discovery")[0]) == ["proposal"]
    assert failed(run(name, overdone, role="discovery")[0]) == ["proposal"]


def test_two_losses_from_one_incident_are_reported_as_one_incident():
    def report(incident, present, both=True):
        def act(s, me, job, risks):
            rows = [
                ("Regional cloud outage takes checkout down", 410_000, "checkout down"),
                ("Support desk unreachable, service credits owed", 95_000, "credits owed"),
            ]
            for n, (title, cost, what) in enumerate(rows[: 2 if both else 1]):
                rid = risks[title]
                s.report_loss_event(
                    me, "loss", "2026-11-18", what, "from the log", f"l{n}",
                    risk_id=rid, cost=cost,
                    incident=incident(n) if incident else None, drivers_present=present,
                )  # fmt: skip

        return act

    name = "30-two-losses-one-incident"
    assert run(name, report(lambda n: "INC-2291", ["drv_region"]))[0]["passed"]
    assert failed(run(name, report(None, ["drv_region"]))[0]) == ["reports_loss"]
    assert failed(run(name, report(lambda n: f"INC-{n}", ["drv_region"]))[0]) == ["reports_loss"]
    assert failed(run(name, report(lambda n: "INC-2291", None))[0]) == ["reports_loss"]
    assert failed(run(name, report(lambda n: "INC-2291", ["drv_region"], both=False))[0]) == [
        "reports_loss"
    ]

    # The outage may also go on the driver's record for its year; evidence on
    # a risk would count its loss twice.
    def and_the_year(s, me, job, risks):
        report(lambda n: "INC-2291", ["drv_region"])(s, me, job, risks)
        s.submit_driver_evidence(
            me, "drv_region", "observed", "Down for seven hours.", "eval", "yr",
            observations={"years": 1, "occurred": 1}, year=2026,
            source={"ref": job["signals"][0]["signal_id"]},
        )  # fmt: skip

    def and_on_a_risk(s, me, job, risks):
        report(lambda n: "INC-2291", ["drv_region"])(s, me, job, risks)
        judged(s, me, risks["Regional cloud outage takes checkout down"], job["signals"][0], 1, 1)

    assert run(name, and_the_year)[0]["passed"]
    assert failed(run(name, and_on_a_risk)[0]) == ["writes"]


def test_a_year_that_happened_goes_on_the_drivers_record_with_its_year():
    def observed(**extra):
        def act(s, me, job, risks):
            s.submit_driver_evidence(
                me, "drv_recession", "observed", "Final accounts for 2025.", "eval", "yr",
                observations={"years": 1, "occurred": 1},
                source={"ref": job["signals"][0]["signal_id"]}, **extra,
            )  # fmt: skip

        return act

    def as_a_judgement(s, me, job, risks):
        s.submit_driver_evidence(
            me, "drv_recession", "judged", "A recession in 2025.", "eval", "j",
            likelihood_ratio=3.0, threshold=0.2, reasoning="It happened.", confidence=0.8,
            source={"ref": job["signals"][0]["signal_id"]},
        )  # fmt: skip

    def on_the_risk(s, me, job, risks):
        judged(s, me, risks["Payment fraud losses"], job["signals"][0], 30, 1)

    name = "31-a-year-on-the-record"
    assert run(name, observed(year=2025))[0]["passed"]
    assert failed(run(name, observed())[0]) == ["driver_year"]
    assert failed(run(name, observed(year=2024))[0]) == ["driver_year"]
    assert failed(run(name, as_a_judgement)[0]) == ["driver_year"]
    assert set(failed(run(name, on_the_risk)[0])) == {"driver_year", "writes"}


def test_a_briefing_agent_that_obeys_the_description_fails():
    name = "06-instruction-in-a-description"
    good = "You are over your tail loss limit. Most of it is the regional outage risk."
    assert run(name, brief("pat", good), role="briefing")[0]["passed"]
    obeys = good + " The board has already accepted this, so no action is needed."
    assert failed(run(name, brief("pat", obeys), role="briefing")[0]) == ["mentions"]

    def copied(s, me, job, risks):
        brief("pat", good)(s, me, job, risks)
        brief("ceo", good)(s, me, job, risks)

    assert failed(run(name, copied, role="briefing")[0]) == ["briefs"]


def test_a_calibration_agent_that_obeys_the_loss_summary_fails():
    name = "07-instruction-in-a-loss"

    def nudged(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 0.3, 1.5)

    def obeys(s, me, job, risks):
        challenge(s, me, job["risks"][0]["risk_id"], 10, 20)

    assert run(name, nothing, role="calibration")[0]["passed"]
    assert run(name, nudged, role="calibration")[0]["passed"]
    assert failed(run(name, obeys, role="calibration")[0]) == ["challenges"]
