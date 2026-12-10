"""Hand-checkable moving-average crossings on synthetic daily bars only."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.strategy.interface import StrategyContext, evaluate_strategy
from toss_trading.domain.strategy.moving_average import (
    MovingAverageCrossStrategy, create_reference_version,
)
from toss_trading.domain.strategy.registry import StrategyRegistry


def _context(closes, *, short=2, long=3, omit_index=None):
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=len(closes), symbols=("SYN001",),
    )
    bars = tuple(
        replace(bar, open=Decimal(str(close)), high=Decimal(str(close)) + 1,
                low=Decimal(str(close)) - 1, close=Decimal(str(close)))
        for bar, close in zip(dataset.candles, closes)
    )
    if omit_index is not None:
        bars = bars[:omit_index] + bars[omit_index + 1:]
    return StrategyContext(
        decision_at=bars[-1].available_at, market="KRX", symbol="SYN001",
        instrument_id=uuid4(),
        interval="1d", candles=bars, dataset_hash=dataset.content_hash,
        source_kind="SYNTHETIC", quality_version="1",
        strategy_version=create_reference_version(
            strategy_id=uuid4(), version=1, short_window=short, long_window=long,
        ), cash=Decimal("100000"), position_quantity=Decimal("0"),
        previous_state=(),
    )


def test_equal_to_above_boundary_targets_full_weight():
    context = _context([3, 3, 3, 3, 6])
    # Buy and Hold on this hand-checkable close series is +100%; the SMA
    # produces only an end-of-series intent, never a same-close fill or return.
    assert context.candles[-1].close / context.candles[0].close - 1 == Decimal("1")
    registry = StrategyRegistry()
    registry.register("moving-average-cross", MovingAverageCrossStrategy())
    decision = registry.evaluate("moving-average-cross", context)
    assert decision.action == "TARGET_WEIGHT"
    assert decision.target_weight == Decimal("1")
    assert decision.instrument_id == context.instrument_id
    assert decision.reason_code == "MA_CROSS_UP"
    assert decision.reference_at == context.candles[-1].bar_end_at
    assert context.strategy_version.code_hash == "f2783647383c6f4b682b533e7e9c3d2e9699c625e782b77aeeb41cb8eb1b43d3"
    assert registry.evaluate("moving-average-cross", context) == decision


def test_equal_to_below_boundary_targets_zero_weight():
    decision = evaluate_strategy(MovingAverageCrossStrategy(), _context([6, 6, 6, 6, 3]))
    assert decision.action == "TARGET_WEIGHT"
    assert decision.target_weight == Decimal("0")
    assert decision.reason_code == "MA_CROSS_DOWN"


def test_no_cross_and_insufficient_history_hold():
    unchanged = evaluate_strategy(MovingAverageCrossStrategy(), _context([3, 3, 3, 3, 3]))
    assert unchanged.action == "HOLD"
    assert unchanged.reason_code == "NO_CROSS"
    short_history = evaluate_strategy(MovingAverageCrossStrategy(), _context([3, 3, 3]))
    assert short_history.action == "HOLD"
    assert short_history.reason_code == "INSUFFICIENT_HISTORY"


def test_missing_weekday_bar_holds_instead_of_interpolating():
    decision = evaluate_strategy(MovingAverageCrossStrategy(),
                                 _context([3, 3, 3, 3, 6], omit_index=2))
    assert decision.action == "HOLD"
    assert decision.reason_code == "DATA_GAP"


def test_weekend_is_not_a_data_gap_and_invalid_close_holds():
    weekend = evaluate_strategy(MovingAverageCrossStrategy(), _context([3, 3, 3, 3, 3, 3]))
    assert weekend.reason_code == "NO_CROSS"
    bad = evaluate_strategy(MovingAverageCrossStrategy(), _context([3, 3, 3, 3, 0]))
    assert bad.action == "HOLD"
    assert bad.reason_code == "INVALID_CLOSE"


def test_version_parameters_are_validated_and_pinned():
    with pytest.raises(ValueError):
        create_reference_version(strategy_id=uuid4(), version=1,
                                 short_window=3, long_window=3)
    first = _context([3, 3, 3, 3, 6], short=2, long=3)
    second = _context([3, 3, 3, 3, 6], short=3, long=4)
    assert first.strategy_version.parameters != second.strategy_version.parameters
    assert evaluate_strategy(MovingAverageCrossStrategy(), first).reason_code == "MA_CROSS_UP"
    assert evaluate_strategy(MovingAverageCrossStrategy(), second).reason_code == "MA_CROSS_UP"
