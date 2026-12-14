"""Read-only Toss REST adapter pinned to the official HTTPS origin."""

import http.client
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from decimal import Decimal
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from typing import Callable, Mapping
from urllib.parse import urlencode


_HOST = "openapi.tossinvest.com"
_TOKEN = "/oauth2/token"
_READ = frozenset({
    "/api/v1/accounts", "/api/v1/holdings", "/api/v1/buying-power", "/api/v1/sellable-quantity",
    "/api/v1/stocks/all", "/api/v1/prices", "/api/v1/candles",
    "/api/v1/market-calendar/KR",
    "/api/v1/orders",
})
_ACCOUNT_READS = frozenset({"/api/v1/holdings", "/api/v1/buying-power", "/api/v1/orders",
                            "/api/v1/sellable-quantity"})
_ORDER_DETAIL = re.compile(r"/api/v1/orders/[A-Za-z0-9_-]{1,256}")
_BODY_LIMIT = 8 * 1024 * 1024
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, object]]


class BrokerError(RuntimeError):
    def __init__(self, code: str, status: int | None = None,
                 retry_after: float | None = None) -> None:
        self.code = code
        self.status = status
        self.retry_after = retry_after
        super().__init__(code)


@dataclass(frozen=True)
class Credentials:
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.client_id.strip() or not self.client_secret.strip():
            raise ValueError("Toss client credentials are required")

    @classmethod
    def from_environment(cls, values: Mapping[str, str]) -> "Credentials":
        return cls(values.get("TOSS_CLIENT_ID", ""), values.get("TOSS_CLIENT_SECRET", ""))


def _https(method: str, target: str, headers: dict[str, str], body: bytes | None) -> tuple[int, object]:
    path = target.partition("?")[0]
    if not ((method == "POST" and target == _TOKEN) or (method == "GET" and _read_allowed(path))):
        raise BrokerError("TOSS_ROUTE_BLOCKED")
    return _exchange(method, target, headers, body)


def _exchange(method: str, target: str, headers: dict[str, str], body: bytes | None) -> tuple[int, object]:
    """Send once to the fixed origin. Callers must enforce their endpoint boundary."""
    connection = http.client.HTTPSConnection(_HOST, timeout=8)
    try:
        connection.request(method, target, body=body, headers=headers)
        response = connection.getresponse()
        if response.status == 429:
            raise BrokerError("TOSS_RATE_LIMITED", 429, _retry_delay(response.getheader("Retry-After")))
        if response.status != 200:
            return response.status, None
        raw = response.read(_BODY_LIMIT + 1)
        if len(raw) > _BODY_LIMIT:
            raise BrokerError("TOSS_RESPONSE_TOO_LARGE")
        return response.status, json.loads(raw, parse_float=Decimal)
    except (OSError, http.client.HTTPException):
        pass
    except (ValueError, RecursionError):
        raise BrokerError("TOSS_INVALID_RESPONSE") from None
    finally:
        connection.close()
    raise BrokerError("TOSS_TRANSPORT_UNAVAILABLE")


def _read_allowed(path: str) -> bool:
    return path in _READ or _ORDER_DETAIL.fullmatch(path) is not None


def _retry_delay(value: str | None) -> float:
    if value is not None:
        if value.isascii() and value.isdecimal() and len(value) <= 16:
            return max(1.0, float(value))
        try:
            until = parsedate_to_datetime(value)
            if until.utcoffset() is not None:
                return max(1.0, (until - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return 60.0


@dataclass(frozen=True)
class _Token:
    value: str = field(repr=False)
    refresh_at: float


class TossReadClient:
    """Own one process-local token cache per Toss client credential."""

    def __init__(self, credentials: Credentials, *, transport: Transport = _https,
                 clock: Callable[[], float] = monotonic, wait: Callable[[float], None] = sleep) -> None:
        self._credentials = credentials
        self._transport = transport
        self._clock = clock
        self._wait = wait
        self._next_read: dict[str, float] = {}
        self._read_locks = {group: Lock() for group in ("ACCOUNT", "ORDER_HISTORY")}
        self._read_slots = {group: BoundedSemaphore(2) for group in self._read_locks}
        self._token: _Token | None = None
        self._lock = Lock()
        self._send_lock = Lock()
        self._auth_retry_at = 0.0
        self._limited_until = 0.0

    def _send(self, method: str, target: str, headers: dict[str, str], body: bytes | None):
        with self._send_lock:
            if self._clock() < self._limited_until:
                raise BrokerError("TOSS_RATE_LIMITED", 429)
            try:
                response = self._transport(method, target, headers, body)
            except BrokerError as error:
                if error.status == 429:
                    self._limited_until = self._clock() + (error.retry_after or 60)
                raise
            if response[0] == 429:
                self._limited_until = self._clock() + 60
                raise BrokerError("TOSS_RATE_LIMITED", 429)
            return response

    def _send_read(self, path: str, target: str, headers: dict[str, str]):
        group = ("ORDER_HISTORY" if path == "/api/v1/orders" or _ORDER_DETAIL.fullmatch(path)
                 else "ACCOUNT" if path == "/api/v1/accounts" else None)
        if group is None:
            return self._send("GET", target, headers, None)
        slots = self._read_slots[group]
        if not slots.acquire(blocking=False):
            raise BrokerError("TOSS_READ_BUSY", 429)
        try:
            with self._read_locks[group]:
                delay = self._next_read.get(group, 0.0) - self._clock()
                if delay > 0:
                    self._wait(delay)
                try:
                    return self._send("GET", target, headers, None)
                finally:
                    self._next_read[group] = self._clock() + 1.05
        finally:
            slots.release()

    def _access_token(self, rejected: _Token | None = None) -> _Token:
        with self._lock:
            now = self._clock()
            if self._token is not None and self._token is not rejected and now < self._token.refresh_at:
                return self._token
            if now < self._auth_retry_at:
                raise BrokerError("TOSS_AUTH_COOLDOWN")
            self._token = None
            payload = urlencode({"grant_type": "client_credentials",
                                 "client_id": self._credentials.client_id,
                                 "client_secret": self._credentials.client_secret}).encode("ascii")
            try:
                status, response = self._send("POST", _TOKEN, {
                    "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                }, payload)
            finally:
                self._auth_retry_at = self._clock() + 5
            if status != 200:
                raise BrokerError("TOSS_TOKEN_REJECTED", status)
            if not isinstance(response, dict):
                raise BrokerError("TOSS_INVALID_TOKEN_RESPONSE")
            token, lifetime = response.get("access_token"), response.get("expires_in")
            if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", token)
                    or response.get("token_type") != "Bearer"
                    or type(lifetime) is not int or not 1 <= lifetime <= 2**31 - 1):
                raise BrokerError("TOSS_INVALID_TOKEN_RESPONSE")
            self._token = _Token(token, now + lifetime - min(30, lifetime / 10))
            self._auth_retry_at = 0.0
            return self._token

    def _get(self, path: str, result_type: type, query: dict[str, str] | None = None,
             account_seq: int | None = None):
        if not _read_allowed(path):
            raise BrokerError("TOSS_ROUTE_BLOCKED")
        headers = {"Accept": "application/json"}
        if path in _ACCOUNT_READS or _ORDER_DETAIL.fullmatch(path):
            if type(account_seq) is not int or not 0 < account_seq < 2**63:
                raise ValueError("invalid Toss account sequence")
            headers["X-Tossinvest-Account"] = str(account_seq)
        target = f"{path}?{urlencode(query)}" if query else path
        token = self._access_token()
        status, response = self._send_read(path, target, {**headers, "Authorization": f"Bearer {token.value}"})
        if status == 401:
            renewed = self._access_token(rejected=token)
            status, response = self._send_read(path, target, {**headers, "Authorization": f"Bearer {renewed.value}"})
            if status == 401:
                with self._lock:
                    if self._token is renewed:
                        self._token = None
                        self._auth_retry_at = self._clock() + 5
        if status != 200:
            raise BrokerError("TOSS_READ_REJECTED", status)
        if not isinstance(response, dict) or not isinstance(response.get("result"), result_type):
            raise BrokerError("TOSS_INVALID_RESPONSE")
        return response["result"]

    def accounts(self) -> list:
        return self._get("/api/v1/accounts", list)

    def holdings(self, account_seq: int) -> dict:
        return self._get("/api/v1/holdings", dict, account_seq=account_seq)

    def buying_power_krw(self, account_seq: int) -> dict:
        return self._get("/api/v1/buying-power", dict, {"currency": "KRW"}, account_seq)

    def domestic_sellable_quantity(self, account_seq: int, symbol: str) -> int:
        _check_symbol(symbol)
        result = self._get("/api/v1/sellable-quantity", dict, {"symbol": symbol}, account_seq)
        raw = result.get("sellableQuantity")
        if not isinstance(raw, str) or re.fullmatch(r"[0-9]{1,10}(?:\.0{1,8})?", raw) is None:
            raise BrokerError("TOSS_INVALID_SELLABLE_QUANTITY")
        quantity = int(raw.partition(".")[0])
        if quantity >= 2**31:
            raise BrokerError("TOSS_INVALID_SELLABLE_QUANTITY")
        return quantity

    def domestic_stocks(self, market: str) -> list:
        if market not in {"KOSPI", "KOSDAQ", "KR_ETC"}:
            raise ValueError("unsupported domestic stock market")
        return self._get("/api/v1/stocks/all", list, {"market": market})

    def domestic_prices(self, symbols: tuple[str, ...]) -> list:
        if not 1 <= len(symbols) <= 200:
            raise ValueError("invalid number of stock symbols")
        for symbol in symbols:
            _check_symbol(symbol)
        return self._get("/api/v1/prices", list, {"symbols": ",".join(symbols)})

    def daily_candles(self, symbol: str, *, count: int = 200, before: str | None = None) -> dict:
        _check_symbol(symbol)
        if type(count) is not int or not 1 <= count <= 200:
            raise ValueError("invalid daily candle count")
        query = {"symbol": symbol, "interval": "1d", "count": str(count), "adjusted": "false"}
        if before is not None:
            if len(before) > 40 or datetime.fromisoformat(before).utcoffset() is None:
                raise ValueError("candle cursor must have a timezone")
            query["before"] = before
        return self._get("/api/v1/candles", dict, query)

    def domestic_calendar(self, session_date: date) -> dict:
        if type(session_date) is not date:
            raise ValueError("invalid calendar date")
        return self._get("/api/v1/market-calendar/KR", dict, {"date": session_date.isoformat()})

    def order_detail(self, account_seq: int, broker_order_id: str) -> dict:
        if not isinstance(broker_order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", broker_order_id):
            raise ValueError("invalid Toss order ID")
        return self._get(f"/api/v1/orders/{broker_order_id}", dict, account_seq=account_seq)

    def open_orders(self, account_seq: int) -> dict:
        return self._get("/api/v1/orders", dict, {"status": "OPEN"}, account_seq)

    def orders(self, account_seq: int, *, group: str, first_day: date, last_day: date,
               cursor: str | None = None) -> dict:
        if (group not in {"OPEN", "CLOSED"} or type(first_day) is not date or type(last_day) is not date
                or not 0 <= (last_day - first_day).days <= 30):
            raise ValueError("invalid Toss order search window")
        query = {"status": group, "from": first_day.isoformat(), "to": last_day.isoformat()}
        if group == "CLOSED":
            query["limit"] = "100"
        if cursor is not None:
            if group != "CLOSED" or not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024:
                raise ValueError("invalid Toss order cursor")
            query["cursor"] = cursor
        return self._get("/api/v1/orders", dict, query, account_seq)


def _check_symbol(symbol: str) -> None:
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{6}", symbol):
        raise ValueError("invalid domestic stock symbol")
