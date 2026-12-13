"""Apply transient Toss quotes to the existing virtual account ledger."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, localcontext
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from toss_trading.adapters.persistence.models import data_source, instrument, paper_account, paper_fill, paper_order
from toss_trading.adapters.persistence.paper_repository import (
    LedgerInvariantError, OrderConflict, PaperCommandBlocked, _reserved_for_order, expire_paper_order,
    record_approved_order, record_paper_fill,
)
from toss_trading.adapters.persistence.transactions import command_transaction, read_connection
from toss_trading.application.paper_commands import RiskBlocked, _check, _repository_block_code
from toss_trading.application.toss_paper import MarketSample
from toss_trading.domain.paper.quote_execution import QuotePaperOrder, evaluate_quote
from toss_trading.domain.risk.policy import MarketEvidence

MODE = "TOSS_PAPER"
COST_MODEL = "paper-krw-5bp-fee-20bp-sell-v1"
_SOURCE_ID = uuid5(NAMESPACE_URL, "toss-trading:paper-instrument-registry")
_FILL_KEY = "toss-paper-limit-v1"
_MAX_QUOTE_AGE = 30
_KST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class PaperOrderCheck:
    code: str
    fill_id: UUID | None = None


def _costs(side: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    with localcontext() as context:
        context.prec = 38
        fee = (amount * Decimal("0.0005")).to_integral_value(rounding=ROUND_CEILING)
        tax = ((amount * Decimal("0.002")).to_integral_value(rounding=ROUND_CEILING)
               if side == "SELL" else Decimal(0))
    return fee, tax


def _instrument_id(conn, symbol: str) -> UUID:
    instrument_id = uuid5(_SOURCE_ID, symbol)
    conn.execute(insert(data_source).values(
        id=_SOURCE_ID, kind=MODE, name="Toss Paper instrument registry", rights_status="NO_QUOTE_RETENTION",
        rights_version="paper-registry-v1", display_allowed=False,
    ).on_conflict_do_nothing(index_elements=["id"]))
    source = conn.execute(select(data_source.c.kind, data_source.c.rights_status).where(
        data_source.c.id == _SOURCE_ID).with_for_update(read=True)).one()
    if tuple(source) != (MODE, "NO_QUOTE_RETENTION"):
        raise RiskBlocked("INSTRUMENT_IDENTITY_MISMATCH")
    conn.execute(insert(instrument).values(
        id=instrument_id, market="KRX", symbol=symbol, name=symbol, currency="KRW",
        listed_from=date(1970, 1, 1), source_id=_SOURCE_ID,
    ).on_conflict_do_nothing(index_elements=["id"]))
    identity = conn.execute(select(instrument.c.source_id, instrument.c.symbol, instrument.c.market, instrument.c.currency)
                            .where(instrument.c.id == instrument_id).with_for_update(read=True)).one()
    if tuple(identity) != (_SOURCE_ID, symbol, "KRX", "KRW"):
        raise RiskBlocked("INSTRUMENT_IDENTITY_MISMATCH")
    return instrument_id


def _account_ready(conn, account_id: UUID) -> None:
    account = conn.execute(select(paper_account.c.mode, paper_account.c.status, paper_account.c.recovery_state)
                           .where(paper_account.c.id == account_id).with_for_update()).one_or_none()
    if account is None or account.mode != MODE:
        raise RiskBlocked("ACCOUNT_MODE_MISMATCH")
    if account.status != "READY" or account.recovery_state != "OK":
        raise RiskBlocked("ACCOUNT_STOPPED")


def _market(sample: MarketSample, now: datetime) -> MarketEvidence:
    quote = sample.quote
    if (sample.session is None or sample.session.is_open is not True
            or not sample.session.opens_at <= now < sample.session.closes_at):
        raise RiskBlocked("OUTSIDE_SESSION")
    if (not sample.session.opens_at <= quote.observed_at <= sample.checked_at <= now
            or (now - quote.observed_at).total_seconds() > _MAX_QUOTE_AGE):
        raise RiskBlocked("DATA_STALE")
    return MarketEvidence(quote.symbol, MODE, "NO_QUOTE_RETENTION", "OK", quote.observed_at, quote.price)


def submit_toss_order(database, *, account_id: UUID, client_order_key: str, side: str,
                      quantity: Decimal, limit_price: Decimal, sample: MarketSample,
                      clock=lambda: datetime.now(timezone.utc)) -> UUID:
    with localcontext() as context:
        context.prec = 38
        amount = quantity * limit_price
        fee, _ = _costs(side, amount)
        reserved = amount + fee if side == "BUY" else Decimal(0)
    fault = None
    with command_transaction(database) as conn:
        _account_ready(conn, account_id)
        existing = conn.execute(select(paper_order, instrument.c.symbol, instrument.c.source_id)
                                .join(instrument).where(paper_order.c.account_id == account_id,
                                                        paper_order.c.client_order_key == client_order_key)).one_or_none()
        if existing is not None:
            if ((existing.source_id, existing.symbol, existing.side, existing.quantity, existing.limit_price)
                    != (_SOURCE_ID, sample.quote.symbol, side, quantity, limit_price)):
                raise OrderConflict("same order key has different input")
            return existing.id
        now = clock()
        market = _market(sample, now)
        instrument_id = _instrument_id(conn, market.symbol)

        def risk_check(locked, account, snapshot, _order):
            _check(locked, account, snapshot, market, instrument_id, now, side, quantity, limit_price,
                   extra_cost=fee if side == "BUY" else Decimal(0))

        try:
            order_id = record_approved_order(
                conn, account_id=account_id, instrument_id=instrument_id, client_order_key=client_order_key,
                side=side, quantity=quantity, limit_price=limit_price, reserved_amount=reserved,
                submitted_at=now, risk_check=risk_check, expected_mode=MODE)
        except LedgerInvariantError as error:
            fault = error
        except PaperCommandBlocked as error:
            if isinstance(error, RiskBlocked):
                raise
            raise RiskBlocked(_repository_block_code(error)) from None
    if fault is not None:
        raise fault
    return order_id


_TOSS_ORDERS = select(paper_order, instrument.c.symbol).join(
    instrument, instrument.c.id == paper_order.c.instrument_id,
).join(paper_account, paper_account.c.id == paper_order.c.account_id).where(
    instrument.c.source_id == _SOURCE_ID, paper_account.c.mode == MODE,
)


def toss_order(database, order_id: UUID):
    with read_connection(database) as conn:
        return conn.execute(_TOSS_ORDERS.where(paper_order.c.id == order_id)).one_or_none()


def toss_order_expired(submitted_at: datetime, now: datetime) -> bool:
    return submitted_at.astimezone(_KST).date() < now.astimezone(_KST).date()


def check_toss_order(database, order_id: UUID, sample: MarketSample | None,
                     *, clock=lambda: datetime.now(timezone.utc)) -> PaperOrderCheck:
    fault = None
    with command_transaction(database) as conn:
        order = toss_order(conn, order_id)
        if order is None:
            raise RiskBlocked("ORDER_NOT_FOUND")
        _account_ready(conn, order.account_id)
        order = conn.execute(_TOSS_ORDERS.where(paper_order.c.id == order_id)).one()
        if order.status not in {"OPEN", "PARTIALLY_FILLED"}:
            fill_id = conn.scalar(select(paper_fill.c.id).where(
                paper_fill.c.order_id == order_id, paper_fill.c.fill_key == _FILL_KEY))
            return PaperOrderCheck(order.status, fill_id)
        now = clock()
        if toss_order_expired(order.submitted_at, now):
            try:
                expire_paper_order(conn, order_id=order_id, expired_at=now)
            except LedgerInvariantError as error:
                fault = error
            if fault is None:
                return PaperOrderCheck("EXPIRED")
        elif sample is None or sample.session is None:
            return PaperOrderCheck("OUTSIDE_SESSION")
        else:
            try:
                return _match_toss_order(conn, order, sample, now)
            except LedgerInvariantError as error:
                fault = error
            except PaperCommandBlocked as error:
                if isinstance(error, RiskBlocked):
                    raise
                raise RiskBlocked(_repository_block_code(error)) from None
    if fault is not None:
        raise fault


def _match_toss_order(conn, order, sample: MarketSample, now: datetime) -> PaperOrderCheck:
    order_id = order.id
    decision = evaluate_quote(
        QuotePaperOrder(order.symbol, order.side, order.limit_price, order.submitted_at),
        sample.quote, sample.session, now=now, max_age_seconds=_MAX_QUOTE_AGE)
    if decision.simulated_price is None:
        return PaperOrderCheck(decision.code)
    market = _market(sample, now)
    with localcontext() as context:
        context.prec = 38
        remaining = order.quantity - order.filled_quantity
        fee, tax = _costs(order.side, remaining * decision.simulated_price)

    def risk_check(locked, account, snapshot, _order):
        reserve = _reserved_for_order(locked, order_id, order.side)
        _check(locked, account, snapshot, market, order.instrument_id, now, order.side, remaining,
               decision.simulated_price, reserve if order.side == "BUY" else Decimal(0),
               reserve if order.side == "SELL" else Decimal(0), order_id,
               extra_cost=fee if order.side == "BUY" else Decimal(0))

    # Digest only virtual execution identity. Raw quote payload, price and timestamp are not persisted.
    proof = sha256(f"{_FILL_KEY}:{COST_MODEL}:{order_id}:{now.isoformat()}".encode()).hexdigest()
    fill_id = record_paper_fill(
        conn, order_id=order_id, fill_key=_FILL_KEY, quantity=remaining, price=decision.simulated_price,
        fee=fee, tax=tax, slippage=Decimal(0), data_snapshot_hash=proof, filled_at=now,
        risk_check=risk_check, expected_mode=MODE)
    return PaperOrderCheck("FILLED", fill_id)
