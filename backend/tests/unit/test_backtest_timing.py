"""Signals see available bars; backtest fills use a later eligible open."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.backtest.clock import PortfolioSnapshot, run_backtest_clock
from toss_trading.domain.backtest.execution import BacktestTimingError, next_open_execution
from toss_trading.domain.market.quality import DataQualityError, dataset_hash
from toss_trading.domain.strategy.interface import StrategyDecision
from toss_trading.domain.strategy.version import create_strategy_version


class FirstBarTarget:
    implementation_id = "timing-test-v1"
    code_hash = "a" * 64

    def __init__(self):
        self.snapshots = []

    def evaluate(self, context):
        self.snapshots.append((context.decision_at, context.candles))
        if len(context.candles) == 1:
            return StrategyDecision(
                action="TARGET_WEIGHT", symbol=context.symbol,
                instrument_id=context.instrument_id, target_weight=Decimal("1"),
                reason_code="TEST_SIGNAL", reference_at=context.candles[-1].bar_end_at,
                next_state=(),
            )
        return StrategyDecision(
            action="HOLD", symbol=None, instrument_id=None, target_weight=None,
            reason_code="NO_SIGNAL", reference_at=context.candles[-1].bar_end_at,
            next_state=(),
        )


class EveryBarTarget(FirstBarTarget):
    def evaluate(self, context):
        return StrategyDecision(
            action="TARGET_WEIGHT", symbol=context.symbol,
            instrument_id=context.instrument_id, target_weight=Decimal("1"),
            reason_code="TEST_SIGNAL", reference_at=context.candles[-1].bar_end_at,
            next_state=(),
        )


def _version():
    return create_strategy_version(
        strategy_id=uuid4(), version=1,
        implementation_id="timing-test-v1", code_hash="a" * 64,
        schema_version="1", market="KRX", interval="1d", parameters={},
    )


def _dataset(start=date(2026, 1, 5), sessions=3):
    return SyntheticMarketDataProvider().generate(
        seed=17, start=start, sessions=sessions, symbols=("SYN001",),
    )


def _apply_test_execution(opportunity, previous):
    if opportunity.target_weight == 1:
        return PortfolioSnapshot(cash=Decimal("0"),
                                 position_quantity=previous.position_quantity + previous.cash / opportunity.price)
    return PortfolioSnapshot(cash=previous.cash + previous.position_quantity * opportunity.price,
                             position_quantity=Decimal("0"))


def test_signal_never_fills_at_the_same_close_and_sees_no_future_bar():
    dataset = _dataset()
    evaluator = FirstBarTarget()
    instrument_id = uuid4()
    steps = run_backtest_clock(dataset, symbol="SYN001", instrument_id=instrument_id,
                               evaluator=evaluator, version=_version(),
                               cash=Decimal("100000"), position_quantity=Decimal("0"),
                               apply_execution=_apply_test_execution)
    first = steps[0]
    assert first.decision.action == "TARGET_WEIGHT"
    assert first.execution is not None
    assert first.execution.mode == "BACKTEST_ONLY"
    assert first.execution.instrument_id == instrument_id
    assert first.execution.fill_at == dataset.candles[1].bar_start_at
    assert first.execution.price == dataset.candles[1].open
    assert first.execution.fill_at > first.decision_at
    assert first.execution.fill_at != dataset.candles[0].bar_end_at
    assert [len(bars) for _, bars in evaluator.snapshots] == [1, 2, 3]
    assert all(all(bar.available_at <= decision_at for bar in bars)
               for decision_at, bars in evaluator.snapshots)


def test_no_next_bar_means_no_execution():
    steps = run_backtest_clock(_dataset(sessions=2), symbol="SYN001",
                               instrument_id=uuid4(), evaluator=EveryBarTarget(), version=_version(),
                               cash=Decimal("100000"), position_quantity=Decimal("0"),
                               apply_execution=_apply_test_execution)
    assert steps[-1].decision.action == "TARGET_WEIGHT"
    assert steps[-1].execution is None
    assert steps[-1].blocked_reason == "END_OF_DATA"


def test_weekend_waits_until_next_synthetic_session():
    dataset = _dataset(start=date(2026, 1, 9), sessions=2)  # Friday, Monday
    steps = run_backtest_clock(dataset, symbol="SYN001", instrument_id=uuid4(),
                               evaluator=FirstBarTarget(), version=_version(),
                               cash=Decimal("100000"), position_quantity=Decimal("0"),
                               apply_execution=_apply_test_execution)
    assert steps[0].execution.fill_at == dataset.candles[1].bar_start_at
    assert steps[0].execution.fill_at.date() > steps[0].decision_at.date()


def test_missing_or_closed_session_halts_before_signal():
    dataset = _dataset()
    missing = replace(dataset, candles=dataset.candles[:1] + dataset.candles[2:])
    missing = replace(missing, content_hash=dataset_hash(missing))
    with pytest.raises(DataQualityError):
        run_backtest_clock(missing, symbol="SYN001", instrument_id=uuid4(),
                           evaluator=FirstBarTarget(), version=_version(),
                           cash=Decimal("100000"), position_quantity=Decimal("0"),
                           apply_execution=_apply_test_execution)
    closed = replace(dataset, sessions=(dataset.sessions[0],
                                        replace(dataset.sessions[1], status="CLOSED"),
                                        dataset.sessions[2]))
    closed = replace(closed, content_hash=dataset_hash(closed))
    with pytest.raises(DataQualityError):
        run_backtest_clock(closed, symbol="SYN001", instrument_id=uuid4(),
                           evaluator=FirstBarTarget(), version=_version(),
                           cash=Decimal("100000"), position_quantity=Decimal("0"),
                           apply_execution=_apply_test_execution)


def test_direct_execution_refuses_same_bar_as_the_signal():
    dataset = _dataset(sessions=2)
    signal_bar = dataset.candles[0]
    decision = StrategyDecision(
        action="TARGET_WEIGHT", symbol="SYN001", instrument_id=uuid4(),
        target_weight=Decimal("1"), reason_code="TEST_SIGNAL",
        reference_at=signal_bar.bar_end_at, next_state=(),
    )
    with pytest.raises(BacktestTimingError):
        next_open_execution(decision, signal_bar.available_at, signal_bar, signal_bar)


def test_next_decision_receives_portfolio_after_previous_open_execution():
    class PortfolioAware(FirstBarTarget):
        def evaluate(self, context):
            if len(context.candles) == 1:
                return super().evaluate(context)
            self.snapshots.append((context.cash, context.position_quantity))
            return StrategyDecision(
                action="HOLD", symbol=None, instrument_id=None, target_weight=None,
                reason_code="POSITION_UPDATED" if context.position_quantity > 0 else "STALE_POSITION",
                reference_at=context.candles[-1].bar_end_at, next_state=(),
            )

    evaluator = PortfolioAware()

    def apply_execution(_opportunity, _previous):
        return PortfolioSnapshot(cash=Decimal("0"), position_quantity=Decimal("10"))

    steps = run_backtest_clock(
        _dataset(sessions=2), symbol="SYN001", instrument_id=uuid4(),
        evaluator=evaluator, version=_version(), cash=Decimal("100000"),
        position_quantity=Decimal("0"), apply_execution=apply_execution,
    )
    assert steps[1].decision.reason_code == "POSITION_UPDATED"
    assert evaluator.snapshots[-1] == (Decimal("0"), Decimal("10"))


def test_direct_execution_rejects_mismatched_symbol_or_weight():
    dataset = _dataset(sessions=2)
    first, second = dataset.candles
    valid = StrategyDecision(
        action="TARGET_WEIGHT", symbol="SYN001", instrument_id=uuid4(),
        target_weight=Decimal("1"), reason_code="TEST_SIGNAL",
        reference_at=first.bar_end_at, next_state=(),
    )
    with pytest.raises(BacktestTimingError):
        next_open_execution(replace(valid, symbol="OTHER"), first.available_at, first, second)
    with pytest.raises(BacktestTimingError):
        next_open_execution(replace(valid, target_weight=Decimal("2")), first.available_at, first, second)
