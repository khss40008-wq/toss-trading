"""Bounded, on-demand Paper preview based on Toss market reads."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Lock
from time import monotonic
from typing import Callable, Protocol

from toss_trading.adapters.toss.probe import DomesticQuote, ProbeBlocked, validate_domestic_quote
from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.domain.paper.quote_execution import QuoteDecision, QuotePaperOrder, evaluate_quote
from toss_trading.domain.risk.dry_run import TradingWindow

_KST = timezone(timedelta(hours=9))
_MIN_REQUEST_INTERVAL = 2
_MAX_QUOTE_AGE = 30


class MarketReads(Protocol):
    def domestic_calendar(self, session_date: date) -> dict: ...
    def domestic_prices(self, symbols: tuple[str, ...]) -> list: ...


@dataclass(frozen=True)
class PreviewResult:
    quote: DomesticQuote
    decision: QuoteDecision
    started_at: datetime | None


@dataclass(frozen=True)
class MarketSample:
    quote: DomesticQuote
    session: TradingWindow | None
    checked_at: datetime


def _continuous_session(payload: dict, day: date) -> TradingWindow | None:
    try:
        today = payload["today"]
        if today is None:
            return None
        if today["date"] != day.isoformat():
            raise ValueError
        integrated = today["integrated"]
        regular = None if integrated is None else integrated["regularMarket"]
        if regular is None or regular.get("singlePriceAuctionStartTime") is None:
            return None
        opens, auction, closes = (datetime.fromisoformat(regular[key]) for key in (
            "startTime", "singlePriceAuctionStartTime", "endTime"))
        if (any(at.utcoffset() != _KST.utcoffset(at) or at.date() != day
                for at in (opens, auction, closes)) or not opens < auction < closes):
            raise ValueError
        return TradingWindow(opens, auction, True)
    except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
        raise ProbeBlocked("CALENDAR_INVALID") from None


class TossPaperPreview:
    def __init__(self, feed: MarketReads, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 clock: Callable[[], float] = monotonic) -> None:
        self._feed = feed
        self._now = now
        self._clock = clock
        self._guard = Lock()
        self._next_request = float("-inf")

    def check(self, symbol: str, side: str, limit: Decimal, started_at: datetime | None) -> PreviewResult:
        if started_at is not None and (started_at.utcoffset() is None or started_at > self._now()):
            raise ProbeBlocked("PREVIEW_TIME_INVALID")
        sample = self.observe(symbol)
        quote, session, now = sample.quote, sample.session, sample.checked_at
        if session is None or not session.opens_at <= now < session.closes_at:
            return PreviewResult(quote, QuoteDecision("OUTSIDE_SESSION"), None)
        if started_at is None:
            return PreviewResult(quote, QuoteDecision("PREVIEW_STARTED"), now)
        order = QuotePaperOrder(symbol, side, limit, started_at)
        decision = evaluate_quote(order, quote, session, now=now, max_age_seconds=_MAX_QUOTE_AGE)
        return PreviewResult(quote, decision, started_at)

    def observe(self, symbol: str) -> MarketSample:
        if not self._guard.acquire(blocking=False):
            raise BrokerError("TOSS_PREVIEW_WAIT", 429)
        try:
            current = self._clock()
            if current < self._next_request:
                raise BrokerError("TOSS_PREVIEW_WAIT", 429)
            self._next_request = current + _MIN_REQUEST_INTERVAL
            now = self._now()
            day = now.astimezone(_KST).date()
            session = _continuous_session(self._feed.domestic_calendar(day), day)
            rows = self._feed.domestic_prices((symbol,))
            now = self._now()
            quote = validate_domestic_quote(rows, symbol, now)
            return MarketSample(quote, session, now)
        finally:
            self._guard.release()
