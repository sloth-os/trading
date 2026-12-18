"""Shipped strategy templates (design ``04-quant.md`` §8).

Each template is a complete, validated :class:`~app.quant.spec.StrategySpec`. They serve as starting
points in the editor, as documentation of the spec format and as examples for the AI strategy builder.
The universes are suggestions; a backtest or a bot can run a template on any symbols.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.quant.spec import StrategySpec


@dataclass(frozen=True, slots=True)
class Template:
    key: str
    title: str
    #: ``trend`` | ``mean_reversion`` | ``breakout`` | ``rotation`` | ``allocation``
    category: str
    #: One or two sentences on the idea and on when it tends to work or fail.
    summary: str
    spec: StrategySpec

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "category": self.category,
            "summary": self.summary,
            "spec": self.spec.model_dump(mode="json"),
        }


_LARGE_CAPS = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"]
_SECTORS = ["XLK", "XLF", "XLV", "XLE", "XLY", "XLP", "XLI", "XLU", "XLB"]


def _template(key: str, title: str, category: str, summary: str, spec: dict[str, Any]) -> Template:
    document = {"schema_version": 1, "name": title, "timeframe": "1d", **spec}
    return Template(key, title, category, summary, StrategySpec.model_validate(document))


TEMPLATES: tuple[Template, ...] = (
    _template(
        "sma_crossover",
        "SMA crossover",
        "trend",
        "Buys when a fast moving average crosses above a slow one and sells on the opposite cross. "
        "It rides long trends and loses small amounts repeatedly in sideways markets.",
        {
            "description": "Long while the fast simple moving average is above the slow one; a fixed stop limits "
            "the loss of each position.",
            "mode": "signals",
            "universe": _LARGE_CAPS,
            "params": {
                "fast": {"value": 20, "type": "int", "min": 5, "max": 50, "step": 5, "description": "fast SMA length"},
                "slow": {
                    "value": 100,
                    "type": "int",
                    "min": 60,
                    "max": 240,
                    "step": 20,
                    "description": "slow SMA length",
                },
            },
            "indicators": {"fast_ma": "sma(close, fast)", "slow_ma": "sma(close, slow)"},
            "signals": {
                "long_entry": "crossover(fast_ma, slow_ma)",
                "long_exit": "crossunder(fast_ma, slow_ma)",
                "rank_by": "roc(close, 60)",
            },
            "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
            "risk": {"stop_loss_pct": 0.1},
            "plots": ["fast_ma", "slow_ma"],
        },
    ),
    _template(
        "rsi_mean_reversion",
        "RSI mean reversion",
        "mean_reversion",
        "Buys short-term weakness inside a long-term uptrend and sells the rebound. Many small wins; the "
        "risk is a dip that keeps falling, which the stop and the time limit contain.",
        {
            "description": "Enters when RSI drops below the oversold level while the price is above its 200-day "
            "average; exits when RSI recovers, after a maximum holding time, or at the stop.",
            "mode": "signals",
            "universe": _LARGE_CAPS,
            "params": {
                "rsi_len": {"value": 4, "type": "int", "min": 2, "max": 14, "step": 2, "description": "RSI length"},
                "oversold": {
                    "value": 25,
                    "type": "float",
                    "min": 10,
                    "max": 35,
                    "step": 5,
                    "description": "RSI level that counts as oversold",
                },
                "exit_level": {
                    "value": 55,
                    "type": "float",
                    "min": 50,
                    "max": 70,
                    "step": 5,
                    "description": "RSI level at which the rebound is sold",
                },
            },
            "indicators": {"rsi_value": "rsi(close, rsi_len)", "trend_ma": "sma(close, 200)"},
            "signals": {
                "long_entry": "rsi_value < oversold and close > trend_ma",
                "long_exit": "rsi_value > exit_level",
                "rank_by": "-rsi_value",
            },
            "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
            "risk": {"stop_loss_pct": 0.08, "max_holding_bars": 10},
            "plots": ["trend_ma"],
        },
    ),
    _template(
        "bollinger_reversion",
        "Bollinger band reversion",
        "mean_reversion",
        "Buys a close below the lower Bollinger band and sells at the middle band. It profits from "
        "overreactions in ranging markets and suffers when a breakdown turns into a trend.",
        {
            "description": "Enters when the close crosses below the lower band and exits when it is back above "
            "the band's moving average.",
            "mode": "signals",
            "universe": _LARGE_CAPS,
            "params": {
                "length": {"value": 20, "type": "int", "min": 10, "max": 40, "step": 5, "description": "band length"},
                "width": {
                    "value": 2.0,
                    "type": "float",
                    "min": 1.5,
                    "max": 3.0,
                    "step": 0.25,
                    "description": "band width in standard deviations",
                },
            },
            "indicators": {
                "lower_band": "bb_lower(close, length, width)",
                "upper_band": "bb_upper(close, length, width)",
                "middle_band": "sma(close, length)",
            },
            "signals": {
                "long_entry": "crossunder(close, lower_band)",
                "long_exit": "close > middle_band",
                "rank_by": "-bb_pctb(close, length, width)",
            },
            "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
            "risk": {"stop_loss_pct": 0.07, "max_holding_bars": 20},
            "plots": ["lower_band", "middle_band", "upper_band"],
        },
    ),
    _template(
        "donchian_breakout",
        "Donchian breakout with ATR stop",
        "breakout",
        "Buys new highs of the entry channel and exits at new lows of a shorter channel, with a stop set "
        "by volatility and positions sized so each risks the same share of equity. Few large winners pay "
        "for many small losses.",
        {
            "description": "Classic channel breakout: enter above the highest high of the previous entry_len "
            "bars, exit below the lowest low of the previous exit_len bars, protective stop at 2.5 ATR.",
            "mode": "signals",
            "universe": _LARGE_CAPS,
            "params": {
                "entry_len": {
                    "value": 55,
                    "type": "int",
                    "min": 20,
                    "max": 100,
                    "step": 5,
                    "description": "breakout channel length",
                },
                "exit_len": {
                    "value": 20,
                    "type": "int",
                    "min": 10,
                    "max": 50,
                    "step": 5,
                    "description": "exit channel length",
                },
            },
            "indicators": {
                "entry_high": "lag(donchian_high(entry_len), 1)",
                "exit_low": "lag(donchian_low(exit_len), 1)",
            },
            "signals": {
                "long_entry": "close > entry_high",
                "long_exit": "close < exit_low",
                "rank_by": "roc(close, 60)",
            },
            "sizing": {"method": "risk_based", "risk_pct": 0.01, "max_positions": 5, "max_position_pct": 0.25},
            "risk": {"atr_stop_multiple": 2.5, "atr_period": 20},
            "plots": ["entry_high", "exit_low"],
        },
    ),
    _template(
        "macd_trend",
        "MACD trend",
        "trend",
        "Follows momentum turns: long when the MACD line crosses above its signal line in an uptrend, out "
        "on the opposite cross, with a trailing stop that locks in gains.",
        {
            "description": "MACD signal-line crossover filtered by the 200-day average, protected by a trailing stop.",
            "mode": "signals",
            "universe": _LARGE_CAPS,
            "params": {
                "fast": {"value": 12, "type": "int", "min": 6, "max": 18, "step": 3, "description": "fast EMA length"},
                "slow": {"value": 26, "type": "int", "min": 20, "max": 40, "step": 2, "description": "slow EMA length"},
                "smooth": {
                    "value": 9,
                    "type": "int",
                    "min": 5,
                    "max": 13,
                    "step": 2,
                    "description": "signal line length",
                },
            },
            "indicators": {
                "macd_line": "macd(close, fast, slow)",
                "signal_line": "macd_signal(close, fast, slow, smooth)",
                "trend_ma": "sma(close, 200)",
            },
            "signals": {
                "long_entry": "crossover(macd_line, signal_line) and close > trend_ma",
                "long_exit": "crossunder(macd_line, signal_line)",
                "rank_by": "macd_hist(close, fast, slow, smooth) / close",
            },
            "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
            "risk": {"trailing_stop_pct": 0.12},
            "plots": ["trend_ma"],
        },
    ),
    _template(
        "dual_momentum",
        "Dual momentum rotation",
        "rotation",
        "Once a month holds the asset with the strongest return over the lookback, but only if that return "
        "is positive; otherwise it moves to short-term bonds. It aims to sidestep long bear markets.",
        {
            "description": "Relative momentum picks the leader among equity regions, absolute momentum decides "
            "between it and the bond fallback.",
            "mode": "rebalance",
            "universe": ["SPY", "EFA", "EEM"],
            "params": {
                "lookback": {
                    "value": 126,
                    "type": "int",
                    "min": 63,
                    "max": 252,
                    "step": 21,
                    "description": "momentum lookback in bars",
                }
            },
            "indicators": {"momentum": "roc(close, lookback)"},
            "rebalance": {
                "schedule": "monthly",
                "filter": "momentum > 0",
                "rank_by": "momentum",
                "rank_order": "desc",
                "top_n": 1,
                "weighting": "equal",
                "cash_buffer": 0.02,
                "fallback_symbol": "SHY",
            },
        },
    ),
    _template(
        "sixty_forty",
        "60/40 portfolio",
        "allocation",
        "Holds 60 % stocks and 40 % bonds and restores the weights every quarter. The reference point any "
        "active strategy should beat after costs.",
        {
            "description": "Fixed-weight allocation rebalanced quarterly; positions that drifted less than two "
            "points are left alone.",
            "mode": "rebalance",
            "universe": ["SPY", "TLT"],
            "rebalance": {
                "schedule": "quarterly",
                "weighting": "fixed",
                "weights": {"SPY": 0.6, "TLT": 0.4},
                "cash_buffer": 0.01,
                "drift_threshold": 0.02,
            },
        },
    ),
    _template(
        "low_volatility_rotation",
        "Low-volatility rotation",
        "rotation",
        "Each month holds the calmest sectors, weighted inversely to their volatility. It usually falls "
        "less in sell-offs and lags in strong rallies.",
        {
            "description": "Ranks the sector funds by realized volatility, keeps the lowest three that trade "
            "above their 200-day average and weights them by inverse volatility.",
            "mode": "rebalance",
            "universe": _SECTORS,
            "params": {
                "vol_len": {
                    "value": 60,
                    "type": "int",
                    "min": 20,
                    "max": 120,
                    "step": 20,
                    "description": "volatility lookback in bars",
                }
            },
            "indicators": {"realized_vol": "volatility(close, vol_len)", "trend_ma": "sma(close, 200)"},
            "rebalance": {
                "schedule": "monthly",
                "filter": "close > trend_ma",
                "rank_by": "realized_vol",
                "rank_order": "asc",
                "top_n": 3,
                "weighting": "inverse_volatility",
                "vol_window": 60,
                "max_weight": 0.5,
                "cash_buffer": 0.02,
            },
        },
    ),
)

_BY_KEY = {template.key: template for template in TEMPLATES}


def get_template(key: str) -> Template:
    """The template with this key; ``KeyError`` names the available keys."""
    try:
        return _BY_KEY[key]
    except KeyError:
        raise KeyError(f"unknown template {key!r}; available: {', '.join(_BY_KEY)}") from None


def template_catalog() -> list[dict[str, Any]]:
    """All templates as JSON-ready documents (for the API and for LLM prompts)."""
    return [template.to_dict() for template in TEMPLATES]
