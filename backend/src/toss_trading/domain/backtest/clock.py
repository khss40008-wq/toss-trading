"""Replay confirmed snapshots in availability order; never feed future bars."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Callable
from uuid import UUID

from toss_trading.domain.backtest.execution import (
    BacktestTimingError, ExecutionOpportunity, next_open_execution,
)
from toss_trading.domain.market.models import MarketDataset
from toss_trading.domain.market.quality import validate_dataset
from toss_trading.domain.strategy.interface import (
    StrategyContext, StrategyDecision, StrategyEvaluator, evaluate_strategy,
)
from toss_trading.domain.strategy.version import StrategyVersion


@dataclass(frozen=True)
class PortfolioSnapshot:
    cash: Decimal
    position_quantity: Decimal

    def __post_init__(self) -> None:
        if (not isinstance(self.cash, Decimal) or not self.cash.is_finite() or self.cash < 0
                or not isinstance(self.position_quantity, Decimal)
                or not self.position_quantity.is_finite() or self.position_quantity < 0):
            raise BacktestTimingError("invalid backtest portfolio state")


@dataclass(frozen=True)
class BacktestStep:
    decision_at: datetime
    decision: StrategyDecision
    execution: ExecutionOpportunity | None
    blocked_reason: str | None


def run_backtest_clock(dataset: MarketDataset, *, symbol: str, instrument_id: UUID,
                       evaluator: StrategyEvaluator, version: StrategyVersion,
                       cash: Decimal, position_quantity: Decimal,
                       apply_execution: Callable[[ExecutionOpportunity, PortfolioSnapshot], PortfolioSnapshot] | None = None
                       ) -> tuple[BacktestStep, ...]:
    validate_dataset(dataset)
    if symbol not in dataset.symbols or version.market != dataset.market or version.interval != "1d":
        raise ValueError("strategy and synthetic dataset do not match")
    bars = tuple(bar for bar in dataset.candles if bar.symbol == symbol)
    steps = []
    portfolio = PortfolioSnapshot(cash, position_quantity)
    previous_state: tuple[tuple[str, str], ...] = ()
    for index, bar in enumerate(bars):
        context = StrategyContext(
            decision_at=bar.available_at, market=dataset.market,
            symbol=symbol, instrument_id=instrument_id, interval="1d",
            candles=bars[:index + 1], dataset_hash=dataset.content_hash,
            source_kind=dataset.source_kind,
            quality_version=dataset.generator_version,
            strategy_version=version, cash=portfolio.cash,
            position_quantity=portfolio.position_quantity, previous_state=previous_state,
        )
        decision = evaluate_strategy(evaluator, context)
        previous_state = decision.next_state
        upcoming = bars[index + 1] if index + 1 < len(bars) else None
        execution = next_open_execution(decision, bar.available_at, bar, upcoming)
        blocked_reason = "END_OF_DATA" if decision.action == "TARGET_WEIGHT" and upcoming is None else None
        steps.append(BacktestStep(bar.available_at, decision, execution, blocked_reason))
        if execution is not None:
            if apply_execution is None:
                raise BacktestTimingError("portfolio update callback required")
            updated = apply_execution(execution, portfolio)
            if not isinstance(updated, PortfolioSnapshot):
                raise BacktestTimingError("portfolio update must return a snapshot")
            portfolio = updated
    return tuple(steps)
