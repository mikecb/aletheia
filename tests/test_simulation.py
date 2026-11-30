import math

import numpy as np
import pytest

from aletheia import inference, simulation
from aletheia.model import (
    Beliefs,
    Driver,
    DriverLink,
    GammaBelief,
    LogNormalBelief,
    Range,
    Settings,
)

S = Settings(trials=20_000)


def beliefs(freq=(0.1, 2.0), mag=(20_000, 600_000)):
    return Beliefs(
        frequency=inference.fit_gamma(Range(low=freq[0], high=freq[1])),
        magnitude=inference.fit_lognormal(Range(low=mag[0], high=mag[1]), 4),
    )


def test_the_same_inputs_give_the_same_trials():
    a = simulation.simulate_risk("r1", beliefs(), [], {}, S)
    b = simulation.simulate_risk("r1", beliefs(), [], {}, S)
    assert np.array_equal(a.loss, b.loss) and np.array_equal(a.events, b.events)


def test_different_risks_draw_independently():
    a = simulation.simulate_risk("r1", beliefs(), [], {}, S)
    b = simulation.simulate_risk("r2", beliefs(), [], {}, S)
    assert not np.array_equal(a.events, b.events)
    assert abs(np.corrcoef(a.loss, b.loss)[0, 1]) < 0.05


def test_expected_loss_matches_the_analytic_value():
    b = Beliefs(
        frequency=GammaBelief(shape=4, rate=2),  # mean 2 events a year
        magnitude=LogNormalBelief(mu=math.log(1000), tau2=0.01, sigma2=0.25),
    )
    t = simulation.simulate_risk("r", b, [], {}, Settings(trials=200_000))
    expected = 2 * math.exp(math.log(1000) + (0.25 + 0.01) / 2)
    assert t.loss.mean() == pytest.approx(expected, rel=0.02)
    assert t.events.mean() == pytest.approx(2, rel=0.02)


def test_a_shared_driver_makes_risks_move_together():
    driver = Driver(id="d", name="Recession", probability=0.2)
    on = {"d": simulation.simulate_driver(driver, {}, S)}
    assert on["d"].mean() == pytest.approx(0.2, abs=0.01)
    link = [DriverLink(driver_id="d", frequency_multiplier=8)]
    a = simulation.simulate_risk("r1", beliefs(), link, on, S)
    b = simulation.simulate_risk("r2", beliefs(), link, on, S)
    assert np.corrcoef(a.events, b.events)[0, 1] > 0.15
    assert a.events[on["d"]].mean() > 4 * a.events[~on["d"]].mean()


def test_lower_frequency_never_adds_events_in_any_trial():
    high = simulation.simulate_risk("r", beliefs(), [], {}, S)
    quiet = inference.update(beliefs(), "frequency", {"events": 0, "years": 5})
    low = simulation.simulate_risk("r", quiet, [], {}, S)
    assert (low.events <= high.events).all()
    assert (low.loss <= high.loss + 1e-9).all()


def test_uncertainty_fattens_the_tail():
    sure = Beliefs(
        frequency=GammaBelief(shape=400, rate=400),
        magnitude=LogNormalBelief(mu=10, tau2=1e-6, sigma2=0.5),
    )
    unsure = Beliefs(
        frequency=GammaBelief(shape=1, rate=1),
        magnitude=LogNormalBelief(mu=10, tau2=0.5, sigma2=0.5),
    )
    a = simulation.simulate_risk("r", sure, [], {}, S)
    b = simulation.simulate_risk("r", unsure, [], {}, S)
    assert simulation.tail_loss(b.loss, S) > 1.5 * simulation.tail_loss(a.loss, S)


def test_intangible_risk_counts_events_only():
    t = simulation.simulate_risk("r", Beliefs(frequency=GammaBelief(shape=1, rate=20)), [], {}, S)
    assert t.loss is None
    assert 0.02 < (t.events > 0).mean() < 0.08


def test_tail_is_the_mean_of_the_worst_five_percent():
    loss = np.arange(100, dtype=float)
    assert simulation.tail_loss(loss, Settings(trials=100)) == pytest.approx(97.0)
