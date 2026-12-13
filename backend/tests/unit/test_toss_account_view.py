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
    view = AccountView(feed, clock=iter((0, 2)).__next__)
    result = view.read(None)
    assert result["overview"] is None and feed.read_accounts == []
    selected = result["accounts"][1]["key"]
    feed.accounts = lambda: [{"accountSeq": n, "accountType": "BROKERAGE"} for n in (15, 10, 20)]
    view.read(selected)
    assert feed.read_accounts == [20, 20]
