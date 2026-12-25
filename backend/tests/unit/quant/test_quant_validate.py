"""``validate_spec``: issue levels, JSON paths and messages a model can act on."""

from __future__ import annotations

import copy
import time
from typing import Any

import pytest

from app.quant import validate
from app.quant.spec import StrategySpec
from app.quant.validate import Issue, has_errors, validate_spec

GOOD: dict[str, Any] = {
    "schema_version": 1,
    "name": "Trend-filtered SMA crossover",
    "mode": "signals",
    "universe": ["AAPL", "MSFT", "NVDA"],
    "params": {
        "fast": {"value": 20, "type": "int", "min": 5, "max": 50, "step": 5},
        "slow": {"value": 100, "type": "int", "min": 60, "max": 250, "step": 25},
    },
    "indicators": {
        "fast_ma": "sma(close, fast)",
        "slow_ma": "sma(close, slow)",
        "market_up": {"symbol": "SPY", "expr": "close > sma(close, 200)"},
    },
    "signals": {
        "long_entry": "crossover(fast_ma, slow_ma) and market_up",
        "long_exit": "crossunder(fast_ma, slow_ma)",
        "rank_by": "roc(close, 60)",
    },
    "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
    "risk": {"stop_loss_pct": 0.08},
    "plots": ["fast_ma", "slow_ma"],
}


def issues_for(change, **kwargs) -> list[Issue]:
    spec = copy.deepcopy(GOOD)
    change(spec)
    return validate_spec(spec, **kwargs)


def find(issues: list[Issue], path: str) -> Issue:
    matches = [issue for issue in issues if issue.path == path]
    assert matches, f"no issue at {path}; got {[(i.level, i.path, i.message) for i in issues]}"
    return matches[0]


def test_a_clean_spec_has_no_issues_as_dict_and_as_model():
    assert validate_spec(GOOD) == []
    assert validate_spec(StrategySpec.model_validate(GOOD)) == []
    assert validate_spec(GOOD, known_symbols={"AAPL", "MSFT", "NVDA", "SPY"}) == []
    assert not has_errors([])


def test_schema_errors_carry_json_paths():
    def change(spec):
        spec["bogus"] = 1
        spec["mode"] = "signal"
        spec["universe"].append("aapl")
        spec["sizing"]["value"] = 3
        spec["risk"]["stop_loss_pct"] = 1.5
        spec["params"]["fast"]["foo"] = 1
        spec["indicators"]["broken"] = 5
        spec["indicators"]["market_up"] = {"symbol": "SPY"}
        spec["signals"]["exit"] = "close < 1"

    issues = issues_for(change)
    assert all(issue.level == "error" for issue in issues)
    assert "unknown field 'bogus'" in find(issues, "$.bogus").message
    assert "allowed fields: schema_version, name" in find(issues, "$.bogus").message
    assert "'signals' or 'rebalance'" in find(issues, "$.mode").message
    assert "not a valid symbol" in find(issues, "$.universe[3]").message
    assert find(issues, "$.sizing.value").message == "Input should be less than or equal to 100% (got 300%)"
    assert find(issues, "$.risk.stop_loss_pct").message == "Input should be less than 100% (got 150%)"
    assert "allowed fields: value, type, min, max, step, description" in find(issues, "$.params.fast.foo").message
    assert "expression string or an object" in find(issues, "$.indicators.broken").message
    assert "required field is missing" in find(issues, "$.indicators.market_up.expr").message
    assert "long_entry" in find(issues, "$.signals.exit").message  # lists the allowed rule names
    assert validate_spec([1, 2]) == [Issue("error", "$", "a strategy spec must be a JSON object")]


def test_limits_of_fractions_are_given_in_percent_and_those_of_amounts_as_they_are():
    def message(path, block, **values):
        return find(issues_for(lambda spec: spec[block].update(values)), path).message

    assert message("$.risk.stop_loss_pct", "risk", stop_loss_pct=-0.05) == "Input should be greater than 0% (got -5%)"
    assert "or equal to 1000% (got 1200%)" in message("$.risk.take_profit_pct", "risk", take_profit_pct=12)
    assert "less than 100% (got 800%)" in message("$.sizing.risk_pct", "sizing", method="risk_based", risk_pct=8)
    assert "than 0 (got -5)" in message("$.sizing.value", "sizing", method="fixed_notional", value=-5)
    assert "or equal to 50 (got 60)" in message("$.sizing.max_positions", "sizing", max_positions=60)
    capped = message("$.sizing.max_position_pct", "sizing", value=0.25, max_position_pct=0.125)
    assert capped.startswith("max_position_pct (12.5%) is below the position size (25%)")
    needed = find(issues_for(lambda spec: spec["sizing"].update(value=0.125, max_positions=10)), "$.sizing").message
    assert needed.startswith("10 positions of 12.5% of equity need 125% of equity")

    rebalance = {"schedule": "monthly", "weighting": "fixed", "weights": {"AAPL": 0.9, "MSFT": 0.7}, "max_weight": 1.5}
    allocation = issues_for(lambda spec: spec.update(mode="rebalance", rebalance=rebalance))
    assert find(allocation, "$.rebalance.max_weight").message == "Input should be less than or equal to 100% (got 150%)"
    del rebalance["max_weight"]
    allocation = issues_for(lambda spec: spec.update(mode="rebalance", rebalance=rebalance))
    assert find(allocation, "$.rebalance").message == "weights must sum to at most 100% (they sum to 160%)"


def test_spec_wide_rules_point_at_the_block_to_fix():
    assert "signals.long_entry" in find(issues_for(lambda s: s.pop("signals")), "$.signals").message
    assert find(issues_for(lambda s: s.update(mode="rebalance")), "$.rebalance").level == "error"
    assert "unknown indicators" in find(issues_for(lambda s: s["plots"].append("nope")), "$.plots").message
    too_many = {f"p{i}": {"value": 1} for i in range(21)}
    assert "at most 20" in find(issues_for(lambda s: s["params"].update(too_many)), "$.params").message
    assert "lower-case" in find(issues_for(lambda s: s["params"].update(Bad={"value": 1})), "$.params.Bad").message
    out_of_range = issues_for(lambda s: s["params"]["fast"].update(value=3))
    assert "below min" in find(out_of_range, "$.params.fast").message
    universe = [f"S{i}" for i in range(51)]
    assert "at most 50" in find(issues_for(lambda s: s.update(universe=universe)), "$.universe").message


def test_expression_errors_name_the_place_and_the_fix():
    def change(spec):
        spec["indicators"]["typo"] = "smaa(close, 3)"
        spec["indicators"]["open_paren"] = "sma(close"
        spec["indicators"]["zero_window"] = "sma(close, fast - 20)"
        spec["indicators"]["unsafe"] = "close.__class__"
        spec["signals"]["long_exit"] = "slow_ma > 1 and unknown_thing > 1"

    issues = issues_for(change)
    assert "did you mean 'sma'" in find(issues, "$.indicators.typo").message
    assert "never closed" in find(issues, "$.indicators.open_paren").message
    assert "at position" in find(issues, "$.indicators.open_paren").message
    window = find(issues, "$.indicators.zero_window").message
    assert "must be at least 1" in window and "sma()" in window
    assert find(issues, "$.indicators.unsafe").level == "error"
    unknown = find(issues, "$.signals.long_exit").message
    assert "unknown name 'unknown_thing'" in unknown and "fast_ma" in unknown  # lists what is known
    assert "$.indicators.market_up.expr" not in {issue.path for issue in issues}


def test_rule_types_are_checked():
    issues = issues_for(lambda s: s["signals"].update(long_entry="fast_ma - slow_ma", rank_by="close > 10"))
    entry = find(issues, "$.signals.long_entry")
    assert entry.level == "error" and "must be a condition" in entry.message and "comparison" in entry.message
    assert "if(cond, 1, 0)" in find(issues, "$.signals.rank_by").message
    constant = issues_for(lambda s: s["indicators"].update(level="fast + 1"))
    assert "declare constants under params" in find(constant, "$.indicators.level").message


def test_indicator_cycles_and_reserved_names():
    def cycle(spec):
        spec["indicators"]["a"] = "b + 1"
        spec["indicators"]["b"] = "c * 2"
        spec["indicators"]["c"] = "a - 1"
        spec["indicators"]["uses_cycle"] = "a + close"
        spec["indicators"]["myself"] = "myself + 1"

    issues = issues_for(cycle)
    assert "reference cycle (a → b → c → a)" in find(issues, "$.indicators.a").message
    assert "reference cycle (myself → myself)" in find(issues, "$.indicators.myself").message
    # The dependent indicator is not reported a second time; the cause is the cycle.
    assert "$.indicators.uses_cycle" not in {issue.path for issue in issues}

    reserved = issues_for(lambda s: s["params"].update(close={"value": 1}))
    assert "reserved name" in find(reserved, "$.params.close").message
    reserved = issues_for(lambda s: s["indicators"].update(sma="close * 2"))
    assert "rename the indicator" in find(reserved, "$.indicators.sma").message


def test_indicators_may_be_declared_in_any_order():
    def reorder(spec):
        spec["indicators"] = {
            "spread": "fast_ma - slow_ma",
            "fast_ma": "sma(close, fast)",
            "slow_ma": "sma(close, slow)",
        }
        spec["signals"] = {"long_entry": "crossover(spread, 0)", "long_exit": "crossunder(spread, 0)"}

    assert issues_for(reorder) == []


def test_an_empty_universe_asks_for_a_symbol():
    def change(spec):
        spec["universe"] = []

    assert find(issues_for(change), "$.universe").message == "choose at least one symbol"


def test_unknown_symbols_and_weight_keys():
    issues = issues_for(lambda s: None, known_symbols={"AAPL", "MSFT"})
    assert "unknown symbol 'NVDA'" in find(issues, "$.universe[2]").message
    assert "unknown symbol 'SPY'" in find(issues, "$.indicators.market_up.symbol").message

    allocation = {
        "name": "allocation",
        "mode": "rebalance",
        "universe": ["SPY", "TLT"],
        "rebalance": {"weighting": "fixed", "weights": {"SPY": 0.6, "GLD": 0.4}, "fallback_symbol": "SHY"},
        "risk": {"stop_loss_pct": 0.1},
    }
    issues = validate_spec(allocation, known_symbols={"SPY", "TLT", "GLD"})
    assert "not in the universe" in find(issues, "$.rebalance.weights.GLD").message
    assert find(issues, "$.rebalance.fallback_symbol").level == "error"
    ignored = find(issues, "$.risk")
    assert ignored.level == "warning" and "ignores stop_loss_pct" in ignored.message


def test_warnings_for_likely_mistakes():
    no_exit = issues_for(lambda s: (s["signals"].pop("long_exit"), s.pop("risk")))
    warning = find(no_exit, "$.signals.long_exit")
    assert warning.level == "warning" and "no exit rule and no protective stop" in warning.message
    assert not has_errors(no_exit)

    never = issues_for(lambda s: s["signals"].update(long_entry="fast_ma > slow_ma and fast_ma < slow_ma"))
    assert "never true on" in find(never, "$.signals.long_entry").message

    unused = issues_for(lambda s: s["params"].update(spare={"value": 3}))
    assert find(unused, "$.params.spare").level == "warning"

    edge = issues_for(lambda s: s["params"]["fast"].update(min=0))
    message = find(edge, "$.params.fast.min").message
    assert "fast = 0 (its minimum)" in message and "$.indicators.fast_ma" in message

    oversized = issues_for(lambda s: s["sizing"].update(value=0.5))
    assert "250%" in find(oversized, "$.sizing").message

    slow = issues_for(lambda s: s["params"]["slow"].update(value=900, max=900))
    assert "900 bars" in find(slow, "$.indicators").message

    constant = issues_for(lambda s: s["signals"].update(long_exit="fast < slow"))
    assert "always true" in find(constant, "$.signals.long_exit").message


def test_short_take_profit_of_100_percent_is_an_error():
    def change(spec):
        spec["signals"]["short_entry"] = "crossunder(fast_ma, slow_ma)"
        spec["risk"] = {"take_profit_pct": 1.5, "stop_loss_pct": 0.1}

    assert "short position cannot gain 100%" in find(issues_for(change), "$.risk.take_profit_pct").message


@pytest.mark.parametrize("field", ["long_entry", "long_exit", "rank_by"])
def test_every_rule_path_is_reported(field):
    issues = issues_for(lambda s: s["signals"].update({field: "close >"}))
    assert find(issues, f"$.signals.{field}").level == "error"


def test_the_dry_run_ends_after_its_time_budget(monkeypatch):
    # 200 rank windows of 2400 bars on 50 symbols: without a budget this valid spec took half a minute.
    monkeypatch.setattr(validate, "SAMPLE_SECONDS", 0.05)
    document = {
        "name": "slow",
        "universe": [f"S{i}" for i in range(50)],
        "indicators": {f"i{k}": " + ".join(f"pct_rank(close * {k + 1}.{j}, 2400)" for j in range(5)) for k in range(4)},
        "signals": {"long_entry": "i0 + i1 + i2 + i3 > 400", "long_exit": "i0 < 10"},
    }
    started = time.monotonic()
    issues = validate_spec(document)
    assert time.monotonic() - started < 5.0
    assert not has_errors(issues)
    assert any("take too long" in issue.message for issue in issues)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_numbers_of_a_spec_are_finite(value):
    document = {"name": "x", "universe": ["AAA"], "signals": {"long_entry": "close > p", "long_exit": "close < p"}}
    assert has_errors(validate_spec(document | {"params": {"p": {"value": 1, "max": value}}}))
    assert has_errors(
        validate_spec(
            document | {"params": {"p": {"value": 1}}, "sizing": {"method": "fixed_notional", "value": value}}
        )
    )
