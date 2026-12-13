"""Synthetic-only Paper commands with transaction-local risk checks."""

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, Engine
from toss_trading.adapters.persistence.transactions import command_transaction, read_connection

from toss_trading.adapters.persistence.models import (
    account_ledger, candle, data_source, dataset_version, instrument,
    paper_account, paper_order, risk_event, risk_policy, system_event,
    exchange, market_session, strategy_run,
)
from toss_trading.adapters.persistence.paper_repository import (
    PaperCommandBlocked, record_approved_order, record_paper_fill,
)
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.market.models import MarketDataset
from toss_trading.domain.risk.policy import (
    MarketEvidence, OrderExposure, RiskPolicy, assess_order,
)


class RiskBlocked(PaperCommandBlocked):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _market(conn, dataset_version_id: UUID, instrument_id: UUID,
            bar_start_at: datetime) -> tuple[MarketEvidence, str]:
    row = conn.execute(select(
        instrument.c.symbol, instrument.c.currency, instrument.c.source_id,
        candle.c.close, candle.c.available_at, candle.c.quality_status,
        dataset_version.c.content_hash, dataset_version.c.rights_snapshot,
        dataset_version.c.source_id.label("dataset_source_id"),
        data_source.c.kind, data_source.c.rights_status, data_source.c.display_allowed,
        data_source.c.valid_until,
    ).select_from(candle).join(instrument, candle.c.instrument_id == instrument.c.id)
        .join(dataset_version, candle.c.dataset_version_id == dataset_version.c.id)
        .join(data_source, dataset_version.c.source_id == data_source.c.id)
        .where(candle.c.dataset_version_id == dataset_version_id,
               candle.c.instrument_id == instrument_id,
               candle.c.bar_start_at == bar_start_at,
               candle.c.interval == "1d").with_for_update(read=True)).one_or_none()
    if row is None or row.currency != "KRW":
        raise RiskBlocked("DATA_MISSING")
    rights = row.rights_snapshot
    if (not row.display_allowed or row.source_id != row.dataset_source_id
            or not isinstance(rights, dict) or rights.get("mode") != "synthetic"
            or rights.get("rights_status") != row.rights_status
            or rights.get("display_allowed") is not True
            or not rights.get("corporate_actions_confirmed")):
        raise RiskBlocked("DATA_RIGHTS_BLOCKED")
    if row.valid_until is not None and row.valid_until < datetime.now(timezone.utc):
        raise RiskBlocked("DATA_RIGHTS_EXPIRED")
    _verify_synthetic_dataset(conn, dataset_version_id)
    return MarketEvidence(row.symbol, row.kind, row.rights_status,
                          row.quality_status, row.available_at, row.close), row.content_hash


def _verify_synthetic_dataset(conn, dataset_version_id: UUID) -> MarketDataset:
    metadata = conn.execute(select(
        dataset_version.c.seed, dataset_version.c.content_hash,
        dataset_version.c.generator_version, dataset_version.c.calendar_version,
        dataset_version.c.rights_snapshot, dataset_version.c.source_id,
        data_source.c.kind, data_source.c.name, data_source.c.rights_status,
        data_source.c.rights_version, data_source.c.display_allowed,
    ).select_from(dataset_version).join(
        data_source, dataset_version.c.source_id == data_source.c.id)
        .where(dataset_version.c.id == dataset_version_id)
        .with_for_update(read=True)).one_or_none()
    if metadata is None:
        raise RiskBlocked("DATA_MISSING")
    rights = metadata.rights_snapshot
    if (metadata.kind != "SYNTHETIC" or metadata.rights_status != "SYNTHETIC_ONLY"
            or not metadata.display_allowed or not isinstance(rights, dict)
            or rights.get("mode") != "synthetic"
            or rights.get("rights_status") != metadata.rights_status
            or rights.get("display_allowed") is not True
            or rights.get("corporate_actions_confirmed") is not True):
        raise RiskBlocked("DATA_RIGHTS_BLOCKED")
    symbols = rights.get("symbols")
    if (not isinstance(symbols, list) or not symbols
            or any(not isinstance(symbol, str) for symbol in symbols)):
        raise RiskBlocked("DATA_HASH_MISMATCH")
    stored = conn.execute(select(
        instrument.c.symbol, instrument.c.source_id.label("instrument_source_id"),
        instrument.c.market, instrument.c.currency, candle.c.interval,
        candle.c.bar_start_at, candle.c.bar_end_at, candle.c.available_at,
        candle.c.open, candle.c.high, candle.c.low, candle.c.close,
        candle.c.volume, candle.c.quality_status,
    ).select_from(candle).join(instrument, candle.c.instrument_id == instrument.c.id)
        .where(candle.c.dataset_version_id == dataset_version_id)
        .with_for_update(read=True)).all()
    if not stored:
        raise RiskBlocked("DATA_HASH_MISMATCH")
    dates = {row.bar_start_at.date() for row in stored}
    try:
        expected = SyntheticMarketDataProvider().generate(
            seed=metadata.seed, start=min(dates), sessions=len(dates),
            symbols=tuple(symbols))
    except (ValueError, TypeError):
        raise RiskBlocked("DATA_HASH_MISMATCH") from None
    if (expected.content_hash != metadata.content_hash
            or expected.generator_version != metadata.generator_version
            or expected.calendar_version != metadata.calendar_version
            or expected.source_name != metadata.name
            or expected.rights_version != metadata.rights_version
            or len(stored) != len(expected.candles)):
        raise RiskBlocked("DATA_HASH_MISMATCH")
    expected_bars = {(bar.symbol, bar.bar_start_at): bar for bar in expected.candles}
    for row in stored:
        bar = expected_bars.get((row.symbol, row.bar_start_at))
        if (bar is None or row.instrument_source_id != metadata.source_id
                or row.market != "KRX" or row.currency != "KRW" or row.interval != "1d"
                or (row.bar_end_at, row.available_at, row.open, row.high, row.low,
                    row.close, row.volume, row.quality_status) !=
                   (bar.bar_end_at, bar.available_at, bar.open, bar.high, bar.low,
                    bar.close, bar.volume, bar.quality_status)):
            raise RiskBlocked("DATA_HASH_MISMATCH")
    for session in expected.sessions:
        rows = conn.execute(select(
            market_session.c.opens_at, market_session.c.closes_at,
            market_session.c.status, exchange.c.market,
            exchange.c.calendar_version,
        ).select_from(market_session).join(
            exchange, market_session.c.exchange_id == exchange.c.id)
            .where(market_session.c.source_id == metadata.source_id,
                   market_session.c.session_date == session.session_date)
            .with_for_update(read=True)).all()
        if (len(rows) != 1 or rows[0].market != "KRX"
                or rows[0].calendar_version != expected.calendar_version
                or (rows[0].opens_at, rows[0].closes_at, rows[0].status) !=
                   (session.opens_at, session.closes_at, session.status)):
            raise RiskBlocked("DATA_HASH_MISMATCH")
    return expected


def _policy(conn, account_id: UUID, now: datetime, policy_id: UUID | None = None) -> RiskPolicy | None:
    query = select(risk_policy).where(
        risk_policy.c.account_id == account_id,
        risk_policy.c.enabled_at <= now)
    if policy_id is not None:
        query = query.where(risk_policy.c.id == policy_id)
    row = conn.execute(query.order_by(
        risk_policy.c.version.desc()).limit(1).with_for_update(read=True)).one_or_none()
    if row is None:
        return None
    if not isinstance(row.allowed_symbols_json, list):
        raise RiskBlocked("POLICY_INVALID")
    try:
        return RiskPolicy(row.version, tuple(row.allowed_symbols_json),
                          row.max_order_amount, row.max_position_amount,
                          row.max_positions, row.stale_data_limit, row.enabled_at)
    except (ValueError, TypeError):
        raise RiskBlocked("POLICY_INVALID") from None


def _check(conn, account, snapshot, market: MarketEvidence,
           instrument_id: UUID,
           now: datetime, side: str, quantity: Decimal,
           order_price: Decimal, own_reserved_cash: Decimal = Decimal("0"),
           own_reserved_quantity: Decimal = Decimal("0"),
           own_order_id: UUID | None = None,
           run_id: UUID | None = None, extra_cost: Decimal = Decimal(0)) -> None:
    policy_at = now
    policy_id = None
    if run_id is not None:
        checkpoint = conn.scalar(select(strategy_run.c.checkpoint_json).where(
            strategy_run.c.id == run_id, strategy_run.c.account_id == account.id,
            strategy_run.c.state == "RUNNING").with_for_update(read=True))
        if checkpoint is None:
            raise RiskBlocked("RUN_NOT_ACTIVE")
        if "policy_id" in checkpoint:
            policy_id = UUID(checkpoint["policy_id"])
            policy_at = datetime.now(timezone.utc)
    policy = _policy(conn, account.id, policy_at, policy_id)
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        held = snapshot.quantities.get(instrument_id, Decimal("0"))
        pending_rows = conn.execute(select(
            paper_order.c.id, paper_order.c.instrument_id, paper_order.c.side,
            paper_order.c.quantity, paper_order.c.filled_quantity,
            paper_order.c.limit_price,
        ).where(paper_order.c.account_id == account.id,
                paper_order.c.status.in_(("OPEN", "PARTIALLY_FILLED")))).all()
        pending_symbols = set()
        pending_value = Decimal("0")
        for pending in pending_rows:
            if pending.side != "BUY":
                continue
            pending_symbols.add(pending.instrument_id)
            if pending.instrument_id == instrument_id:
                remaining = pending.quantity - pending.filled_quantity
                if pending.id == own_order_id:
                    remaining -= quantity
                pending_value += max(Decimal("0"), remaining) * pending.limit_price
        existing_symbols = {key for key, value in snapshot.quantities.items() if value > 0} | pending_symbols
        exposure = OrderExposure(
            account.status, account.recovery_state, side, market.symbol,
            quantity, order_price,
            max(Decimal(0), snapshot.cash - snapshot.reserved_cash + own_reserved_cash - extra_cost),
            held, held * market.price + pending_value,
            max(Decimal("0"), snapshot.reserved_quantities.get(
                instrument_id, Decimal("0"))
                - own_reserved_quantity),
            len(existing_symbols), instrument_id in existing_symbols)
        source = (("TOSS_PAPER", "NO_QUOTE_RETENTION") if account.mode == "TOSS_PAPER"
                  else ("SYNTHETIC", "SYNTHETIC_ONLY"))
        decision = assess_order(policy, market, exposure, now, policy_at=policy_at, source=source)
    if not decision.allowed:
        raise RiskBlocked(decision.code)


def _record_block(engine: Engine | Connection, account_id: UUID, code: str, now: datetime) -> None:
    with command_transaction(engine) as conn:
        conn.execute(risk_event.insert().values(
            id=uuid4(), account_id=account_id, order_id=None, policy_id=None,
            code=code, decision="BLOCK", observed_json={"mode": "SYNTHETIC_PAPER"},
            occurred_at=now))


def _repository_block_code(error: PaperCommandBlocked) -> str:
    message = str(error)
    if message in {"insufficient available cash", "fill would spend reserved cash"}:
        return "INSUFFICIENT_CASH"
    if message in {"insufficient available quantity", "insufficient quantity at fill"}:
        return "INSUFFICIENT_QUANTITY"
    if message == "fill violates limit price":
        return "LIMIT_PRICE"
    if message in {"paper account is not ready"}:
        return "ACCOUNT_STOPPED"
    if message == "paper account mode mismatch":
        return "ACCOUNT_MODE_MISMATCH"
    if message == "terminal order cannot fill":
        return "ORDER_TERMINAL"
    return "PAPER_COMMAND_BLOCKED"


def submit_paper_order(engine: Engine | Connection, *, account_id: UUID, instrument_id: UUID,
                       dataset_version_id: UUID, bar_start_at: datetime,
                       client_order_key: str, side: str, quantity: Decimal,
                       limit_price: Decimal, reserved_amount: Decimal,
                       now: datetime, strategy_run_id: UUID | None = None) -> UUID:
    if now.tzinfo is None:
        raise ValueError("Paper decision time must be aware")
    try:
        def check(conn, account, snapshot, _order):
            market, _ = _market(conn, dataset_version_id, instrument_id, bar_start_at)
            _check(conn, account, snapshot, market, instrument_id,
                   now, side, quantity, limit_price, run_id=strategy_run_id)

        return record_approved_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            client_order_key=client_order_key, side=side, quantity=quantity,
            limit_price=limit_price, reserved_amount=reserved_amount,
            submitted_at=now, risk_check=check, strategy_run_id=strategy_run_id)
    except RiskBlocked as error:
        _record_block(engine, account_id, error.code, now)
        raise
    except PaperCommandBlocked as error:
        code = _repository_block_code(error)
        _record_block(engine, account_id, code, now)
        raise RiskBlocked(code) from None


def fill_paper_order(engine: Engine | Connection, *, order_id: UUID,
                     dataset_version_id: UUID, bar_start_at: datetime,
                     fill_key: str, quantity: Decimal, fee: Decimal,
                     tax: Decimal, slippage: Decimal, now: datetime) -> UUID:
    if now.tzinfo is None:
        raise ValueError("Paper fill time must be aware")
    market_error = None
    with read_connection(engine) as conn:
        order = conn.execute(select(paper_order.c.account_id, paper_order.c.instrument_id)
                             .where(paper_order.c.id == order_id)).one_or_none()
        if order is None:
            raise ValueError("paper order missing")
        try:
            market, content_hash = _market(conn, dataset_version_id, order.instrument_id, bar_start_at)
        except RiskBlocked as error:
            market_error = error
    if market_error is not None:
        _record_block(engine, order.account_id, market_error.code, now)
        raise market_error
    try:
        def check(conn, account, snapshot, locked_order):
            current_market, current_hash = _market(
                conn, dataset_version_id, locked_order.instrument_id, bar_start_at)
            if current_market != market or current_hash != content_hash:
                raise RiskBlocked("DATA_CHANGED")
            if current_market.available_at <= locked_order.submitted_at:
                raise RiskBlocked("SAME_BAR_FILL")
            reserved_cash = conn.scalar(select(func.coalesce(
                func.sum(account_ledger.c.reserved_cash_delta), 0)).where(
                account_ledger.c.order_id == order_id))
            reserved_quantity = conn.scalar(select(func.coalesce(
                func.sum(account_ledger.c.reserved_quantity_delta), 0)).where(
                account_ledger.c.order_id == order_id))
            _check(conn, account, snapshot, current_market, locked_order.instrument_id, now,
                   locked_order.side, quantity, current_market.price,
                   reserved_cash, reserved_quantity, order_id, locked_order.strategy_run_id)

        return record_paper_fill(
            engine, order_id=order_id, fill_key=fill_key,
            quantity=quantity, price=market.price, fee=fee, tax=tax,
            slippage=slippage, data_snapshot_hash=content_hash,
            filled_at=now, risk_check=check)
    except RiskBlocked as error:
        _record_block(engine, order.account_id, error.code, now)
        raise
    except PaperCommandBlocked as error:
        code = _repository_block_code(error)
        _record_block(engine, order.account_id, code, now)
        raise RiskBlocked(code) from None


def emergency_stop_all(engine: Engine | Connection, *, reason_code: str) -> int:
    if not reason_code or len(reason_code) > 64:
        raise ValueError("invalid stop reason")
    now = datetime.now(timezone.utc)
    with command_transaction(engine) as conn:
        lock_paper_control(conn)
        accounts = conn.execute(select(paper_account.c.id).where(
            paper_account.c.status != "EMERGENCY_STOP").order_by(
                paper_account.c.id).with_for_update()).all()
        for row in accounts:
            conn.execute(paper_account.update().where(
                paper_account.c.id == row.id).values(status="EMERGENCY_STOP"))
            conn.execute(strategy_run.update().where(
                strategy_run.c.account_id == row.id,
                strategy_run.c.state.in_(("RUNNING", "PAUSED", "PAUSED_RECOVERY"))
            ).values(state="STOPPED", stopped_at=now))
            conn.execute(system_event.insert().values(
                id=uuid4(), kind="PAPER_STOP", severity="CRITICAL",
                subject_type="PAPER_ACCOUNT", subject_id=row.id,
                message_code=reason_code, context_json={"mode": "PAPER"},
                occurred_at=now))
    return len(accounts)


def lock_paper_control(conn) -> None:
    conn.execute(select(func.pg_advisory_xact_lock(0x54535343,
                                                   func.hashtext(func.current_schema()))))
