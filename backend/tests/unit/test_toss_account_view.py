from datetime import date

import pytest

from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.api.routes.toss_accounts import AccountView


class Feed:
    def __init__(self):
        self.read_accounts = []

    def accounts(self):
        return [{"accountSeq": 918273, "accountType": "BROKERAGE", "accountNumber": "private"}]

    def holdings(self, account):
        self.read_accounts.append(account)
        return {"items": [{"symbol": "005930", "name": "국내 종목", "currency": "KRW", "quantity": "3",
                           "marketValue": {"amount": "210000", "amountAfterCost": "209000"}}],
                "marketValue": {"amount": {"krw": "210000", "usd": "0"}}}

    def buying_power_krw(self, account):
        self.read_accounts.append(account)
        return {"currency": "KRW", "cashBuyingPower": "250000"}


def test_single_account_returns_allowlisted_fields_only():
    feed = Feed()
    result = AccountView(feed).read(None)
    assert result["overview"] == {"buying_power_krw": "250000", "market_value_krw": "210000",
                                  "market_value_usd": "0", "items": [{"symbol": "005930", "name": "국내 종목",
                                  "currency": "KRW", "quantity": "3", "market_value": "210000"}]}
    assert feed.read_accounts == [918273, 918273]
    assert "918273" not in str(result) and "209000" not in str(result) and "private" not in str(result)


def test_multiple_accounts_require_a_stable_opaque_selection():
    feed = Feed()
    feed.accounts = lambda: [{"accountSeq": n, "accountType": "BROKERAGE"} for n in (20, 10)]
    view = AccountView(feed)
    result = view.read(None)
    assert result["overview"] is None and feed.read_accounts == []
    selected = result["accounts"][1]["key"]
    feed.accounts = lambda: [{"accountSeq": n, "accountType": "BROKERAGE"} for n in (15, 10, 20)]
    view.read(selected)
    assert feed.read_accounts == [20, 20]


def test_order_view_exposes_aggregate_fills_and_reports_truncated_history():
    feed = Feed()
    first_day, last_day = date(2026, 12, 7), date(2026, 12, 13)
    report = {"orderId": "private-broker-id", "symbol": "005930", "side": "SELL", "status": "CANCELED",
              "orderType": "LIMIT", "price": "70000", "quantity": "5", "currency": "KRW",
              "orderedAt": "2026-12-11T10:00:00+09:00", "execution": {"filledQuantity": "2",
              "averageFilledPrice": "70000", "filledAt": "2026-12-11T10:02:00+09:00"}}
    feed.open_orders = lambda seq: {"orders": [], "hasNext": False, "nextCursor": None}

    def closed(seq, *, group, first_day, last_day):
        assert seq == 918273 and group == "CLOSED"
        assert (last_day - first_day).days == 6
        return {"orders": [report], "hasNext": True, "nextCursor": "private-cursor"}

    feed.orders = closed
    view = AccountView(feed)
    result = view.read(None, orders_through=last_day)
    assert result["orders"]["closed_from"] == first_day.isoformat()
    assert result["orders"]["closed_truncated"] is True
    assert result["orders"]["closed"][0]["filled_quantity"] == "2"
    assert result["orders"]["closed"][0]["status"] == "CANCELED"
    assert "private" not in str(result) and not feed.read_accounts

    report["execution"]["filledQuantity"] = "6"
    invalid = view.read(result["selected"], orders_through=last_day)["orders"]
    assert invalid["closed_error"] == "INVALID" and invalid["closed"] == []


@pytest.mark.parametrize("terminal", ["FILLED", "CANCELED"])
def test_transition_duplicates_and_partial_read(terminal):
    feed = Feed()
    day = date(2026, 12, 13)
    row = {"orderId": "only-one", "symbol": "005930", "side": "BUY", "status": "PENDING",
           "orderType": "LIMIT", "price": "1000", "quantity": "1", "currency": "KRW",
           "orderedAt": "2026-12-11T10:00:00+09:00",
           "execution": {"filledQuantity": "0", "averageFilledPrice": None, "filledAt": None}}
    ended = {**row, "status": terminal}
    if terminal == "FILLED":
        ended["execution"] = {"filledQuantity": "1", "averageFilledPrice": "1000", "filledAt": None}

    def page(*rows):
        return {"orders": list(rows), "hasNext": False, "nextCursor": None}

    feed.open_orders = lambda _: page(row)
    feed.orders = lambda *args, **kwargs: page(ended)
    view = AccountView(feed)
    result = view.read(None, orders_through=day)["orders"]
    assert result["open"] == [] and result["closed"][0]["status"] == terminal
    feed.open_orders = lambda _: page(row, row)
    result = view.read(None, orders_through=day)["orders"]
    assert result["open_error"] == "INVALID" and len(result["closed"]) == 1

    def rate_limited(*args, **kwargs):
        raise BrokerError("TOSS_RATE_LIMITED", 429)

    feed.open_orders = lambda _: page(row)
    feed.orders = rate_limited
    result = view.read(None, orders_through=day)["orders"]
    assert result["closed_error"] == "RATE_LIMITED" and len(result["open"]) == 1
