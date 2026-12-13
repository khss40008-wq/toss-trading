"""Validate bounded daily history before any persistence or strategy evaluation."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Protocol

from toss_trading.adapters.toss.read_client import _check_symbol


_KST = timezone(timedelta(hours=9))


class HistoryError(ValueError):
    pass


class DailyFeed(Protocol):
    def daily_candles(self, symbol: str, *, count: int, before: str) -> dict: ...


@dataclass(frozen=True)
class TossDailyBar:
    session_date: date
    source_timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(frozen=True)
class TossDailyHistory:
    symbol: str
    collected_at: datetime
    candles: tuple[TossDailyBar, ...]


def _cursor_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError
    return timestamp


def _source_timestamp(value: str) -> datetime:
    timestamp = _cursor_timestamp(value)
    if timestamp.utcoffset() != timedelta(hours=9) or timestamp.time() != time.min:
        raise ValueError
    return timestamp


def _decimal(value: object) -> Decimal:
    if not isinstance(value, str) or len(value) > 30 or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) is None:
        raise ValueError
    return Decimal(value)


def parse_daily_bar(raw: object) -> TossDailyBar:
    try:
        if not isinstance(raw, dict) or raw["currency"] != "KRW":
            raise ValueError
        timestamp = _source_timestamp(raw["timestamp"])
        opening, high, low, close, volume = (
            _decimal(raw[key]) for key in ("openPrice", "highPrice", "lowPrice", "closePrice", "volume")
        )
        if not 0 < low <= min(opening, close) <= max(opening, close) <= high:
            raise ValueError
        return TossDailyBar(timestamp.date(), timestamp, opening, high, low, close, volume)
    except (ValueError, KeyError, OverflowError):
        raise HistoryError("CANDLE_INVALID") from None


def collect_daily_history(feed: DailyFeed, symbol: str, *, sessions: tuple[date, ...],
                          collected_at: datetime, max_pages: int = 20) -> TossDailyHistory:
    """Require the caller's trusted exchange sessions and preserve raw unadjusted labels.

    A daily label is a session identifier, not a historical availability timestamp.
    """
    _check_symbol(symbol)
    if (not isinstance(collected_at, datetime) or collected_at.utcoffset() is None
            or type(max_pages) is not int or not 1 <= max_pages <= 50):
        raise HistoryError("HISTORY_INPUT_INVALID")
    if (not sessions or any(type(day) is not date for day in sessions)
            or any(first >= second for first, second in zip(sessions, sessions[1:]))
            or sessions[-1] >= collected_at.astimezone(_KST).date()):
        raise HistoryError("SESSIONS_INVALID")
    expected = set(sessions)
    before = datetime.combine(sessions[-1], time.min, tzinfo=_KST)
    cursor_text = before.isoformat()
    observed: dict[date, TossDailyBar] = {}
    for _ in range(max_pages):
        response = feed.daily_candles(symbol, count=200, before=cursor_text)
        if (not isinstance(response, dict) or not isinstance(response.get("candles"), list)
                or len(response["candles"]) > 200):
            raise HistoryError("PAGE_INVALID")
        bars = tuple(parse_daily_bar(row) for row in response["candles"])
        if (any(left.source_timestamp <= right.source_timestamp for left, right in zip(bars, bars[1:]))
                or (bars and bars[0].source_timestamp > before)):
            raise HistoryError("PAGE_ORDER_INVALID")
        for bar in bars:
            if bar.session_date < sessions[0]:
                break
            if bar.session_date not in expected:
                raise HistoryError("UNEXPECTED_SESSION")
            prior = observed.get(bar.session_date)
            if prior is not None and prior != bar:
                raise HistoryError("CANDLE_CONFLICT")
            if prior is not None and (bar is not bars[0] or bar.source_timestamp != before):
                raise HistoryError("PAGE_ORDER_INVALID")
            observed[bar.session_date] = bar
        if len(observed) == len(expected):
            return TossDailyHistory(symbol, collected_at, tuple(observed[day] for day in sessions))
        cursor_text = response.get("nextBefore")
        if not bars or cursor_text is None or bars[-1].session_date <= sessions[0]:
            raise HistoryError("SESSION_MISSING")
        try:
            next_cursor = _cursor_timestamp(cursor_text)
        except (ValueError, OverflowError):
            raise HistoryError("CURSOR_INVALID") from None
        if next_cursor >= before or next_cursor > bars[-1].source_timestamp:
            raise HistoryError("CURSOR_INVALID")
        before = next_cursor
    raise HistoryError("PAGE_BUDGET_EXCEEDED")
