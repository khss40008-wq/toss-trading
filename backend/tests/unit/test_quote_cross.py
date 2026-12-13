from datetime import datetime, timedelta, timezone
from decimal import Decimal

from toss_trading.domain.strategy.quote_cross import QuotePoint, evaluate_quote_cross


NOW = datetime(2026, 3, 25, 1, tzinfo=timezone.utc)


def _point(symbol, offset, price, delay=0):
    observed = NOW + timedelta(seconds=offset)
    return QuotePoint(symbol, Decimal(price), observed, observed + timedelta(seconds=delay))


def _evaluate(points, now=NOW):
    return evaluate_quote_cross(points, symbol="005930", now=now, session_open=NOW - timedelta(hours=1),
                                session_close=NOW + timedelta(hours=1), short_window=2, long_window=3,
                                max_gap_seconds=60)


def test_quote_cross_up_and_down_with_exact_window():
    points = tuple(_point("005930", index * 30 - 90, price)
                   for index, price in enumerate((100, 95, 97, 110)))
    assert _evaluate(points[:-1]).code == "INSUFFICIENT_HISTORY"
    assert _evaluate(points).code == "MA_CROSS_UP"
    prices = tuple(_point("005930", index * 30 - 90, price)
                   for index, price in enumerate((100, 105, 103, 90)))
    assert _evaluate(prices).code == "MA_CROSS_DOWN"


def test_quote_cross_blocks_future_arrival_duplicates_and_gap():
    points = tuple(_point("005930", index * 30 - 90, price)
                   for index, price in enumerate((100, 95, 97, 110)))
    assert _evaluate((*points[:-1], _point("005930", 0, 110, 2))).code == "DATA_NOT_AVAILABLE"
    assert _evaluate((*points[:-1], _point("005930", -30, 110))).code == "DATA_NOT_ORDERED"
    assert _evaluate((_point("005930", -130, 100), *points[1:])).code == "DATA_GAP"
    assert _evaluate((*points[:-1], _point("000660", 0, 110))).code == "SYMBOL_MISMATCH"
    assert _evaluate(points, NOW + timedelta(seconds=31)).code == "DATA_STALE"
