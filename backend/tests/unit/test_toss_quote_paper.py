from datetime import datetime, timedelta, timezone
from decimal import Decimal

from toss_trading.adapters.toss.probe import DomesticQuote
from toss_trading.domain.paper.quote_execution import QuotePaperOrder, evaluate_quote
from toss_trading.domain.risk.dry_run import TradingWindow


NOW = datetime(2026, 3, 25, 4, tzinfo=timezone.utc)
ORDER = QuotePaperOrder("005930", "BUY", Decimal("100"), NOW)
WINDOW = TradingWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1), True)


def test_simulation_uses_only_a_later_in_session_fresh_quote_at_the_limit():
    next_tick = NOW + timedelta(seconds=1)
    match = evaluate_quote(ORDER, DomesticQuote("005930", next_tick, Decimal("99")),
                           WINDOW, now=next_tick, max_age_seconds=5)
    assert match.code == "PAPER_MATCH"
    assert match.simulated_price == Decimal("100")
    assert evaluate_quote(ORDER, DomesticQuote("005930", next_tick, Decimal("101")),
                          WINDOW, now=next_tick, max_age_seconds=5).code == "LIMIT_NOT_REACHED"


def test_same_quote_wrong_symbol_future_price_and_stale_quote_do_not_fill():
    cases = (
        (DomesticQuote("005930", NOW, Decimal("99")), NOW, "QUOTE_NOT_LATER_THAN_ORDER"),
        (DomesticQuote("000660", NOW + timedelta(seconds=1), Decimal("99")), NOW + timedelta(seconds=1), "SYMBOL_MISMATCH"),
        (DomesticQuote("005930", NOW + timedelta(seconds=1), Decimal("99")), NOW, "QUOTE_IN_FUTURE"),
        (DomesticQuote("005930", NOW + timedelta(seconds=1), Decimal("99")), NOW + timedelta(seconds=7), "QUOTE_STALE"),
    )
    for quote, now, code in cases:
        result = evaluate_quote(ORDER, quote, WINDOW, now=now, max_age_seconds=5)
        assert result.code == code
        assert result.simulated_price is None
