"""One-shot, read-only check of the Toss REST contract without raw output."""

import argparse
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from getpass import GetPassWarning, getpass
from typing import Callable
import warnings

from toss_trading.adapters.toss.read_client import BrokerError, Credentials, TossReadClient, _check_symbol


class ProbeBlocked(ValueError):
    pass


@dataclass(frozen=True)
class DomesticQuote:
    symbol: str
    observed_at: datetime
    price: Decimal


def _money(raw: object) -> Decimal:
    if not isinstance(raw, str) or len(raw) > 30 or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw) is None:
        raise ValueError("invalid quote amount")
    return Decimal(raw)


def validate_domestic_quote(rows: list, symbol: str, now: datetime) -> DomesticQuote:
    try:
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError
        row = rows[0]
        if row["symbol"] != symbol or row["currency"] != "KRW":
            raise ValueError
        price = _money(row["lastPrice"])
        stamp = row["timestamp"]
        if not isinstance(stamp, str) or len(stamp) > 40:
            raise ValueError
        observed_at = datetime.fromisoformat(stamp)
        if (price <= 0 or observed_at.utcoffset() is None or now.utcoffset() is None
                or observed_at > now):
            raise ValueError
        return DomesticQuote(symbol, observed_at, price)
    except (KeyError, ValueError, OverflowError):
        raise ProbeBlocked("QUOTE_INVALID") from None


def verify_read_only(client: TossReadClient, symbol: str, *, account_index: int | None = None,
                     now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> tuple[str, ...]:
    _check_symbol(symbol)
    accounts = client.accounts()
    if not accounts:
        raise ProbeBlocked("NO_BROKERAGE_ACCOUNT")
    if any(not isinstance(row, dict) or row.get("accountType") != "BROKERAGE"
           or type(row.get("accountSeq")) is not int or not 0 < row["accountSeq"] < 2**63
           for row in accounts):
        raise ProbeBlocked("ACCOUNTS_INVALID")
    account_ids = sorted(row["accountSeq"] for row in accounts)
    if len(set(account_ids)) != len(account_ids):
        raise ProbeBlocked("ACCOUNTS_INVALID")
    if account_index is None:
        if len(account_ids) != 1:
            raise ProbeBlocked("ACCOUNT_SELECTION_REQUIRED")
        account_index = 1
    if type(account_index) is not int or not 1 <= account_index <= len(account_ids):
        raise ProbeBlocked("ACCOUNT_INDEX_INVALID")
    account_seq = account_ids[account_index - 1]
    holdings = client.holdings(account_seq)
    cash = client.buying_power_krw(account_seq)
    try:
        if (not isinstance(holdings["items"], list) or cash["currency"] != "KRW"
                or not all(isinstance(item, dict) for item in holdings["items"])):
            raise ValueError
        _money(holdings["marketValue"]["amount"]["krw"])
        _money(cash["cashBuyingPower"])
    except (ValueError, KeyError, TypeError):
        raise ProbeBlocked("ACCOUNT_DATA_INVALID") from None
    rows = client.domestic_prices((symbol,))
    validate_domestic_quote(rows, symbol, now())
    return ("ACCOUNTS_OK", "HOLDINGS_OK", "KRW_BUYING_POWER_OK", "DOMESTIC_QUOTE_OK")


def _credentials() -> Credentials:
    client_id, client_secret = os.getenv("TOSS_CLIENT_ID"), os.getenv("TOSS_CLIENT_SECRET")
    if client_id and client_secret:
        return Credentials(client_id, client_secret)
    if client_id or client_secret:
        raise ProbeBlocked("CREDENTIALS_INCOMPLETE")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return Credentials(getpass("Toss Client ID: "), getpass("Toss Client Secret: "))
        except (EOFError, GetPassWarning):
            raise ProbeBlocked("SECURE_INPUT_UNAVAILABLE") from None


def main() -> int:
    parser = argparse.ArgumentParser(description="토스증권 읽기 전용 연결 점검")
    parser.add_argument("--symbol", default="005930")
    parser.add_argument("--account-index", type=int, help="복수 계좌일 때 계좌 식별자 오름차순의 1부터 시작하는 위치")
    args = parser.parse_args()
    try:
        for outcome in verify_read_only(TossReadClient(_credentials()), args.symbol,
                                        account_index=args.account_index):
            print(outcome)
    except BrokerError as error:
        print(f"{error.code} (HTTP {error.status})" if error.status is not None else error.code)
        return 1
    except ProbeBlocked as error:
        print(str(error))
        return 1
    except ValueError:
        print("INPUT_INVALID")
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
