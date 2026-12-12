"""Immutable state transitions for local virtual orders."""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from uuid import UUID

SCALE = Decimal("0.00000001")


def _representable(value: Decimal) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    with localcontext() as context:
        context.prec = 38
        return value == value.quantize(SCALE)


class OrderStateError(ValueError):
    """A virtual order invariant or state transition was rejected."""


@dataclass(frozen=True)
class PaperFill:
    fill_key: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    tax: Decimal
    slippage: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if (not self.fill_key or any(not _representable(value)
                                     for value in (self.quantity, self.price, self.fee,
                                                   self.tax, self.slippage))
                or self.quantity <= 0 or self.price <= 0
                or min(self.fee, self.tax, self.slippage) < 0):
            raise OrderStateError("invalid paper fill")


@dataclass(frozen=True)
class PaperOrder:
    order_id: UUID
    account_id: UUID
    instrument_id: UUID
    side: str
    quantity: Decimal
    filled_quantity: Decimal
    status: str
    version: int
    fills: tuple[PaperFill, ...]

    def __post_init__(self) -> None:
        if (not all(isinstance(value, UUID) for value in (
                self.order_id, self.account_id, self.instrument_id))
                or self.side not in {"BUY", "SELL"}
                or not _representable(self.quantity)
                or self.quantity <= 0 or not isinstance(self.filled_quantity, Decimal)
                or not _representable(self.filled_quantity)
                or not Decimal("0") <= self.filled_quantity <= self.quantity
                or self.status not in {"OPEN", "PARTIALLY_FILLED", "FILLED",
                                       "CANCELLED", "EXPIRED", "REJECTED"}
                or not isinstance(self.version, int) or self.version < 0):
            raise OrderStateError("invalid paper order")
        keys = [fill.fill_key for fill in self.fills]
        with localcontext() as context:
            context.prec = 38
            actual = sum((fill.quantity for fill in self.fills), Decimal("0"))
        if len(set(keys)) != len(keys) or actual != self.filled_quantity:
            raise OrderStateError("filled quantity differs from fill history")
        if (self.status == "OPEN" and self.filled_quantity != 0
                or self.status == "PARTIALLY_FILLED" and not 0 < self.filled_quantity < self.quantity
                or self.status == "FILLED" and self.filled_quantity != self.quantity
                or self.status == "REJECTED" and self.filled_quantity != 0):
            raise OrderStateError("paper order state contradicts filled quantity")


def apply_fill(order: PaperOrder, fill: PaperFill) -> PaperOrder:
    for previous in order.fills:
        if previous.fill_key == fill.fill_key:
            if previous == fill:
                return order
            raise OrderStateError("conflicting fill key")
    if order.status not in {"OPEN", "PARTIALLY_FILLED"}:
        raise OrderStateError("terminal order cannot fill")
    with localcontext() as context:
        context.prec = 38
        filled = order.filled_quantity + fill.quantity
    if filled > order.quantity:
        raise OrderStateError("fill exceeds remaining quantity")
    return replace(order, filled_quantity=filled,
                   status="FILLED" if filled == order.quantity else "PARTIALLY_FILLED",
                   version=order.version + 1, fills=order.fills + (fill,))


def cancel_order(order: PaperOrder) -> PaperOrder:
    if order.status not in {"OPEN", "PARTIALLY_FILLED"}:
        raise OrderStateError("terminal order cannot cancel")
    return replace(order, status="CANCELLED", version=order.version + 1)


def expire_order(order: PaperOrder) -> PaperOrder:
    if order.status not in {"OPEN", "PARTIALLY_FILLED"}:
        raise OrderStateError("terminal order cannot expire")
    return replace(order, status="EXPIRED", version=order.version + 1)
