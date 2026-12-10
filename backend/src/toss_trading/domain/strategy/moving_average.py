"""Reference daily close SMA crossing; targets are intentions, never orders."""

import hashlib
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from toss_trading.domain.strategy.interface import StrategyContext, StrategyDecision
from toss_trading.domain.strategy.version import StrategyVersion, create_strategy_version

IMPLEMENTATION_ID = "moving-average-cross-v1"


def _source_hash() -> str:
    source = Path(__file__).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(source).hexdigest()


CODE_HASH = _source_hash()


def create_reference_version(*, strategy_id: UUID, version: int,
                             short_window: int, long_window: int) -> StrategyVersion:
    if (isinstance(short_window, bool) or isinstance(long_window, bool)
            or not isinstance(short_window, int) or not isinstance(long_window, int)
            or not 1 <= short_window < long_window <= 250):
        raise ValueError("invalid moving average windows")
    return create_strategy_version(
        strategy_id=strategy_id, version=version,
        implementation_id=IMPLEMENTATION_ID, code_hash=CODE_HASH,
        schema_version="1", market="KRX", interval="1d",
        parameters={"short_window": short_window, "long_window": long_window},
    )


def _next_weekday(day):
    next_day = day + timedelta(days=1)
    while next_day.weekday() >= 5:
        next_day += timedelta(days=1)
    return next_day


class MovingAverageCrossStrategy:
    implementation_id = IMPLEMENTATION_ID
    code_hash = CODE_HASH

    def evaluate(self, context: StrategyContext) -> StrategyDecision:
        bars = context.candles
        reference = bars[-1].bar_end_at if bars else None

        def hold(reason: str) -> StrategyDecision:
            return StrategyDecision(
                action="HOLD", symbol=None, instrument_id=None, target_weight=None,
                reason_code=reason, reference_at=reference,
                next_state=context.previous_state,
            )

        short = context.strategy_version.parameter("short_window")
        long = context.strategy_version.parameter("long_window")
        if (isinstance(short, bool) or isinstance(long, bool)
                or not isinstance(short, int) or not isinstance(long, int)
                or not 1 <= short < long <= 250):
            raise ValueError("invalid moving average windows")
        if any(_next_weekday(left.session_date) != right.session_date
               for left, right in zip(bars, bars[1:])):
            return hold("DATA_GAP")
        if any(not isinstance(bar.close, Decimal) or not bar.close.is_finite()
               or bar.close <= 0 for bar in bars):
            return hold("INVALID_CLOSE")
        if len(bars) < long + 1:
            return hold("INSUFFICIENT_HISTORY")

        closes = [bar.close for bar in bars]
        prior_short = sum(closes[-short - 1:-1], Decimal(0))
        prior_long = sum(closes[-long - 1:-1], Decimal(0))
        latest_short = sum(closes[-short:], Decimal(0))
        latest_long = sum(closes[-long:], Decimal(0))
        prior_relation = prior_short * long - prior_long * short
        latest_relation = latest_short * long - latest_long * short
        if prior_relation <= 0 < latest_relation:
            return StrategyDecision(
                action="TARGET_WEIGHT", symbol=context.symbol,
                instrument_id=context.instrument_id,
                target_weight=Decimal("1"), reason_code="MA_CROSS_UP",
                reference_at=reference, next_state=context.previous_state,
            )
        if prior_relation >= 0 > latest_relation:
            return StrategyDecision(
                action="TARGET_WEIGHT", symbol=context.symbol,
                instrument_id=context.instrument_id,
                target_weight=Decimal("0"), reason_code="MA_CROSS_DOWN",
                reference_at=reference, next_state=context.previous_state,
            )
        return hold("NO_CROSS")
