"""A short/long moving-average cross over transient, observed market prices."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext
from enum import StrEnum


class QuoteSignal(StrEnum):
    HOLD = "HOLD"
    ENTER = "ENTER"
    EXIT = "EXIT"


@dataclass(frozen=True)
class QuotePoint:
    symbol: str
    price: Decimal
    observed_at: datetime
    received_at: datetime


@dataclass(frozen=True)
class QuoteCrossDecision:
    signal: QuoteSignal
    code: str


def evaluate_quote_cross(points: tuple[QuotePoint, ...], *, symbol: str, now: datetime,
                         session_open: datetime, session_close: datetime, short_window: int,
                         long_window: int, max_gap_seconds: int) -> QuoteCrossDecision:
    """Use only same-session observations received by decision time."""
    def hold(code: str) -> QuoteCrossDecision:
        return QuoteCrossDecision(QuoteSignal.HOLD, code)

    if (any(type(value) is not int for value in (short_window, long_window, max_gap_seconds))
            or not 1 <= short_window < long_window <= 250 or not 1 <= max_gap_seconds <= 300):
        raise ValueError("invalid quote cross windows")
    if any(stamp.utcoffset() is None for stamp in (now, session_open, session_close)):
        raise ValueError("quote cross requires timezone-aware times")
    if not session_open <= now < session_close:
        return hold("OUTSIDE_SESSION")
    window = points[-long_window - 1:]
    for point in window:
        if point.symbol != symbol:
            return hold("SYMBOL_MISMATCH")
        if not isinstance(point.price, Decimal) or not point.price.is_finite() or point.price <= 0:
            return hold("INVALID_PRICE")
        if (point.observed_at.utcoffset() is None or point.received_at.utcoffset() is None
                or not session_open <= point.observed_at <= point.received_at <= now):
            return hold("DATA_NOT_AVAILABLE")
    for left, right in zip(window, window[1:]):
        if right.observed_at <= left.observed_at or right.received_at < left.received_at:
            return hold("DATA_NOT_ORDERED")
        if (right.observed_at - left.observed_at).total_seconds() > max_gap_seconds:
            return hold("DATA_GAP")
    if len(window) < long_window + 1:
        return hold("INSUFFICIENT_HISTORY")
    if (now - window[-1].observed_at).total_seconds() > min(30, max_gap_seconds):
        return hold("DATA_STALE")

    prices = tuple(point.price for point in window)
    with localcontext(Context(prec=38)):
        before = sum(prices[-short_window - 1:-1]) * long_window - sum(prices[:-1]) * short_window
        current = sum(prices[-short_window:]) * long_window - sum(prices[1:]) * short_window
    if before <= 0 < current:
        return QuoteCrossDecision(QuoteSignal.ENTER, "MA_CROSS_UP")
    if before >= 0 > current:
        return QuoteCrossDecision(QuoteSignal.EXIT, "MA_CROSS_DOWN")
    return hold("NO_CROSS")
