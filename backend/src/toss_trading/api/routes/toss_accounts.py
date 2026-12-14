"""Private, on-demand views of the account data returned by Toss."""

from datetime import date, datetime, timedelta, timezone
from hmac import digest
import re
from secrets import token_bytes

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from toss_trading.adapters.toss.probe import ProbeBlocked, _money
from toss_trading.adapters.toss.read_client import BrokerError, TossReadClient
from toss_trading.api.auth import require_admin, require_admin_mutation

_KST = timezone(timedelta(hours=9))


class AccountView:
    def __init__(self, client: TossReadClient) -> None:
        self._client = client
        self._key = token_bytes(32)

    def read(self, selected: str | None, *, orders_through: date | None = None) -> dict:
        return self._read(selected, orders_through)

    def choices(self, selected: str | None = None) -> tuple[dict, int | None]:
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
        result = {"accounts": choices, "selected": selected}
        return result, account_keys.get(selected)

    def _read(self, selected: str | None, orders_through: date | None) -> dict:
        result, account = self.choices(selected)
        if orders_through is not None:
            result["orders"] = self._orders(account, orders_through) if account is not None else None
        else:
            result["overview"] = self._overview(account) if account is not None else None
        return result

    def _orders(self, account: int, last_day: date) -> dict:
        first_day = last_day - timedelta(days=6)
        def page(fetch, *, closed):
            try:
                payload = fetch()
                truncated, cursor = payload["hasNext"], payload["nextCursor"]
                if type(truncated) is not bool or (not closed and truncated):
                    raise ValueError
                if (truncated and (not isinstance(cursor, str) or not cursor)) or (not truncated and cursor is not None):
                    raise ValueError
                rows = payload["orders"]
                if not isinstance(rows, list) or (closed and len(rows) > 100):
                    raise ValueError
                items = {}
                for report in rows:
                    order_id = _text(report["orderId"], r"[A-Za-z0-9_-]{1,256}")
                    if order_id in items:
                        raise ValueError
                    key = digest(self._key, f"order:{account}:{order_id}".encode(), "sha256").hex()
                    items[order_id] = _order(report, key)
                return items, truncated, None
            except BrokerError as error:
                return {}, False, "RATE_LIMITED" if error.status == 429 else "UNAVAILABLE"
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                return {}, False, "INVALID"

        active, _, open_error = page(lambda: self._client.open_orders(account), closed=False)
        closed, truncated, closed_error = page(
            lambda: self._client.orders(account, group="CLOSED", first_day=first_day, last_day=last_day),
            closed=True)
        return {"open": [row for order_id, row in active.items() if order_id not in closed],
                "closed": list(closed.values()), "closed_truncated": truncated,
                "open_error": open_error, "closed_error": closed_error,
                "closed_from": first_day.isoformat(), "closed_to": last_day.isoformat()}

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


def _text(value: object, pattern: str) -> str:
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError
    return value


def _order_time(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError
    return stamp


def _order(report: dict, key: str) -> dict:
    symbol = _text(report["symbol"], r"[A-Za-z0-9.-]{1,32}")
    side = _text(report["side"], r"BUY|SELL")
    currency = _text(report["currency"], r"KRW|USD")
    status = _text(report["status"], r"[A-Z_]{1,40}")
    order_type = _text(report["orderType"], r"[A-Z_]{1,40}")
    quantity = _money(report["quantity"])
    price = None if report["price"] is None else _money(report["price"])
    executed = report["execution"]
    filled = _money(executed["filledQuantity"])
    average = None if executed["averageFilledPrice"] is None else _money(executed["averageFilledPrice"])
    ordered_at = _order_time(report["orderedAt"])
    filled_at = None if executed["filledAt"] is None else _order_time(executed["filledAt"])
    if (not 0 <= filled <= quantity or quantity <= 0 or (status == "FILLED" and filled != quantity)
            or (status == "PARTIAL_FILLED" and not 0 < filled < quantity)
            or (filled_at is not None and (filled == 0 or filled_at < ordered_at))
            or (average is not None and (filled == 0 or average <= 0))):
        raise ValueError
    return {"key": key, "symbol": symbol, "side": side, "currency": currency, "status": status,
            "order_type": order_type, "price": None if price is None else format(price, "f"),
            "quantity": format(quantity, "f"), "filled_quantity": format(filled, "f"),
            "average_filled_price": None if average is None else format(average, "f"),
            "ordered_at": ordered_at.isoformat(), "filled_at": None if filled_at is None else filled_at.isoformat()}


class AccountSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def install_toss_account_routes(router: APIRouter, client: TossReadClient | None) -> None:
    view = AccountView(client) if client else None

    @router.get("/toss-accounts", dependencies=[Depends(require_admin)])
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": view is not None}

    def snapshot(body: AccountSelection, response: Response, orders_through: date | None = None):
        if view is None:
            raise HTTPException(503, "Toss account reads are disabled")
        try:
            result = view.read(body.key, orders_through=orders_through)
        except BrokerError as error:
            if error.status == 429:
                raise HTTPException(429, "Account requests temporarily limited") from None
            raise HTTPException(503, "Toss account data unavailable") from None
        except ProbeBlocked as error:
            raise HTTPException(423, error.args[0]) from None
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.post("/toss-accounts/overview", dependencies=[Depends(require_admin_mutation)])
    def read(body: AccountSelection, response: Response):
        return snapshot(body, response)

    @router.post("/toss-accounts/orders", dependencies=[Depends(require_admin_mutation)])
    def read_orders(body: AccountSelection, response: Response):
        return snapshot(body, response, datetime.now(_KST).date())

    @router.get("/toss-accounts/choices", dependencies=[Depends(require_admin)])
    def choices(response: Response):
        if view is None:
            raise HTTPException(503, "Toss account reads are disabled")
        try:
            result, _ = view.choices()
        except BrokerError as error:
            raise HTTPException(429 if error.status == 429 else 503, "Toss accounts unavailable") from None
        except ProbeBlocked:
            raise HTTPException(423, "Toss account data invalid") from None
        response.headers["Cache-Control"] = "no-store"
        return result
