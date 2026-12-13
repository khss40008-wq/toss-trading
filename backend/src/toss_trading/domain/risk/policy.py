"""Pure order and fill risk assessment; no broker or database access."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_EVEN, localcontext


@dataclass(frozen=True)
class RiskPolicy:
    version: int
    allowed_symbols: tuple[str, ...]
    max_order_amount: Decimal
    max_position_amount: Decimal
    max_positions: int
    stale_data_limit: int
    enabled_at: datetime

    def __post_init__(self) -> None:
        if (self.version < 1 or not self.allowed_symbols
                or len(set(self.allowed_symbols)) != len(self.allowed_symbols)
                or any(not symbol for symbol in self.allowed_symbols)
                or not _positive(self.max_order_amount)
                or not _positive(self.max_position_amount)
                or self.max_positions < 1 or self.stale_data_limit < 1
                or self.enabled_at.tzinfo is None):
            raise ValueError("invalid paper risk policy")


@dataclass(frozen=True)
class MarketEvidence:
    symbol: str
    source_kind: str
    rights_status: str
    quality_status: str
    available_at: datetime
    price: Decimal


@dataclass(frozen=True)
class OrderExposure:
    account_status: str
    recovery_state: str
    side: str
    symbol: str
    quantity: Decimal
    price: Decimal
    available_cash: Decimal
    position_quantity: Decimal
    position_value: Decimal
    reserved_quantity: Decimal
    position_count: int
    symbol_has_exposure: bool = False


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    code: str


def _positive(value: Decimal) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def assess_order(policy: RiskPolicy | None, market: MarketEvidence,
                 exposure: OrderExposure, now: datetime, *,
                 policy_at: datetime | None = None,
                 source: tuple[str, str] = ("SYNTHETIC", "SYNTHETIC_ONLY")) -> RiskDecision:
    def block(code: str) -> RiskDecision:
        return RiskDecision(False, code)

    if exposure.account_status != "READY":
        return block("ACCOUNT_STOPPED")
    if exposure.recovery_state != "OK":
        return block("RECOVERY_PAUSED")
    if policy is None or (policy_at or now) < policy.enabled_at:
        return block("POLICY_MISSING")
    if (market.source_kind, market.rights_status) != source:
        return block("DATA_RIGHTS_BLOCKED")
    if market.quality_status != "OK":
        return block("DATA_QUALITY_BLOCKED")
    if (now.tzinfo is None or market.available_at.tzinfo is None
            or market.available_at > now
            or (now - market.available_at).total_seconds() > policy.stale_data_limit):
        return block("DATA_STALE")
    if market.symbol != exposure.symbol or market.symbol not in policy.allowed_symbols:
        return block("SYMBOL_BLOCKED")
    if (exposure.side not in {"BUY", "SELL"}
            or not _positive(exposure.quantity) or not _positive(exposure.price)
            or not _positive(market.price)
            or not all(isinstance(value, Decimal) and value.is_finite() and value >= 0
                       for value in (exposure.available_cash, exposure.position_quantity,
                                     exposure.position_value, exposure.reserved_quantity))
            or exposure.position_count < 0):
        return block("INVALID_INPUT")
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        amount = exposure.quantity * exposure.price
        if amount > policy.max_order_amount:
            return block("ORDER_LIMIT")
        if exposure.side == "BUY":
            if amount > exposure.available_cash:
                return block("INSUFFICIENT_CASH")
            if exposure.position_value + amount > policy.max_position_amount:
                return block("POSITION_LIMIT")
            if (not exposure.symbol_has_exposure
                    and exposure.position_count >= policy.max_positions):
                return block("POSITION_COUNT_LIMIT")
        elif exposure.position_quantity - exposure.reserved_quantity < exposure.quantity:
            return block("INSUFFICIENT_QUANTITY")
    return RiskDecision(True, "ALLOWED")
