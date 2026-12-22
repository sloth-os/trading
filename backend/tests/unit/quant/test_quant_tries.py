"""The Sharpe ratio that the best of many worthless strategies shows by luck."""

from __future__ import annotations

import math

import numpy as np
import pytest

from app.quant.metrics import SharpeMoments, compute_metrics, expected_max_sharpe, psr_from_moments, sharpe_ratio
from app.quant.tries import SearchEvidence, luck_among, luck_of_run

DAY = 86_400


def test_the_yardstick_of_a_run_is_what_the_best_of_many_random_strategies_reaches() -> None:
    days, tries = 500, 40
    returns = np.random.default_rng(11).normal(0.0, 0.01, (400, tries, days))
    ratios = returns.mean(axis=2) / returns.std(axis=2, ddof=1) * math.sqrt(252)
    luck = luck_of_run({"sharpe": 0.7, "bars": days + 1, "periods_per_year": 252}, tries)
    assert luck is not None and (luck.days, luck.sharpe, luck.spread) == (days, 0.7, "sampling")
    assert luck.lucky_sharpe == pytest.approx(float(ratios.max(axis=1).mean()), rel=0.04)


def test_the_yardstick_of_a_run_grows_with_the_tries_and_shrinks_with_the_days() -> None:
    def lucky(tries: int, days: int) -> float:
        luck = luck_of_run({"sharpe": 1.0, "bars": days + 1, "periods_per_year": 252}, tries)
        assert luck is not None
        return luck.lucky_sharpe

    assert lucky(1, 252) == 0.0
    assert 0 < lucky(2, 252) < lucky(20, 252) < lucky(200, 252)
    assert lucky(20, 2520) < lucky(20, 252)


def test_a_run_without_a_sharpe_ratio_has_no_yardstick() -> None:
    rng = np.random.default_rng(1)
    equity = 100 * np.cumprod(1 + rng.normal(0, 0.01, 21))
    stamps = np.arange(21) * DAY
    assert luck_of_run(compute_metrics(stamps, equity).to_dict(), 5) is not None
    assert luck_of_run(compute_metrics(stamps[:20], equity[:20]).to_dict(), 5) is None  # 19 daily returns
    assert luck_of_run(compute_metrics(stamps, np.full(21, 100.0)).to_dict(), 5) is None  # never traded
    assert luck_of_run({}, 5) is None


def test_a_search_is_deflated_by_the_earlier_tries_too() -> None:
    moments = SharpeMoments(sharpe=0.08, count=1000, skew=-0.3, kurtosis=5.0)
    evidence = SearchEvidence.of(50, moments, 252, [0.0, 0.02, 0.05, 0.08])
    assert evidence.variance == pytest.approx(float(np.var([0.0, 0.02, 0.05, 0.08], ddof=1)))
    for earlier in (0, 450):
        hurdle = expected_max_sharpe(50 + earlier, evidence.variance or 0)
        assert evidence.deflated_sharpe(earlier) == psr_from_moments(moments, hurdle)
        luck = evidence.luck(earlier)
        assert luck is not None and (luck.days, luck.spread) == (1000, "search")
        assert luck.lucky_sharpe == pytest.approx(hurdle * math.sqrt(252))
        assert luck.sharpe == pytest.approx(0.08 * math.sqrt(252))
    alone, later = evidence.deflated_sharpe(0), evidence.deflated_sharpe(450)
    assert alone is not None and later is not None and later < alone


def test_a_search_with_one_parameter_set_uses_the_sampling_error() -> None:
    moments = SharpeMoments(sharpe=0.08, count=1000, skew=0.0, kurtosis=3.0)
    evidence = SearchEvidence.of(1, moments, 252, [0.08])
    assert evidence.deflated_sharpe(0) is None  # a single try needs no correction
    assert evidence.deflated_sharpe(9) == psr_from_moments(moments, expected_max_sharpe(10, 1 / 999))
    luck = evidence.luck(9)
    assert luck is not None and luck.spread == "sampling"
    assert SearchEvidence.of(5, None, 252, [0.1, 0.2]).luck(3) is None


def test_the_yardstick_of_an_older_report_comes_from_its_annual_ratios() -> None:
    ratios = [1.2, 0.4, -0.3, 0.9]
    luck = luck_among(ratios, 1.2, 100)
    assert luck is not None and luck.days is None
    assert luck.lucky_sharpe == pytest.approx(expected_max_sharpe(100, float(np.var(ratios, ddof=1))))
    assert luck_among([1.2], 1.2, 100) is None


def test_the_achieved_ratio_is_the_one_of_the_report() -> None:
    rng = np.random.default_rng(5)
    returns = rng.normal(0.0005, 0.01, 300)
    equity = 100 * np.cumprod(np.concatenate(([1.0], 1 + returns)))
    metrics = compute_metrics(np.arange(301) * DAY, equity, periods=252).to_dict()
    luck = luck_of_run(metrics, 10)
    assert luck is not None and luck.days == 300
    assert luck.sharpe == pytest.approx(sharpe_ratio(returns, 252), abs=1e-5)


def test_equal_results_do_not_say_that_luck_achieves_nothing() -> None:
    """Three parameter sets that trade alike have no spread; the 500 tries before them still count."""
    moments = SharpeMoments(sharpe=0.0867, count=369, skew=0.2, kurtosis=4.5)
    evidence = SearchEvidence.of(3, moments, 365, [0.0867] * 3)
    for earlier in (0, 500):
        luck = evidence.luck(earlier)
        hurdle = expected_max_sharpe(3 + earlier, 1 / 368)
        assert luck is not None and luck.spread == "sampling"
        assert luck.lucky_sharpe == pytest.approx(hurdle * math.sqrt(365))
        assert evidence.deflated_sharpe(earlier) == psr_from_moments(moments, hurdle)
    assert luck_among([1.2, 1.2, 1.2], 1.2, 500) is None  # an older report does not tell the number of days
