"""The worked examples run, and still show what their write-ups say."""

from examples import ai_risk


def test_the_ai_risk_stress_test_shows_what_its_write_up_claims():
    out = ai_risk.main()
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
    }
    # They are absent from the money view.
    assert {title for title, _ in out["7_money_view"]["top"]} == {
        "Labour displacement faster than people can adapt",
        "AI-led cyber attacks",
    }
    # A condition that stays makes the years add up to more, and the first
    # year is the same either way.
    fresh = out["8_horizon"]["each_year_a_fresh_draw"]["by_harm"]["life_and_safety"]
    stays = out["8_horizon"]["arrival_is_permanent"]["by_harm"]["life_and_safety"]
    assert fresh["1"] == stays["1"] == evidenced
    assert stays["10"] > 1.5 * fresh["10"]
