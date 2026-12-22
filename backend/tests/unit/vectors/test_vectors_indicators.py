"""Test vectors for the indicators of the strategy language (docs/research/03, section 6.4).

The expected values were computed outside the platform with exact fractions from the published definitions.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from app.marketdata.types import date_to_epoch
from app.quant.expr import EvalContext, evaluate, parse_expression

NAN = float("nan")
HIGH = [10, 11, 12, 12, 13, 12, 11, 12, 14, 15]
LOW = [8, 9, 10, 10, 11, 10, 9, 9, 11, 13]
CLOSE = [9, 10, 11, 10, 12, 11, 9, 11, 14, 14]
VOLUME = [100, 120, 90, 110, 150, 130, 170, 140, 200, 160]

VECTORS: dict[str, list[float]] = {
    "ema(close, 3)": [NAN, NAN, 10, 10, 11, 11, 10, 21 / 2, 49 / 4, 105 / 8],
    "rma(close, 3)": [NAN, NAN, 10, 10, 32 / 3, 97 / 9, 275 / 27, 847 / 81, 2828 / 243, 9058 / 729],
    "rsi(close, 3)": [
        *[NAN] * 3,
        200 / 3,
        250 / 3,
        2000 / 33,
        100 / 3,
        12100 / 201,
        121300 / 1533,
        121300 / 1533,
    ],
    "true_range()": [2, 2, 2, 2, 3, 2, 2, 3, 3, 2],
    "atr(3)": [NAN, NAN, 2, 2, 7 / 3, 20 / 9, 58 / 27, 197 / 81, 637 / 243, 1760 / 729],
    "plus_di(3)": [*[NAN] * 3, 100 / 3, 100 / 3, 70 / 3, 1400 / 87, 13700 / 591, 76000 / 1911, 11245 / 264],
    "minus_di(3)": [*[NAN] * 3, 0, 0, 15, 750 / 29, 3000 / 197, 6000 / 637, 75 / 11],
    "adx(3)": [*[NAN] * 5, 1700 / 23, 287300 / 5037, 44.9268948693, 50.5186391327, 57.8134992966],
    "macd(close, 2, 3)": [NAN, NAN, 1 / 2, 1 / 6, 7 / 18, 7 / 54, -47 / 162, 17 / 243, 1769 / 2916, 8641 / 17496],
    "macd_signal(close, 2, 3, 2)": [
        *[NAN] * 3,
        1 / 3,
        10 / 27,
        17 / 81,
        -10 / 81,
        4 / 729,
        1777 / 4374,
        1355 / 2916,
    ],
    "stoch_k(3, 1)": [NAN, NAN, 75, 100 / 3, 200 / 3, 100 / 3, 0, 200 / 3, 100, 250 / 3],
    "stoch_k(3, 3)": [*[NAN] * 4, 175 / 3, 400 / 9, 100 / 3, 100 / 3, 500 / 9, 250 / 3],
    "stdev(close, 4)": [
        *[NAN] * 3,
        0.7071067812,
        0.8291561976,
        0.7071067812,
        1.1180339887,
        1.0897247359,
        1.7853571071,
        2.1213203436,
    ],
    "bb_upper(close, 4, 2)": [
        *[NAN] * 3,
        11.4142135624,
        12.4083123952,
        12.4142135624,
        12.7360679775,
        12.9294494718,
        14.8207142143,
        16.2426406871,
    ],
    "zscore(close, 4)": [
        *[NAN] * 3,
        0,
        1.5075567229,
        0,
        -1.3416407865,
        0.2294157339,
        1.5403080924,
        0.9428090416,
    ],
    "pct_rank(close, 5)": [*[NAN] * 4, 100, 62.5, 0, 62.5, 100, 87.5],
    "obv()": [0, 120, 210, 100, 250, 120, -50, 90, 290, 290],
    "supertrend_dir(3, 1)": [NAN, NAN, 1, 1, 1, 1, -1, -1, 1, 1],
}


def values(text: str, high: list[float], low: list[float], close: list[float], volume: list[float]) -> list[float]:
    columns = {"high": high, "low": low, "close": close, "volume": volume, "open": close}
    first = date_to_epoch(date(2024, 1, 1))
    context = EvalContext(
        **{name: np.asarray(column, dtype=np.float64) for name, column in columns.items()},
        ts=np.asarray([first + 86_400 * n for n in range(len(close))], dtype=np.int64),
    )
    return np.asarray(evaluate(parse_expression(text), context), dtype=np.float64).tolist()


@pytest.mark.parametrize("text", VECTORS)
def test_published_definitions(text: str) -> None:
    assert values(text, HIGH, LOW, CLOSE, VOLUME) == pytest.approx(VECTORS[text], rel=1e-9, abs=1e-9, nan_ok=True)


def test_numbers_printed_in_a_source() -> None:
    """StockCharts: a range from 100 to 110 gives %K 80 at a close of 108 and 30 at a close of 103."""
    assert values("stoch_k(1, 1)", [110, 110], [100, 100], [108, 103], [1, 1]) == pytest.approx([80, 30])


def test_conventions_where_implementations_differ() -> None:
    rising, still = [1.0, 2, 3, 4, 5], [5.0] * 5
    ones = [1.0] * 5
    assert values("rsi(close, 2)", rising, rising, rising, ones)[2:] == [100, 100, 100]  # no loss: 100
    assert np.isnan(values("rsi(close, 2)", still, still, still, ones)).all()  # never moved: undefined, not 50
    assert values("obv()", still, still, still, ones) == [0, 0, 0, 0, 0]  # starts at 0, not at the first volume
