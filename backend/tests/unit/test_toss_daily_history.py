from collections import deque
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from toss_trading.adapters.toss.daily_history import HistoryError, collect_daily_history


KST = timezone(timedelta(hours=9))
AS_OF = datetime(2026, 3, 28, 8, tzinfo=KST)
SESSIONS = tuple(date(2026, 3, day) for day in (24, 25, 26))


def bar(day, **changes):
    return {"timestamp": f"2026-03-{day:02d}T00:00:00+09:00", "openPrice": "100.00000001",
            "highPrice": "102", "lowPrice": "99", "closePrice": "101",
            "volume": "250", "currency": "KRW", **changes}


def page(*candles, cursor=None):
    return {"candles": list(candles), "nextBefore": cursor}


class Feed:
    def __init__(self, *pages):
        self.pages = deque(pages)
        self.cursors = []

    def daily_candles(self, symbol, *, count, before):
        assert symbol == "005930" and count == 200
        self.cursors.append(before)
        return self.pages.popleft()


def test_inclusive_cursor_overlap_preserves_decimal_and_provenance():
    boundary = bar(25)["timestamp"]
    feed = Feed(page(bar(26), bar(25), cursor=boundary), page(bar(25), bar(24)))
    batch = collect_daily_history(feed, "005930", sessions=SESSIONS, collected_at=AS_OF)
    assert [item.session_date for item in batch.candles] == list(SESSIONS)
    assert batch.candles[0].open == Decimal("100.00000001")
    assert batch.collected_at == AS_OF
    assert batch.candles[0].source_timestamp.hour == 0
    assert feed.cursors == [bar(26)["timestamp"], boundary]


@pytest.mark.parametrize("items,code", [
    ((bar(26), bar(24)), "SESSION_MISSING"),
    ((bar(26), bar(25, currency="USD"), bar(24)), "CANDLE_INVALID"),
    ((bar(26), bar(25, closePrice="NaN"), bar(24)), "CANDLE_INVALID"),
    ((bar(26), bar(25, closePrice="103"), bar(24)), "CANDLE_INVALID"),
    ((bar(24), bar(26), bar(25)), "PAGE_ORDER_INVALID"),
])
def test_incomplete_or_inconsistent_data_rejected(items, code):
    with pytest.raises(HistoryError, match=code):
        collect_daily_history(Feed(page(*items)), "005930", sessions=SESSIONS, collected_at=AS_OF)


def test_today_is_rejected_without_fetching_and_missing_history_is_bounded():
    with pytest.raises(HistoryError, match="SESSIONS_INVALID"):
        collect_daily_history(Feed(), "005930", sessions=(*SESSIONS, AS_OF.date()), collected_at=AS_OF)
    boundary = bar(25)["timestamp"]
    with pytest.raises(HistoryError, match="PAGE_BUDGET_EXCEEDED"):
        collect_daily_history(Feed(page(bar(26), bar(25), cursor=boundary)), "005930",
                              sessions=SESSIONS, collected_at=AS_OF, max_pages=1)


def test_nonprogressing_cursor_and_corrected_boundary_cannot_hide_missing_sessions():
    boundary = bar(25)["timestamp"]
    with pytest.raises(HistoryError, match="CURSOR_INVALID"):
        collect_daily_history(Feed(page(bar(26), bar(25), cursor=boundary),
                                   page(bar(25), cursor=boundary)),
                              "005930", sessions=SESSIONS, collected_at=AS_OF)


    with pytest.raises(HistoryError, match="CANDLE_CONFLICT"):
        collect_daily_history(Feed(page(bar(26), bar(25), cursor=boundary),
                                   page(bar(25, closePrice="100"), bar(24))),
                              "005930", sessions=SESSIONS, collected_at=AS_OF)


def test_terminal_page_may_omit_cursor_and_other_pages_preserve_it_exactly():
    cursor = "2026-03-24T23:59:59+09:00"
    feed = Feed(page(bar(26), bar(25), cursor=cursor), {"candles": [bar(24)]})
    assert len(collect_daily_history(feed, "005930", sessions=SESSIONS, collected_at=AS_OF).candles) == 3
    assert feed.cursors[-1] == cursor
