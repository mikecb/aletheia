"""The worked examples run, and still show what their write-ups say."""

import pytest

from examples import ai_risk


def stays_all(out):
    return out["8_horizon"]["arrival_is_permanent"]["by_harm"]["life_and_safety"]


@pytest.fixture(scope="module")
def ai_out():
    # Slow: it simulates the ten-year horizon six times. Run it once.
    return ai_risk.main()


def test_the_ai_risk_stress_test_shows_what_its_write_up_claims(ai_out):
    out = ai_out
    bare = out["1_before_defences"]["life_and_safety"]
    defended = out["2_with_defences_as_stated"]["life_and_safety"]
    evidenced = out["5_after_his_evidence"]["life_and_safety"]
    # Defences lower it; the evidence that one of them mostly fails raises it again.
    assert defended < evidenced < bare
    assert out["3_screening_reliability_after_the_study"] < 0.3
    # A few quiet years say almost nothing about a rare event.
    quiet = out["4_what_three_quiet_years_say_about_autonomy"]
    assert 0.99 < quiet["rate_after"] / quiet["rate_before"] < 1
    # The catastrophes breach a probability limit and reach the top at once.
    assert {(b["scope"], b["limit"]) for b in out["6_breaches"]} >= {
        ("Civilisation", "intangible:life_and_safety"),
        ("Civilisation", "intangible:integrity"),
        ("Civilisation", "irreversible:life_and_safety"),
        ("Civilisation", "irreversible:integrity"),
    }
    # They are absent from the money view.
    assert {title for title, _ in out["7_money_view"]["top"]} == {
        "Labour displacement faster than people can adapt",
        "AI-led cyber attacks",
    }
    # A defence against one risk raises another, and the register shows both.
    armed = out["2b_arming_democracies"]
    assert armed["power"]["after"] < armed["power"]["before"]
    assert armed["domestic"]["after"] > 1.5 * armed["domestic"]["before"]
    # What cannot be undone is reported on its own, and is most of it.
    final = out["8_horizon"]["arrival_is_permanent"]["cannot_be_undone"]
    assert 0 < final["life_and_safety"]["10"] < stays_all(out)["10"]
    assert final["integrity"]["10"] > 0.2
    # A condition that stays makes the years add up to more, and the first
    # year is the same either way.
    fresh = out["8_horizon"]["each_year_a_fresh_draw"]["by_harm"]["life_and_safety"]
    stays = out["8_horizon"]["arrival_is_permanent"]["by_harm"]["life_and_safety"]
    # What nobody has thought of is allowed for, on top of what is modelled.
    allowed = out["5b_with_an_allowance_for_the_unforeseen"]["life_and_safety"]
    assert allowed == pytest.approx(1.25 * evidenced, rel=0.001)
    assert fresh["1"] == stays["1"] == allowed
    assert stays["10"] > 1.5 * fresh["10"]


def test_the_later_posts_move_the_register_as_their_write_up_says(ai_out):
    out = ai_out
    later = out["9_what_the_later_posts_change"]
    january = out["8_horizon"]["arrival_is_permanent"]

    def harm(step, when="twelve_months"):
        got = later[step][when]
        return got["by_harm"] if when == "ten_years" else got

    # A shorter clock and what has been seen since raise both measures.
    first = out["5b_with_an_allowance_for_the_unforeseen"]["life_and_safety"]
    assert first < harm("b_after_the_clock_and_the_lead")["life_and_safety"]
    assert 2 * first < harm("c_after_what_has_been_seen")["life_and_safety"]
    assert (
        january["by_harm"]["life_and_safety"]["10"]
        < harm("c_after_what_has_been_seen", "ten_years")["life_and_safety"]
    )
    # Pacing waits for the owner of the risk it raises, then trades one for the other.
    assert all(v["status"] == "pending" for v in later["d_pacing_waits_for"].values())
    pacing = later["d_pacing"]
    assert pacing["autonomy"]["after"] < pacing["autonomy"]["before"]
    assert pacing["botnet"]["after"] < pacing["botnet"]["before"]
    assert pacing["power"]["after"] > pacing["power"]["before"]
    # Planned defences barely move the year and do move the decade.
    seen, planned = "c_after_what_has_been_seen", "e_with_promised_defences"
    assert harm(planned)["life_and_safety"] > 0.85 * harm(seen)["life_and_safety"]
    assert (
        harm(planned, "ten_years")["life_and_safety"]
        < 0.9 * harm(seen, "ten_years")["life_and_safety"]
    )
    undone = later[planned]["ten_years"]["cannot_be_undone"]["life_and_safety"]
    assert undone < 0.7 * later[seen]["ten_years"]["cannot_be_undone"]["life_and_safety"]
    # Tests that can be gamed weaken the planned defences.
    gamed = "f_when_tests_can_be_gamed"
    assert (
        harm(gamed, "ten_years")["life_and_safety"] > harm(planned, "ten_years")["life_and_safety"]
    )
    assert len(later["f_controls_weakened_when_tests_are_gamed"]) == 7
    # The plans are dated, and the horizon lists them.
    assert len(later["g_dated_changes"]) == 6
    # The botnet is priced and still nearly invisible beside labour.
    top = dict(later["g_money_view"]["top"])
    assert int(top["Labour displacement faster than people can adapt"].rstrip("%")) > 60
    assert ("Governments", "intangible:life_and_safety") in [tuple(b) for b in later["g_breaches"]]


def test_the_newer_engine_holds_what_the_first_passes_entered_by_hand(ai_out):
    later = ai_out["9_what_the_later_posts_change"]["f_when_tests_can_be_gamed"]
    new = ai_out["10_with_the_newer_engine"]

    # Loss of freedom is a class of its own, and naming it changes no figure.
    classes = dict(tuple(c) for c in new["a_harm_classes"])
    assert classes["loss_of_freedom"] == 3 and classes["integrity"] == 0
    named = new["a_freedom_as_its_own_harm"]
    assert "integrity" not in named["twelve_months"]
    assert named["twelve_months"]["loss_of_freedom"] == later["twelve_months"]["integrity"]
    assert named["ten_years"]["by_harm"]["loss_of_freedom"] == pytest.approx(
        later["ten_years"]["by_harm"]["integrity"], abs=0.01
    )
    breaches = [tuple(b) for b in new["e_breaches"]]
    assert ("Governments", "intangible:loss_of_freedom") in breaches
    assert ("Civilisation", "irreversible:loss_of_freedom") in breaches
    assert not [b for b in breaches if b[1].endswith(":integrity")]

    # Displacement raises backlash and lock-in; their own rates are as entered.
    assert new["b_displacement_waits_for"]["status"] == "accepted"
    for got in new["b_rates_a_year"].values():
        assert float(got["on_its_own"]) == pytest.approx(got["before"], abs=1e-6)
        assert float(got["after"]) > 1.15 * got["before"]
    raised = new["b_displacement_raises_them"]["ten_years"]
    for title in (
        "Backlash against AI turns to violence",
        "Hypergrowth locks wealth and power in with those who own the AI",
    ):
        assert raised["by_risk"][title] > 1.3 * named["ten_years"]["by_risk"][title]
    assert raised["by_harm"]["life_and_safety"] > named["ten_years"]["by_harm"]["life_and_safety"]

    # Pacing moves the drivers: arrival later, an autocracy likelier, and it
    # waits for the owner of the risks behind the driver it raises.
    assert new["c_pacing_waits_for"]["status"] == "pending"
    assert new["c_pacing_waits_for"]["still_needs"] == [{"scope": "Governments", "owner": "states"}]
    arrival, lead = (new["c_drivers"][d] for d in ("drv_powerful_ai", "drv_autocracy_ahead"))
    assert float(arrival["chance_in_a_year"]) < float(arrival["chance_in_a_year_without_pacing"])
    assert float(lead["chance_in_a_year"]) > float(lead["chance_in_a_year_without_pacing"])
    paced = new["c_pacing_delays_arrival"]["ten_years"]["powerful_ai_present_in_year"]
    unpaced = raised["powerful_ai_present_in_year"]
    assert paced["5"] < unpaced["5"] and paced["10"] > 0.9
    rates = new["c_rates_a_year"]
    none, by_hand, delay = (
        rates[k] for k in ("with_no_pacing", "as_step_9_entered_it", "as_a_delay_to_arrival")
    )
    # Entered by hand it reached two risks and raised a third. Entered on the
    # drivers it reaches the risks nobody named.
    assert by_hand["labour"] == none["labour"] and by_hand["bio"] == none["bio"]
    assert by_hand["power"] > none["power"]
    for key in ("autonomy", "botnet", "bio", "labour", "backlash"):
        assert delay[key] < none[key]

    # Tests are gamed less often than the flat 40% before arrival and more after.
    gamed = new["d_chance_tests_are_gamed"]
    assert gamed["this_year"]["tests_gamed"] < 0.4
    assert gamed["follows"][0]["chances_when_present"]["tests_gamed"] > 0.5
    autonomy = "AI systems act against humanity at scale"
    assert (
        new["d_gamed_tests_follow_arrival"]["ten_years"]["by_risk"][autonomy]
        >= new["c_pacing_delays_arrival"]["ten_years"]["by_risk"][autonomy]
    )
    top = dict(tuple(x) for x in new["e_money_view"]["top"])
    assert int(top["Labour displacement faster than people can adapt"].rstrip("%")) > 60


def test_the_quantum_stress_test_shows_what_its_write_up_claims():
    from examples import quantum_risk

    out = quantum_risk.main()

    def integrity(step):
        return {int(y): p for y, p in out[step]["by_harm"]["integrity"].items()}

    bare, news = (
        integrity("2_horizon_no_migration"),
        integrity("3_horizon_after_the_resource_estimate"),
    )
    planned, scanned = (
        integrity("4_horizon_with_migration_as_planned"),
        integrity("5_horizon_after_the_inventory_scan"),
    )
    # Its customers stand to lose more from the same events than the company does.
    first = out["1_twelve_months"]
    assert int(first["loss_to_others"]["tail"]) > int(first["tail_loss"])
    # Small this year, large over ten.
    assert bare[1] < 0.03 and bare[10] > 0.25
    # The machine, once it exists, goes on existing; ten years match the survey.
    exists = out["2_horizon_no_migration"]["crqc_exists_in_year"]
    assert 0.28 < exists["10"] < 0.49
    # Entered as a curve: next to nothing this year, most of it after year five.
    assert exists["1"] < 0.02 and exists["5"] < 0.15
    # Money has a horizon too: harvested traffic, and the loss in a later year.
    step = out["2_horizon_no_migration"]
    assert (
        step["harvested_traffic_read_within"]["10"]
        > 10 * step["harvested_traffic_read_within"]["1"]
    )
    assert int(step["expected_loss_in_year"]["10"]) > 5 * int(step["expected_loss_in_year"]["1"])
    assert int(out["4_horizon_with_migration_as_planned"]["tail_loss_in_year"]["10"]) < int(
        step["tail_loss_in_year"]["10"]
    )
    # Migration helps, and the part an inventory scan finds already done helps
    # now, in the 12-month figure, where the plan alone changed nothing.
    assert planned[10] < bare[10]
    assert scanned[1] < planned[1] and scanned[5] < planned[5]
    assert out["5_twelve_months_after_the_inventory_scan"]["integrity"] == scanned[1]
    assert scanned[10] == pytest.approx(planned[10], abs=0.03)

    # The deadline is a date: nothing before it, and the plan to retire the old
    # algorithms is what removes most of it.
    def licence(step):
        return out[step]["by_harm"]["licence_to_operate"]

    # Nothing before the end of 2029; after it, near certain if nothing is done.
    assert licence("2_horizon_no_migration")["1"] == 0
    assert licence("2_horizon_no_migration")["5"] > 0.4
    assert (
        licence("4_horizon_with_migration_as_planned")["10"]
        < 0.6 * licence("2_horizon_no_migration")["10"]
    )
    # The deadline comes before the machine probably does.
    assert licence("2_horizon_no_migration")["5"] > 5 * bare[5]
    # New key exchange protects new traffic only: five years on, most of what
    # was recorded before it is still readable, so the plan has barely helped.
    read = {
        k: out[k]["harvested_traffic_read_within"]
        for k in ("3_horizon_after_the_resource_estimate", "4_horizon_with_migration_as_planned")
    }
    unprotected, on_plan = read.values()
    assert on_plan["5"] > 0.6 * unprotected["5"]
    assert on_plan["10"] < 0.7 * unprotected["10"]
    # A plan lowers nothing today.
    assert out["4_twelve_months_with_the_plan"]["integrity"] == news[1]
    assert planned[1] == news[1] and planned[10] < news[10]
    assert [year for _, _, year in out["dated_changes"]] == [3, 4, 4, 4]
    # Inside one limit this year is not the whole story for the other.
    assert out["6_against_limits"]["state_this_year"]["intangible:licence_to_operate"] == "within"
    assert out["6_against_limits"]["over_what_the_limit_allows"]["integrity"]["10"] is True
