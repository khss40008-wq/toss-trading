from datetime import datetime, timezone

import pytest

from toss_trading.adapters.toss.probe import ProbeBlocked, verify_read_only


class FakeBroker:
    def accounts(self):
        return [{"accountSeq": 7, "accountNo": "private-account", "accountType": "BROKERAGE"}]

    def holdings(self, account_seq):
        assert account_seq == 7
        return {"marketValue": {"amount": {"krw": "7200000", "usd": "5"}}, "items": []}

    def buying_power_krw(self, account_seq):
        assert account_seq == 7
        return {"currency": "KRW", "cashBuyingPower": "5000000"}

    def domestic_prices(self, symbols):
        return [{"symbol": symbols[0], "currency": "KRW", "lastPrice": "72000",
                 "timestamp": "2026-03-25T09:30:00.123+09:00"}]


NOW = datetime(2026, 3, 26, tzinfo=timezone.utc)


def test_probe_reports_only_endpoint_outcomes():
    outcomes = verify_read_only(FakeBroker(), "005930", now=lambda: NOW)
    assert outcomes == ("ACCOUNTS_OK", "HOLDINGS_OK", "KRW_BUYING_POWER_OK", "DOMESTIC_QUOTE_OK")
    assert "private-account" not in repr(outcomes)


def test_multiple_accounts_require_explicit_selection():
    class Multiple(FakeBroker):
        def accounts(self):
            return super().accounts() + [{"accountSeq": 8, "accountType": "BROKERAGE"}]

        def holdings(self, account_seq):
            pytest.fail("must not select an account silently")

    with pytest.raises(ProbeBlocked, match="ACCOUNT_SELECTION_REQUIRED"):
        verify_read_only(Multiple(), "005930", now=lambda: NOW)


def test_wrong_symbol_is_never_reported_as_quote_success():
    class Wrong(FakeBroker):
        def domestic_prices(self, symbols):
            return super().domestic_prices(("000660",))

    with pytest.raises(ProbeBlocked, match="QUOTE_INVALID"):
        verify_read_only(Wrong(), "005930", now=lambda: NOW)
