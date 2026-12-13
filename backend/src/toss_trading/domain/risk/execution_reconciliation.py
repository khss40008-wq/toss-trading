"""Compare documented Toss domestic order totals with independently stored executions."""

from dataclasses import dataclass, field
from decimal import Context, Decimal, localcontext
import re

_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_OPEN_OR_TERMINAL = frozenset({
    "PENDING", "PARTIAL_FILLED", "PENDING_CANCEL", "PENDING_REPLACE", "FILLED", "CANCELED",
    "REJECTED", "REPLACED", "CANCEL_REJECTED", "REPLACE_REJECTED",
})


@dataclass(frozen=True)
class OrderReference:
    broker_id: str = field(repr=False)
    symbol: str
    side: str
    ordered_quantity: int
    limit_price: Decimal


@dataclass(frozen=True)
class LedgerExecution:
    fill_key: str = field(repr=False)
    quantity: int
    amount: Decimal
    commission: Decimal
    tax: Decimal


@dataclass(frozen=True)
class ExecutionCheck:
    code: str


def _decimal(value: object) -> Decimal:
    if not isinstance(value, str) or len(value) > 30 or _NUMBER.fullmatch(value) is None:
        raise ValueError
    return Decimal(value)


def _valid_money(value: object) -> bool:
    return (isinstance(value, Decimal) and value.is_finite() and 0 <= value < Decimal("1e20")
            and value.as_tuple().exponent >= -8)


def reconcile_execution(reference: OrderReference, report: dict,
                        ledger: tuple[LedgerExecution, ...]) -> ExecutionCheck:
    if (type(reference.ordered_quantity) is not int or not 0 < reference.ordered_quantity < 2**31
            or reference.side not in ("BUY", "SELL")
            or not reference.broker_id or not reference.symbol
            or not _valid_money(reference.limit_price) or reference.limit_price <= 0):
        return ExecutionCheck("ORDER_REFERENCE_INVALID")
    try:
        actual = (report["orderId"], report["symbol"], report["side"], report["orderType"], report["currency"],
                  _decimal(report["quantity"]), _decimal(report["price"]))
        expected = (reference.broker_id, reference.symbol, reference.side, "LIMIT", "KRW",
                    reference.ordered_quantity, reference.limit_price)
        if actual != expected:
            return ExecutionCheck("ORDER_MISMATCH")
        status = report["status"]
        execution = report["execution"]
        filled = _decimal(execution["filledQuantity"])
        if (status not in _OPEN_OR_TERMINAL or filled != filled.to_integral_value()
                or filled > reference.ordered_quantity
                or (status == "FILLED" and filled != reference.ordered_quantity)
                or (status == "PARTIAL_FILLED" and not 0 < filled < reference.ordered_quantity)):
            return ExecutionCheck("BROKER_DATA_INVALID")
        raw = tuple(execution[name] for name in ("filledAmount", "commission", "tax"))
        broker_totals = tuple(_decimal(value) if value is not None else None for value in raw)
        if not filled and any(value not in (None, Decimal(0)) for value in broker_totals):
            return ExecutionCheck("BROKER_DATA_INVALID")
    except (KeyError, TypeError, ValueError):
        return ExecutionCheck("BROKER_DATA_INVALID")

    if (any(not isinstance(fill, LedgerExecution) or not isinstance(fill.fill_key, str) or not fill.fill_key
            or type(fill.quantity) is not int or fill.quantity <= 0
            or not all(_valid_money(value) for value in (fill.amount, fill.commission, fill.tax))
            or fill.amount <= 0 for fill in ledger) or len({fill.fill_key for fill in ledger}) != len(ledger)):
        return ExecutionCheck("LEDGER_INVALID")
    if filled != sum(fill.quantity for fill in ledger):
        return ExecutionCheck("FILLED_QUANTITY_MISMATCH")
    if filled and any(value is None for value in broker_totals):
        return ExecutionCheck("BROKER_TOTALS_PENDING")
    gross, commission, tax = (value if value is not None else Decimal(0) for value in broker_totals)
    with localcontext(Context(prec=48)):
        bound = reference.limit_price * filled
        if ((reference.side == "BUY" and gross > bound)
                or (reference.side == "SELL" and gross < bound)):
            return ExecutionCheck("LIMIT_PRICE_VIOLATION")
        if gross != sum((fill.amount for fill in ledger), Decimal(0)):
            return ExecutionCheck("FILLED_AMOUNT_MISMATCH")
        if (commission != sum((fill.commission for fill in ledger), Decimal(0))
                or tax != sum((fill.tax for fill in ledger), Decimal(0))):
            return ExecutionCheck("COST_MISMATCH")
    return ExecutionCheck("MATCHED")
