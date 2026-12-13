"""Mock-injected Toss domestic limit order contract, without a network transport."""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from toss_trading.adapters.toss.read_client import Transport


_SYMBOL = re.compile(r"[A-Z0-9]{6}")
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,36}")
_ORDER_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
# High-value order confirmation is intentionally outside this adapter.
_HIGH_VALUE_KRW = 100_000_000
# Only this documented account restriction proves that the requested mutation was rejected.
# A duplicate clientOrderId can refer to a previous live submission, so it is never definitive here.
_DEFINITIVE_REJECTIONS = frozenset({(422, "account-restricted")})


class OrderBlocked(ValueError):
    """No request was dispatched."""


class OrderRejected(RuntimeError):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__("TOSS_ORDER_REJECTED")


class OrderUnconfirmed(RuntimeError):
    """A dispatch was attempted and requires independent reconciliation."""

    def __init__(self) -> None:
        super().__init__("TOSS_ORDER_OUTCOME_UNKNOWN")


def _match(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _account_valid(account: object) -> bool:
    return type(account) is int and 0 < account < 2**63


@dataclass(frozen=True)
class MockOrderScope:
    account_seq: int = field(repr=False)
    symbols: frozenset[str]
    max_order_value: int

    def __post_init__(self) -> None:
        if (not _account_valid(self.account_seq) or type(self.symbols) is not frozenset
                or not self.symbols or not all(_match(_SYMBOL, symbol) for symbol in self.symbols)
                or type(self.max_order_value) is not int or not 0 < self.max_order_value < _HIGH_VALUE_KRW):
            raise OrderBlocked("TOSS_INVALID_MOCK_SCOPE")


@dataclass(frozen=True)
class DomesticOrderRef:
    """A previously verified domestic limit-order identity from the caller."""

    account_seq: int = field(repr=False)
    symbol: str
    broker_order_id: str = field(repr=False)


@dataclass(frozen=True)
class OrderAcknowledgement:
    """The broker acknowledged an operation; this is not a fill confirmation."""

    broker_order_id: str = field(repr=False)
    client_order_id: str | None = field(default=None, repr=False)


class TossOrderAdapter:
    """Serialize and submit only to an explicitly injected Mock transport.

    The latch and duplicate set are process-local. A future Live integration must
    persist intent state before dispatch and reconcile unknown outcomes by lookup.
    """

    def __init__(self, *, transport: "Transport | None" = None,
                 mock_enabled: bool = False, scope: MockOrderScope | None = None) -> None:
        self._mock_enabled = mock_enabled
        self._scope = scope
        self._transport = transport
        self._lock = Lock()
        self._unconfirmed = False
        self._attempted: set[tuple[str, str]] = set()

    def create_limit(self, *, account_seq: int, symbol: str, side: str,
                     quantity: int, price: Decimal, client_order_id: str) -> OrderAcknowledgement:
        scope = self._require_scope(account_seq, symbol)
        if side not in ("BUY", "SELL") or not _match(_CLIENT_ID, client_order_id):
            raise OrderBlocked("TOSS_INVALID_LIMIT_ORDER")
        body = self._limit_fields(quantity, price, scope)
        body.update(clientOrderId=client_order_id, symbol=symbol, side=side)
        return self._post("/api/v1/orders", scope, body, ("client", client_order_id), client_order_id)

    def modify_limit(self, order: DomesticOrderRef, *, quantity: int, price: Decimal) -> OrderAcknowledgement:
        scope = self._require_order_scope(order)
        body = self._limit_fields(quantity, price, scope)
        return self._post(f"/api/v1/orders/{order.broker_order_id}/modify", scope, body,
                          ("broker", order.broker_order_id))

    def cancel(self, order: DomesticOrderRef) -> OrderAcknowledgement:
        scope = self._require_order_scope(order)
        return self._post(f"/api/v1/orders/{order.broker_order_id}/cancel", scope, None,
                          ("broker", order.broker_order_id))

    def _require_scope(self, account_seq: int, symbol: str) -> MockOrderScope:
        if self._mock_enabled is not True or not isinstance(self._scope, MockOrderScope) or self._transport is None:
            raise OrderBlocked("TOSS_ORDER_TRANSPORT_DISABLED")
        if (not _account_valid(account_seq) or account_seq != self._scope.account_seq
                or not _match(_SYMBOL, symbol) or symbol not in self._scope.symbols):
            raise OrderBlocked("TOSS_ORDER_SCOPE_MISMATCH")
        return self._scope

    def _require_order_scope(self, order: DomesticOrderRef) -> MockOrderScope:
        if not isinstance(order, DomesticOrderRef) or not _match(_ORDER_ID, order.broker_order_id):
            raise OrderBlocked("TOSS_INVALID_BROKER_ORDER_ID")
        return self._require_scope(order.account_seq, order.symbol)

    @staticmethod
    def _limit_fields(quantity: int, price: Decimal, scope: MockOrderScope) -> dict[str, str]:
        if (type(quantity) is not int or not 0 < quantity <= scope.max_order_value
                or not isinstance(price, Decimal) or not price.is_finite()
                or not 0 < price <= scope.max_order_value or price != price.to_integral_value()):
            raise OrderBlocked("TOSS_INVALID_LIMIT_ORDER")
        won = int(price)
        if quantity * won > scope.max_order_value:
            raise OrderBlocked("TOSS_ORDER_LIMIT_EXCEEDED")
        return {"orderType": "LIMIT", "quantity": str(quantity), "price": str(won)}

    def _post(self, path: str, scope: MockOrderScope, body: dict[str, str] | None,
              attempt: tuple[str, str], client_order_id: str | None = None) -> OrderAcknowledgement:
        transport = self._transport
        if transport is None:
            raise OrderBlocked("TOSS_ORDER_TRANSPORT_DISABLED")
        headers = {"Accept": "application/json", "X-Tossinvest-Account": str(scope.account_seq)}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("ascii")

        with self._lock:
            if self._unconfirmed:
                raise OrderBlocked("TOSS_ORDER_RECONCILIATION_REQUIRED")
            if attempt in self._attempted:
                raise OrderBlocked("TOSS_ORDER_ALREADY_ATTEMPTED")
            self._attempted.add(attempt)
            self._unconfirmed = True
            try:
                status, reply = transport("POST", path, headers, data)
            except Exception:
                raise OrderUnconfirmed() from None
            error = reply.get("error") if isinstance(reply, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            if (type(status) is int and isinstance(code, str)
                    and (status, code) in _DEFINITIVE_REJECTIONS and "result" not in reply):
                self._unconfirmed = False
                raise OrderRejected(status)
            if type(status) is int and status == 200 and isinstance(reply, dict) and "error" not in reply:
                result = reply.get("result")
                if isinstance(result, dict) and _match(_ORDER_ID, result.get("orderId")):
                    if client_order_id is None or result.get("clientOrderId") == client_order_id:
                        self._unconfirmed = False
                        return OrderAcknowledgement(result["orderId"], client_order_id)
            raise OrderUnconfirmed()
