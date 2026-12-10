"""A modeled next-open execution opportunity, never a Paper or broker fill."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from toss_trading.domain.market.models import Candle
from toss_trading.domain.strategy.interface import StrategyDecision


class BacktestTimingError(ValueError):
    """No safe execution chronology can be established."""


@dataclass(frozen=True)
class ExecutionOpportunity:
    mode: str
    instrument_id: UUID
    target_weight: Decimal
    signal_at: datetime
    signal_bar_end_at: datetime
    fill_at: datetime
    price: Decimal


def next_open_execution(decision: StrategyDecision, decision_at: datetime,
                        signal_bar: Candle, next_bar: Candle | None) -> ExecutionOpportunity | None:
    if decision.action != "TARGET_WEIGHT":
        return None
    if next_bar is None:
        return None
    if (not isinstance(decision.instrument_id, UUID)
            or decision.symbol != signal_bar.symbol
            or not isinstance(decision.target_weight, Decimal)
            or not decision.target_weight.is_finite()
            or not Decimal("0") <= decision.target_weight <= Decimal("1")
            or signal_bar.available_at > decision_at
            or next_bar.symbol != signal_bar.symbol
            or next_bar.bar_start_at <= decision_at
            or next_bar.bar_start_at <= signal_bar.bar_end_at
            or next_bar.session_date <= signal_bar.session_date
            or not isinstance(next_bar.open, Decimal) or next_bar.open <= 0
            or next_bar.quality_status != "OK"):
        raise BacktestTimingError("unsafe next-open execution")
    return ExecutionOpportunity(
        mode="BACKTEST_ONLY", instrument_id=decision.instrument_id,
        target_weight=decision.target_weight, signal_at=decision_at,
        signal_bar_end_at=signal_bar.bar_end_at,
        fill_at=next_bar.bar_start_at, price=next_bar.open,
    )
