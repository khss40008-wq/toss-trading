"""Backtest summary from an immutable equity curve and closed trades."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext, ROUND_HALF_EVEN


@dataclass(frozen=True)
class EquityPoint:
    at: datetime
    equity: Decimal


@dataclass(frozen=True)
class ClosedTrade:
    net_pnl: Decimal


@dataclass(frozen=True)
class BacktestMetrics:
    total_return: Decimal
    cagr: Decimal | None
    max_drawdown: Decimal
    win_rate: Decimal | None
    closed_trade_count: int


def calculate_metrics(points: tuple[EquityPoint, ...],
                      trades: tuple[ClosedTrade, ...]) -> BacktestMetrics:
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        return _calculate_metrics(points, trades)


def _calculate_metrics(points: tuple[EquityPoint, ...],
                       trades: tuple[ClosedTrade, ...]) -> BacktestMetrics:
    if not points:
        raise ValueError("equity curve is empty")
    previous_at = None
    for point in points:
        if (point.at.tzinfo is None or not isinstance(point.equity, Decimal)
                or not point.equity.is_finite() or point.equity < 0
                or previous_at is not None and point.at <= previous_at):
            raise ValueError("invalid equity curve")
        previous_at = point.at
    if points[0].equity <= 0:
        raise ValueError("initial equity must be positive")
    if any(not isinstance(trade.net_pnl, Decimal) or not trade.net_pnl.is_finite() for trade in trades):
        raise ValueError("invalid closed trade")
    peak = points[0].equity
    mdd = Decimal("0")
    for point in points:
        peak = max(peak, point.equity)
        mdd = max(mdd, (peak - point.equity) / peak)
    total_return = points[-1].equity / points[0].equity - Decimal("1")
    seconds = Decimal(str((points[-1].at - points[0].at).total_seconds()))
    if seconds == 0:
        cagr = None
    elif points[-1].equity == 0:
        cagr = Decimal("-1")
    else:
        years = seconds / Decimal("31536000")
        cagr = (points[-1].equity / points[0].equity) ** (Decimal("1") / years) - Decimal("1")
    win_rate = (Decimal(sum(trade.net_pnl > 0 for trade in trades)) / Decimal(len(trades))) if trades else None
    return BacktestMetrics(total_return, cagr, mdd, win_rate, len(trades))
