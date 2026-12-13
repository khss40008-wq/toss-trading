"""Private, on-demand views of the account data returned by Toss."""

from hmac import digest
import re
from secrets import token_bytes
from threading import Lock
from time import monotonic
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from toss_trading.adapters.toss.probe import ProbeBlocked, _money
from toss_trading.adapters.toss.read_client import BrokerError, TossReadClient
from toss_trading.api.auth import require_admin, require_admin_mutation


class AccountView:
    def __init__(self, client: TossReadClient, *, clock: Callable[[], float] = monotonic) -> None:
        self._client = client
        self._clock = clock
        self._key = token_bytes(32)
        self._lock = Lock()
        self._next_request = float("-inf")

    def read(self, selected: str | None) -> dict:
        if not self._lock.acquire(blocking=False):
            raise BrokerError("TOSS_ACCOUNT_WAIT", 429)
        try:
            now = self._clock()
            if now < self._next_request:
                raise BrokerError("TOSS_ACCOUNT_WAIT", 429)
            self._next_request = now + 1
            return self._read(selected)
        finally:
            self._lock.release()

    def _read(self, selected: str | None) -> dict:
        rows = self._client.accounts()
        if any(not isinstance(row, dict) or row.get("accountType") != "BROKERAGE"
               or type(row.get("accountSeq")) is not int or not 0 < row["accountSeq"] < 2**63 for row in rows):
            raise ProbeBlocked("ACCOUNTS_INVALID")
        seqs = sorted(row["accountSeq"] for row in rows)
        if len(set(seqs)) != len(seqs):
            raise ProbeBlocked("ACCOUNTS_INVALID")
        account_keys = {digest(self._key, str(seq).encode(), "sha256").hex(): seq for seq in seqs}
        choices = [{"key": key, "label": f"위탁계좌 {index}"} for index, key in enumerate(account_keys, 1)]
        if selected is None and len(choices) == 1:
            selected = choices[0]["key"]
        if selected is not None and selected not in account_keys:
            raise ProbeBlocked("ACCOUNT_SELECTION_INVALID")
        overview = self._overview(account_keys[selected]) if selected is not None else None
        return {"accounts": choices, "selected": selected, "overview": overview}

    def _overview(self, seq: int) -> dict:
        holdings = self._client.holdings(seq)
        buying_power = self._client.buying_power_krw(seq)
        try:
            items = holdings["items"]
            if not isinstance(items, list) or buying_power["currency"] != "KRW":
                raise ValueError
            totals = holdings["marketValue"]["amount"]
            return {"buying_power_krw": _amount(buying_power["cashBuyingPower"]),
                    "market_value_krw": _amount(totals["krw"]),
                    "market_value_usd": _amount(totals["usd"]) if totals.get("usd") is not None else None,
                    "items": [_holding(item) for item in items]}
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ProbeBlocked("ACCOUNT_DATA_INVALID") from None


def _amount(value: object) -> str:
    return format(_money(value), "f")


def _holding(item: dict) -> dict:
    symbol, name, currency = item["symbol"], item["name"], item["currency"]
    if (not isinstance(symbol, str) or re.fullmatch(r"[A-Za-z0-9.\-]{1,32}", symbol) is None
            or not isinstance(name, str) or len(name) > 256 or currency not in ("KRW", "USD")):
        raise ValueError
    value = item["marketValue"]["amount"]
    return {"symbol": symbol, "name": name, "currency": currency, "quantity": _amount(item["quantity"]),
            "market_value": _amount(value) if value is not None else None}


class AccountSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def install_toss_account_routes(router: APIRouter, client: TossReadClient | None) -> None:
    view = AccountView(client) if client else None

    @router.get("/toss-accounts", dependencies=[Depends(require_admin)])
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": view is not None}

    @router.post("/toss-accounts/overview", dependencies=[Depends(require_admin_mutation)])
    def read(body: AccountSelection, response: Response):
        if view is None:
            raise HTTPException(503, "Toss account reads are disabled")
        try:
            snapshot = view.read(body.key)
        except BrokerError as error:
            if error.status == 429:
                raise HTTPException(429, "Account requests temporarily limited") from None
            raise HTTPException(503, "Toss account data unavailable") from None
        except ProbeBlocked as error:
            raise HTTPException(423, error.args[0]) from None
        response.headers["Cache-Control"] = "no-store"
        return snapshot
