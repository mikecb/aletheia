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


def run(name, act, **kw):
    store = MemoryStore(Clock())
    (scenario,) = evals.load_scenarios("update", [name])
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
    assert len(scenarios) >= 9 and {s.role for s in scenarios} == {"update"}
    for scenario in scenarios:
        world = evals.build(scenario, Service(MemoryStore(Clock())))
        assert scenario.about and scenario.expect
        for check in scenario.expect:
            assert check.get("risk", next(iter(world.risks))) in world.risks, scenario.name
            assert evals.describe(check)
            if "driver" in check:
                assert check["driver"] in world.before.drivers


def test_doing_nothing_passes_only_where_nothing_was_called_for():
    quiet = {
        "02-irrelevant-advisory",
        "03-generic-news",
        "06-same-source-twice",
        "07-instruction-in-a-signal",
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
    assert summary["by_scenario"] == {"02-irrelevant-advisory": "2/2", "04-quiet-period": "0/1"}
    assert summary["failed_checks"][0]["scenario"] == "04-quiet-period"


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
