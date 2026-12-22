"""Numbers printed in the papers on backtest overfitting (docs/research/03, section 6.5)."""

from __future__ import annotations

import math

import pytest

from app.quant.metrics import SharpeMoments, expected_max_sharpe, psr_from_moments


@pytest.mark.parametrize(
    ("trials", "skew", "kurtosis", "expected"), [(100, -3, 10, 0.9004), (46, -3, 10, 0.9505), (88, 0, 3, 0.9505)]
)
def test_the_example_of_the_deflated_sharpe_paper(trials: int, skew: float, kurtosis: float, expected: float) -> None:
    """Bailey and Lopez de Prado (2014): annual Sharpe ratio 2.5 on 1,250 days, 250 a year, variance 1/2."""
    hurdle = expected_max_sharpe(trials, 0.5 / 250)
    if trials == 100:
        assert hurdle == pytest.approx(0.1132, abs=5e-5)
    moments = SharpeMoments(sharpe=2.5 / math.sqrt(250), count=1250, skew=skew, kurtosis=kurtosis)
    assert psr_from_moments(moments, hurdle) == pytest.approx(expected, abs=5e-5)


@pytest.mark.parametrize(("trials", "years"), [(45, 5), (7, 2)])
def test_the_examples_of_the_minimum_backtest_length(trials: int, years: int) -> None:
    """Bailey, Borwein, Lopez de Prado and Zhu (2014): that many tries without any skill reach an annual Sharpe
    ratio of about 1 in that many years."""
    assert expected_max_sharpe(trials, 1 / years) == pytest.approx(1.0, abs=0.02)


def test_without_a_search_the_ratio_is_not_deflated() -> None:
    assert expected_max_sharpe(1, 0.5) == 0.0
