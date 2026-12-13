"""Offline review of domestic limit intents. No transport or Live activation."""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Context, Decimal, localcontext
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from toss_trading.domain.decimal_utils import canonical_decimal


@dataclass(frozen=True)
class LimitIntent:
    account_seq: int
    strategy_fingerprint: str
    symbol: str
    side: str
    quantity: int
    limit_price: Decimal
    decided_at: datetime
    sequence: int
    fee_buffer: Decimal = Decimal("0")


@dataclass(frozen=True)
class RiskLimits:
    account_seq: int
    strategy_fingerprint: str
    symbols: frozenset[str]
    max_order: Decimal
    max_symbol_exposure: Decimal
    max_account_exposure: Decimal
    max_daily_loss: Decimal
    max_age_seconds: int


@dataclass(frozen=True)
class AccountEvidence:
    account_seq: int
    symbol: str
    observed_at: datetime
    available_cash: Decimal
    sellable_quantity: int
    symbol_exposure: Decimal
    account_exposure: Decimal
    net_daily_pnl: Decimal | None
    pending_submission_unknown: bool


@dataclass(frozen=True)
class TradingWindow:
    opens_at: datetime
    closes_at: datetime
    is_open: bool


@dataclass(frozen=True)
class DryRunProposal:
    client_order_id: str
    request_hash: str
    notional: Decimal
    mode: str = "DRY_RUN"


class DryRunBlocked(ValueError):
    pass


def _bounded(value: object) -> bool:
    return (isinstance(value, Decimal) and value.is_finite()
            and -Decimal("1e20") < value < Decimal("1e20")
            and -8 <= value.as_tuple().exponent <= 20)


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def prepare_dry_run(intent: LimitIntent, limits: RiskLimits | None, account: AccountEvidence,
                    session: TradingWindow, *, now: datetime, stopped: bool = False) -> DryRunProposal:
    return _prepare(intent, limits, account, session, now=now, stopped=stopped, require_daily_pnl=True)


def prepare_manual_limit(intent: LimitIntent, limits: RiskLimits, account: AccountEvidence,
                          session: TradingWindow, *, now: datetime) -> DryRunProposal:
    """First attended order with a separately verified per-order downside budget."""
    return _prepare(intent, limits, account, session, now=now, stopped=False, require_daily_pnl=False)


def _prepare(intent: LimitIntent, limits: RiskLimits | None, account: AccountEvidence,
             session: TradingWindow, *, now: datetime, stopped: bool, require_daily_pnl: bool) -> DryRunProposal:
    if stopped is not False:
        raise DryRunBlocked("EMERGENCY_STOP")
    if limits is None:
        raise DryRunBlocked("POLICY_MISSING")
    if (type(intent.account_seq) is not int or type(account.account_seq) is not int
            or type(limits.account_seq) is not int or not 0 < intent.account_seq < 2**63
            or intent.account_seq != account.account_seq or intent.account_seq != limits.account_seq):
        raise DryRunBlocked("ACCOUNT_MISMATCH")
    if (not isinstance(intent.strategy_fingerprint, str)
            or not re.fullmatch("[0-9a-f]{64}", intent.strategy_fingerprint)
            or intent.strategy_fingerprint != limits.strategy_fingerprint):
        raise DryRunBlocked("STRATEGY_MISMATCH")
    if (not isinstance(intent.symbol, str) or not re.fullmatch("[A-Z0-9]{6}", intent.symbol)
            or intent.symbol not in limits.symbols or account.symbol != intent.symbol):
        raise DryRunBlocked("SYMBOL_BLOCKED")
    if account.pending_submission_unknown is not False:
        raise DryRunBlocked("UNRESOLVED_SUBMISSION")
    if (not all(_aware(at) for at in (now, intent.decided_at, session.opens_at, session.closes_at))
            or session.is_open is not True
            or not session.opens_at <= intent.decided_at <= now < session.closes_at):
        raise DryRunBlocked("OUTSIDE_SESSION")
    if type(limits.max_age_seconds) is not int or not 1 <= limits.max_age_seconds <= 300:
        raise DryRunBlocked("POLICY_INVALID")
    if (not _aware(account.observed_at) or account.observed_at > now
            or (now - account.observed_at).total_seconds() > limits.max_age_seconds):
        raise DryRunBlocked("STALE_ACCOUNT")
    if (now - intent.decided_at).total_seconds() > limits.max_age_seconds:
        raise DryRunBlocked("STALE_SIGNAL")
    if (intent.side not in ("BUY", "SELL") or type(intent.quantity) is not int
            or not 0 < intent.quantity < 2**31 or type(intent.sequence) is not int or intent.sequence < 0
            or not _bounded(intent.limit_price) or intent.limit_price <= 0
            or intent.limit_price != intent.limit_price.to_integral_value()
            or not _bounded(intent.fee_buffer) or intent.fee_buffer < 0):
        raise DryRunBlocked("INVALID_ORDER")
    if any(not _bounded(cap) or cap <= 0 for cap in (
            limits.max_order, limits.max_symbol_exposure, limits.max_account_exposure, limits.max_daily_loss)):
        raise DryRunBlocked("POLICY_INVALID")
    if (any(not _bounded(value) or value < 0 for value in (
            account.available_cash, account.symbol_exposure, account.account_exposure))
            or (require_daily_pnl and not _bounded(account.net_daily_pnl))
            or account.symbol_exposure > account.account_exposure
            or type(account.sellable_quantity) is not int or account.sellable_quantity < 0):
        raise DryRunBlocked("EVIDENCE_INVALID")
    with localcontext(Context(prec=48)):
        notional = intent.limit_price * intent.quantity
        if require_daily_pnl and account.net_daily_pnl <= -limits.max_daily_loss:
            raise DryRunBlocked("DAILY_LOSS_LIMIT")
        if notional > limits.max_order:
            raise DryRunBlocked("ORDER_LIMIT")
        if intent.side == "BUY":
            if account.symbol_exposure + notional > limits.max_symbol_exposure:
                raise DryRunBlocked("SYMBOL_LIMIT")
            if account.account_exposure + notional > limits.max_account_exposure:
                raise DryRunBlocked("ACCOUNT_LIMIT")
            if notional + intent.fee_buffer > account.available_cash:
                raise DryRunBlocked("INSUFFICIENT_CASH")
        elif intent.quantity > account.sellable_quantity:
            raise DryRunBlocked("INSUFFICIENT_QUANTITY")
    decision = [intent.account_seq, intent.strategy_fingerprint, intent.symbol,
                intent.decided_at.astimezone(timezone.utc).isoformat(), intent.sequence]
    client_order_id = str(uuid5(NAMESPACE_URL, json.dumps(["toss-kr-limit", *decision])))
    request_hash = sha256(json.dumps(
        [client_order_id, intent.side, str(intent.quantity), canonical_decimal(intent.limit_price)],
        separators=(",", ":"),
    ).encode()).hexdigest()
    return DryRunProposal(client_order_id, request_hash, notional)
