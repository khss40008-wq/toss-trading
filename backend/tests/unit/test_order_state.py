from decimal import Decimal
from uuid import uuid4

import pytest

from toss_trading.domain.paper.order import (
    PaperOrder, PaperFill, OrderStateError, apply_fill, cancel_order,
)


def _order():
    return PaperOrder(uuid4(), uuid4(), uuid4(), "BUY", Decimal("10"),
                      Decimal("0"), "OPEN", 0, ())


def test_partial_fill_cancel_preserves_filled_quantity_and_rejects_late_fill():
    order = _order()
    fill = PaperFill("fill-1", Decimal("4"), Decimal("100"), Decimal("1"), Decimal("0"))
    partial = apply_fill(order, fill)
    assert (partial.status, partial.filled_quantity, partial.version) == (
        "PARTIALLY_FILLED", Decimal("4"), 1)
    cancelled = cancel_order(partial)
    assert cancelled.status == "CANCELLED"
    assert cancelled.filled_quantity == Decimal("4")
    with pytest.raises(OrderStateError):
        apply_fill(cancelled, PaperFill("fill-2", Decimal("1"), Decimal("100"), Decimal("0"), Decimal("0")))


def test_duplicate_fill_is_idempotent_but_conflicting_key_is_rejected():
    order = _order()
    fill = PaperFill("same-key", Decimal("3"), Decimal("100"), Decimal("0"), Decimal("0"))
    partial = apply_fill(order, fill)
    assert apply_fill(partial, fill) == partial
    with pytest.raises(OrderStateError):
        apply_fill(partial, PaperFill("same-key", Decimal("4"), Decimal("100"), Decimal("0"), Decimal("0")))


def test_overfill_and_terminal_transition_are_rejected():
    order = _order()
    with pytest.raises(OrderStateError):
        apply_fill(order, PaperFill("too-much", Decimal("11"), Decimal("100"), Decimal("0"), Decimal("0")))
    filled = apply_fill(order, PaperFill("all", Decimal("10"), Decimal("100"), Decimal("0"), Decimal("0")))
    assert filled.status == "FILLED"
    with pytest.raises(OrderStateError):
        cancel_order(filled)
    with pytest.raises(OrderStateError):
        apply_fill(filled, PaperFill("late", Decimal("1"), Decimal("100"), Decimal("0"), Decimal("0")))


def test_invalid_amounts_fail_closed():
    with pytest.raises(OrderStateError):
        apply_fill(_order(), PaperFill("bad", Decimal("NaN"), Decimal("100"), Decimal("0"), Decimal("0")))
    with pytest.raises(OrderStateError):
        PaperFill("too-precise", Decimal("1.000000001"), Decimal("100"),
                  Decimal("0"), Decimal("0"))
