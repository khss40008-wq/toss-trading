from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from toss_trading.adapters.toss.probe import ProbeBlocked
from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.application.toss_paper import TossPaperPreview


class Feed:
    now = datetime(2026, 3, 25, 1, tzinfo=timezone.utc)
    quote_at = now - timedelta(seconds=1)
    today = {"date": "2026-03-25", "integrated": {"regularMarket": {
        "startTime": "2026-03-25T09:00:00+09:00",
        "singlePriceAuctionStartTime": "2026-03-25T15:20:00+09:00",
        "endTime": "2026-03-25T15:30:00+09:00",
    }}}
    calls = 0

    def domestic_calendar(self, day):
        assert day.isoformat() == "2026-03-25"
        self.calls += 1
        return {"today": self.today}

    def domestic_prices(self, symbols):
        self.calls += 1
        return [{"symbol": symbols[0], "currency": "KRW", "lastPrice": "69000",
                 "timestamp": self.quote_at.isoformat(), "provider_only": "discard"}]


def preview(feed, started=None):
    return TossPaperPreview(feed, now=lambda: feed.now).check("005930", "BUY", Decimal(70000), started)


def test_requires_subsequent_quote_and_keeps_only_preview_fields():
    feed = Feed()
    start = preview(feed)
    assert start.decision.code == "PREVIEW_STARTED"
    assert start.started_at == feed.now
    assert preview(feed, start.started_at).decision.code == "QUOTE_NOT_LATER_THAN_ORDER"
    feed.now += timedelta(seconds=10)
    feed.quote_at += timedelta(seconds=10)
    result = preview(feed, start.started_at)
    assert result.decision.code == "PAPER_MATCH"
    assert result.decision.simulated_price == Decimal(70000)
    assert result.quote.price == Decimal(69000)


@pytest.mark.parametrize("today", [None, {"date": "2026-03-25", "integrated": None}])
def test_holiday_quote_does_not_start_preview(today):
    feed = Feed()
    feed.today = today
    result = preview(feed)
    assert result.decision.code == "OUTSIDE_SESSION"
    assert result.started_at is None


def test_bad_calendar_and_future_submission_fail_closed():
    feed = Feed()
    feed.today = {"date": "2026-03-24", "integrated": None}
    with pytest.raises(ProbeBlocked, match="CALENDAR_INVALID"):
        preview(feed)
    with pytest.raises(ProbeBlocked, match="PREVIEW_TIME_INVALID"):
        preview(feed, feed.now + timedelta(seconds=1))


def test_broker_budget_shared_across_symbols():
    feed = Feed()
    service = TossPaperPreview(feed, now=lambda: feed.now, clock=lambda: 10)
    service.check("005930", "BUY", Decimal(70000), None)
    with pytest.raises(BrokerError, match="TOSS_PREVIEW_WAIT"):
        service.check("000660", "SELL", Decimal(100000), None)
    assert feed.calls == 2
