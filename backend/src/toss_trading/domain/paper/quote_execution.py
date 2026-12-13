"""Evaluate a virtual limit against a later observation of the last trade."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from toss_trading.domain.risk.dry_run import TradingWindow


class PriceObservation(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def observed_at(self) -> datetime: ...

    @property
    def price(self) -> Decimal: ...


@dataclass(frozen=True)
class QuotePaperOrder:
    symbol: str
    side: str
    limit_price: Decimal
    submitted_at: datetime


@dataclass(frozen=True)
class QuoteDecision:
    code: str
    simulated_price: Decimal | None = None


def evaluate_quote(order: QuotePaperOrder, quote: PriceObservation, session: TradingWindow,
                   *, now: datetime, max_age_seconds: int) -> QuoteDecision:
    """Use the order's limit as conservative paper price, never infer executable liquidity."""
    times = (order.submitted_at, quote.observed_at, session.opens_at, session.closes_at, now)
    if (any(not isinstance(value, datetime) or value.utcoffset() is None for value in times)
            or type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 300):
        return QuoteDecision("INVALID_TIMING")
    if (order.side not in ("BUY", "SELL")
            or any(not isinstance(value, Decimal) or not value.is_finite() or value <= 0
                   for value in (order.limit_price, quote.price))):
        return QuoteDecision("INVALID_ORDER_OR_PRICE")
    if quote.symbol != order.symbol:
        return QuoteDecision("SYMBOL_MISMATCH")
    if quote.observed_at > now:
        return QuoteDecision("QUOTE_IN_FUTURE")
    if (session.is_open is not True
            or not session.opens_at <= order.submitted_at <= now < session.closes_at):
        return QuoteDecision("OUTSIDE_SESSION")
    if quote.observed_at <= order.submitted_at:
        return QuoteDecision("QUOTE_NOT_LATER_THAN_ORDER")
    if (now - quote.observed_at).total_seconds() > max_age_seconds:
        return QuoteDecision("QUOTE_STALE")
    crosses = quote.price <= order.limit_price if order.side == "BUY" else quote.price >= order.limit_price
    return QuoteDecision("PAPER_MATCH", order.limit_price) if crosses else QuoteDecision("LIMIT_NOT_REACHED")
