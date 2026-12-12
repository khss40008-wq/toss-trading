"""Explicit synthetic backtest costs, separate from broker and Paper fills."""

from dataclasses import dataclass
from decimal import Decimal, localcontext, ROUND_HALF_EVEN


SCALE = Decimal("0.00000001")


@dataclass(frozen=True)
class CostModel:
    fee_bps: Decimal
    sell_tax_bps: Decimal
    slippage_bps: Decimal

    def __post_init__(self) -> None:
        for value in (self.fee_bps, self.sell_tax_bps, self.slippage_bps):
            if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value < Decimal("10000"):
                raise ValueError("invalid cost rate")


@dataclass(frozen=True)
class ModeledCost:
    execution_price: Decimal
    gross: Decimal
    fee: Decimal
    tax: Decimal
    slippage: Decimal


def price_and_cost(model: CostModel, side: str, quantity: Decimal, price: Decimal) -> ModeledCost:
    if side not in {"BUY", "SELL"}:
        raise ValueError("invalid side")
    if (not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= 0
            or not isinstance(price, Decimal) or not price.is_finite() or price <= 0):
        raise ValueError("invalid quantity or price")
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        raw_price = price * (Decimal("1") + (Decimal("1") if side == "BUY" else Decimal("-1"))
                             * model.slippage_bps / Decimal("10000"))
        execution_price = raw_price.quantize(SCALE)
        gross = (quantity * execution_price).quantize(SCALE)
        fee = (gross * model.fee_bps / Decimal("10000")).quantize(SCALE)
        tax = ((gross * model.sell_tax_bps / Decimal("10000")).quantize(SCALE)
               if side == "SELL" else Decimal("0"))
        slippage = (abs(execution_price - price) * quantity).quantize(SCALE)
        return ModeledCost(execution_price, gross, fee, tax, slippage)
