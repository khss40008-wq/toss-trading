"""Pure strategy input/output contract; decisions never represent orders."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from toss_trading.domain.market.models import Candle
from toss_trading.domain.strategy.version import StrategyVersion


class StrategyContractError(ValueError):
    """A strategy input or output violates its pure decision contract."""


class FutureDataError(StrategyContractError):
    """A snapshot was not available by decision time."""


@dataclass(frozen=True)
class StrategyContext:
    decision_at: datetime
    market: str
    symbol: str
    instrument_id: UUID
    interval: str
    candles: tuple[Candle, ...]
    dataset_hash: str
    source_kind: str
    quality_version: str
    strategy_version: StrategyVersion
    cash: Decimal
    position_quantity: Decimal
    previous_state: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class StrategyDecision:
    action: str
    symbol: str | None
    instrument_id: UUID | None
    target_weight: Decimal | None
    reason_code: str
    reference_at: datetime | None
    next_state: tuple[tuple[str, str], ...]


class StrategyEvaluator(Protocol):
    implementation_id: str
    code_hash: str

    def evaluate(self, context: StrategyContext) -> StrategyDecision: ...


def evaluate_strategy(evaluator: StrategyEvaluator, context: StrategyContext) -> StrategyDecision:
    if (context.decision_at.tzinfo is None or not isinstance(context.instrument_id, UUID)
            or context.market != context.strategy_version.market
            or context.interval != context.strategy_version.interval
            or evaluator.implementation_id != context.strategy_version.implementation_id
            or evaluator.code_hash != context.strategy_version.code_hash
            or context.source_kind != "SYNTHETIC" or not context.quality_version
            or len(context.dataset_hash) != 64
            or not isinstance(context.candles, tuple)
            or not isinstance(context.previous_state, tuple)
            or not isinstance(context.cash, Decimal) or not context.cash.is_finite()
            or context.cash < 0 or not isinstance(context.position_quantity, Decimal)
            or not context.position_quantity.is_finite() or context.position_quantity < 0):
        raise StrategyContractError("invalid strategy context")
    previous_end = None
    for bar in context.candles:
        if bar.available_at.tzinfo is None or bar.bar_end_at.tzinfo is None:
            raise StrategyContractError("invalid candle time")
        if bar.available_at > context.decision_at:
            raise FutureDataError("snapshot unavailable at decision time")
        if (bar.symbol != context.symbol or bar.quality_status != "OK"
                or (previous_end is not None and bar.bar_end_at <= previous_end)):
            raise StrategyContractError("invalid strategy snapshot")
        previous_end = bar.bar_end_at
    decision = evaluator.evaluate(context)
    if (not isinstance(decision, StrategyDecision) or not decision.reason_code
            or not isinstance(decision.next_state, tuple)
            or (decision.reference_at is not None and
                (decision.reference_at.tzinfo is None or decision.reference_at > context.decision_at
                 or decision.reference_at not in {bar.bar_end_at for bar in context.candles}))):
        raise StrategyContractError("invalid strategy decision")
    if decision.action == "HOLD":
        if (decision.symbol is not None or decision.instrument_id is not None
                or decision.target_weight is not None):
            raise StrategyContractError("HOLD cannot carry a target")
    elif decision.action == "TARGET_WEIGHT":
        if (decision.symbol != context.symbol
                or decision.instrument_id != context.instrument_id
                or not isinstance(decision.target_weight, Decimal)
                or not decision.target_weight.is_finite()
                or not Decimal("0") <= decision.target_weight <= Decimal("1")):
            raise StrategyContractError("invalid target weight")
    else:
        raise StrategyContractError("unsupported strategy action")
    return decision
