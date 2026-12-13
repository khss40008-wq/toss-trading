"""Atomic virtual-order accounting. No start command or broker client lives here."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from functools import wraps
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, Engine
from toss_trading.adapters.persistence.transactions import command_transaction

from toss_trading.adapters.persistence.models import (
    account_ledger, paper_account, paper_fill, paper_order, position,
)
from toss_trading.domain.paper.order import (
    OrderStateError, PaperFill, PaperOrder, apply_fill, cancel_order, expire_order,
)
from toss_trading.domain.portfolio import AccountSnapshot


SCALE = Decimal("0.00000001")


class LedgerInvariantError(ValueError):
    pass


class OrderConflict(ValueError):
    pass


class PaperCommandBlocked(ValueError):
    pass


def _fixed_decimal(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with localcontext() as context:
            context.prec = 38
            context.rounding = ROUND_HALF_EVEN
            return fn(*args, **kwargs)
    return wrapped


def _money(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("invalid paper amount")
    rounded = _rounded_money(value)
    if value != rounded:
        raise ValueError("paper amount exceeds 8 decimal places")
    return rounded


def _rounded_money(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("invalid paper amount")
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        return value.quantize(SCALE)


def _order_fills(conn: Connection, order_id: UUID) -> tuple[PaperFill, ...]:
    rows = conn.execute(select(paper_fill).where(paper_fill.c.order_id == order_id)
                        .order_by(paper_fill.c.filled_at, paper_fill.c.id)).all()
    return tuple(PaperFill(row.fill_key, row.quantity, row.price,
                           row.fee, row.tax, row.slippage) for row in rows)


def _replay_account(conn: Connection, account) -> AccountSnapshot:
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        return _replay_account_fixed(conn, account)


def _replay_account_fixed(conn: Connection, account) -> AccountSnapshot:
    orders = conn.execute(select(paper_order).where(
        paper_order.c.account_id == account.id)).all()
    fill_records = {}
    for order in orders:
        stored_fills = conn.execute(select(paper_fill).where(
            paper_fill.c.order_id == order.id)).all()
        fills = tuple(PaperFill(row.fill_key, row.quantity, row.price,
                                row.fee, row.tax, row.slippage) for row in stored_fills)
        if sum((fill.quantity for fill in fills), Decimal("0")) != order.filled_quantity:
            raise LedgerInvariantError("paper fill total differs from filled_quantity")
        try:
            PaperOrder(order.id, order.account_id, order.instrument_id, order.side,
                       order.quantity, order.filled_quantity, order.status,
                       order.version, fills)
        except OrderStateError as error:
            raise LedgerInvariantError("paper order state differs from fill total") from error
        if (order.status in {"CANCELLED", "EXPIRED"}
                and order.filled_quantity >= order.quantity):
            raise LedgerInvariantError("paper order state differs from fill total")
        for row in stored_fills:
            fill_records[row.id] = (order, row)
    cash = account.initial_cash
    reserved_cash = Decimal("0")
    quantities: dict[UUID, Decimal] = {}
    reserved_quantities: dict[UUID, Decimal] = {}
    rows = conn.execute(select(account_ledger).where(
        account_ledger.c.account_id == account.id).order_by(
        account_ledger.c.occurred_at, account_ledger.c.id)).all()
    _verify_fill_ledger_and_positions(conn, account.id, orders, fill_records, rows)
    for row in rows:
        cash += row.cash_delta
        reserved_cash += row.reserved_cash_delta
        if row.instrument_id is not None:
            quantities[row.instrument_id] = quantities.get(row.instrument_id, Decimal("0")) + row.quantity_delta
            reserved_quantities[row.instrument_id] = (
                reserved_quantities.get(row.instrument_id, Decimal("0")) + row.reserved_quantity_delta)
    if cash < 0 or reserved_cash < 0 or cash < reserved_cash:
        raise LedgerInvariantError("paper cash or reservation is inconsistent")
    projected = {row.instrument_id: row.quantity for row in conn.execute(
        select(position.c.instrument_id, position.c.quantity).where(
            position.c.account_id == account.id))}
    for instrument_id in set(quantities) | set(projected) | set(reserved_quantities):
        total = quantities.get(instrument_id, Decimal("0"))
        held = projected.get(instrument_id, Decimal("0"))
        reserved = reserved_quantities.get(instrument_id, Decimal("0"))
        if total != held or total < 0 or reserved < 0 or reserved > total:
            raise LedgerInvariantError("paper position differs from ledger replay")
    return AccountSnapshot(cash, reserved_cash, quantities, reserved_quantities)


def _verify_fill_ledger_and_positions(conn: Connection, account_id: UUID,
                                      orders, fill_records: dict, ledger_rows) -> None:
    fill_events = {}
    order_map = {order.id: order for order in orders}
    reserved_by_order = {order.id: Decimal("0") for order in orders}
    expected_reserved = {order.id: Decimal("0") for order in orders}
    remaining_by_order = {order.id: order.quantity for order in orders}
    reserve_count = {order.id: 0 for order in orders}
    cancel_count = {order.id: 0 for order in orders}
    expire_count = {order.id: 0 for order in orders}
    positions: dict[UUID, tuple[Decimal, Decimal, Decimal]] = {}
    fill_times = set()
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        for event in ledger_rows:
            order_for_event = order_map.get(event.order_id)
            if order_for_event is None or event.instrument_id != order_for_event.instrument_id:
                raise LedgerInvariantError("ledger event has no matching paper order")
            reserved_by_order[event.order_id] += (
                event.reserved_cash_delta if order_for_event.side == "BUY"
                else event.reserved_quantity_delta)
            if (order_for_event.side == "BUY" and event.reserved_quantity_delta != 0
                    or order_for_event.side == "SELL" and event.reserved_cash_delta != 0):
                raise LedgerInvariantError("ledger reserves the wrong asset")
            if event.event_type != "FILL":
                if (event.event_type not in {"RESERVE", "CANCEL", "EXPIRE"}
                        or event.fill_id is not None or event.cash_delta != 0
                        or event.quantity_delta != 0):
                    raise LedgerInvariantError("unexpected paper ledger event")
                if event.event_type == "RESERVE":
                    reserve_count[event.order_id] += 1
                    if (event.occurred_at != order_for_event.submitted_at
                            or (order_for_event.side == "BUY" and
                                event.reserved_cash_delta < order_for_event.quantity * order_for_event.limit_price)
                            or (order_for_event.side == "SELL" and
                                event.reserved_quantity_delta != order_for_event.quantity)):
                        raise LedgerInvariantError("paper order reservation is inconsistent")
                    expected_reserved[event.order_id] = (
                        event.reserved_cash_delta if order_for_event.side == "BUY"
                        else event.reserved_quantity_delta)
                else:
                    if event.event_type == "CANCEL":
                        cancel_count[event.order_id] += 1
                    else:
                        expire_count[event.order_id] += 1
                    expected_status = "CANCELLED" if event.event_type == "CANCEL" else "EXPIRED"
                    if (order_for_event.status != expected_status
                            or event.reserved_cash_delta > 0
                            or event.reserved_quantity_delta > 0):
                        raise LedgerInvariantError("paper cancellation is inconsistent")
                    expected_delta = -expected_reserved[event.order_id]
                    actual_delta = (event.reserved_cash_delta if order_for_event.side == "BUY"
                                    else event.reserved_quantity_delta)
                    if actual_delta != expected_delta:
                        raise LedgerInvariantError("paper cancellation release differs from reservation")
                    expected_reserved[event.order_id] = Decimal("0")
                continue
            pair = fill_records.get(event.fill_id)
            if pair is None or event.fill_id in fill_events:
                raise LedgerInvariantError("paper fill ledger is missing or duplicated")
            order, fill = pair
            remaining = remaining_by_order[order.id]
            if remaining < fill.quantity:
                raise LedgerInvariantError("paper fill exceeds replayed remaining quantity")
            release = (expected_reserved[order.id] if fill.quantity == remaining else
                       _rounded_money(expected_reserved[order.id] * fill.quantity / remaining))
            actual_delta = (event.reserved_cash_delta if order.side == "BUY"
                            else event.reserved_quantity_delta)
            if actual_delta != -release:
                raise LedgerInvariantError("paper fill releases the wrong reservation")
            expected_reserved[order.id] -= release
            remaining_by_order[order.id] -= fill.quantity
            if event.occurred_at in fill_times:
                raise LedgerInvariantError("ambiguous same-time paper fills")
            fill_times.add(event.occurred_at)
            expected_cash = (_rounded_money(-fill.quantity * fill.price - fill.fee - fill.tax)
                             if order.side == "BUY" else
                             _rounded_money(fill.quantity * fill.price - fill.fee - fill.tax))
            expected_quantity = fill.quantity if order.side == "BUY" else -fill.quantity
            if (event.order_id != order.id or event.instrument_id != order.instrument_id
                    or event.occurred_at != fill.filled_at
                    or event.cash_delta != expected_cash
                    or event.quantity_delta != expected_quantity
                    or event.reserved_cash_delta > 0
                    or event.reserved_quantity_delta > 0
                    or event.currency != "KRW"):
                raise LedgerInvariantError("paper fill ledger amount differs from fill")
            fill_events[event.fill_id] = event
            old_quantity, old_average, old_realized = positions.get(
                order.instrument_id, (Decimal("0"), Decimal("0"), Decimal("0")))
            if order.side == "BUY":
                new_quantity = old_quantity + fill.quantity
                new_average = _rounded_money((old_quantity * old_average
                                      + fill.quantity * fill.price + fill.fee + fill.tax)
                                     / new_quantity)
                positions[order.instrument_id] = (new_quantity, new_average, old_realized)
            else:
                if old_quantity < fill.quantity:
                    raise LedgerInvariantError("paper sell exceeds replayed position")
                new_quantity = old_quantity - fill.quantity
                realized = _rounded_money((fill.price - old_average) * fill.quantity
                                  - fill.fee - fill.tax)
                positions[order.instrument_id] = (
                    new_quantity, Decimal("0") if new_quantity == 0 else old_average,
                    old_realized + realized)
    if set(fill_events) != set(fill_records):
        raise LedgerInvariantError("paper fill has no ledger event")
    for order in orders:
        reserved = reserved_by_order[order.id]
        if (reserve_count[order.id] != (0 if order.status == "REJECTED" else 1)
                or cancel_count[order.id] != (1 if order.status == "CANCELLED" else 0)
                or expire_count[order.id] != (1 if order.status == "EXPIRED" else 0)
                or reserved != expected_reserved[order.id]
                or remaining_by_order[order.id] != order.quantity - order.filled_quantity
                or reserved < 0
                or (order.status in {"OPEN", "PARTIALLY_FILLED"} and reserved <= 0)
                or (order.status in {"FILLED", "CANCELLED", "EXPIRED", "REJECTED"}
                    and reserved != 0)):
            raise LedgerInvariantError("terminal paper order retains reservation")
    stored_positions = {row.instrument_id: (row.quantity, row.average_cost, row.realized_pnl)
                        for row in conn.execute(select(position).where(
                            position.c.account_id == account_id))}
    if positions != stored_positions:
        raise LedgerInvariantError("paper position cost differs from fill replay")


def replay_account(engine: Engine, account_id: UUID) -> AccountSnapshot:
    with engine.connect() as conn:
        account = conn.execute(select(paper_account).where(paper_account.c.id == account_id)).one_or_none()
        if account is None:
            raise ValueError("paper account missing")
        return _replay_account(conn, account)


def _locked_account(conn: Connection, account_id: UUID, *, allow_stopped: bool = False):
    account = conn.execute(select(paper_account).where(
        paper_account.c.id == account_id).with_for_update()).one_or_none()
    if account is None:
        raise ValueError("paper account missing")
    statuses = {"READY", "EMERGENCY_STOP"} if allow_stopped else {"READY"}
    recovery_states = {"OK", "PAUSED_RECOVERY"} if allow_stopped else {"OK"}
    if account.status not in statuses or account.recovery_state not in recovery_states:
        raise PaperCommandBlocked("paper account is not ready")
    try:
        snapshot = _replay_account(conn, account)
    except LedgerInvariantError as error:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="PAUSED_RECOVERY"))
        return account, None, error
    return account, snapshot, None


def _ledger(conn: Connection, *, account_id: UUID, event_key: str, event_type: str,
            order_id: UUID, instrument_id: UUID, at: datetime,
            cash_delta: Decimal = Decimal("0"),
            reserved_cash_delta: Decimal = Decimal("0"),
            quantity_delta: Decimal = Decimal("0"),
            reserved_quantity_delta: Decimal = Decimal("0"),
            fill_id: UUID | None = None) -> None:
    conn.execute(account_ledger.insert().values(
        id=uuid4(), account_id=account_id, event_key=event_key,
        event_type=event_type, order_id=order_id, fill_id=fill_id,
        instrument_id=instrument_id, cash_delta=_money(cash_delta),
        reserved_cash_delta=_money(reserved_cash_delta),
        quantity_delta=_money(quantity_delta),
        reserved_quantity_delta=_money(reserved_quantity_delta),
        currency="KRW", occurred_at=at))


@_fixed_decimal
def record_approved_order(engine: Engine | Connection, *, account_id: UUID, instrument_id: UUID,
                          client_order_key: str, side: str, quantity: Decimal,
                          limit_price: Decimal, reserved_amount: Decimal,
                          submitted_at: datetime, risk_check=None,
                          strategy_run_id: UUID | None = None, expected_mode: str = "SYNTHETIC") -> UUID:
    if risk_check is None:
        raise PaperCommandBlocked("risk gate required")
    if (not client_order_key or side not in {"BUY", "SELL"}
            or submitted_at.tzinfo is None or _money(quantity) <= 0
            or _money(limit_price) <= 0 or _money(reserved_amount) < 0):
        raise ValueError("invalid paper order input")
    with localcontext() as context:
        context.prec = 38
        if side == "BUY" and reserved_amount < quantity * limit_price:
            raise ValueError("buy reservation is too small")
        if side == "SELL" and reserved_amount != 0:
            raise ValueError("sell order reserves quantity")
    fault = None
    result_id = None
    with command_transaction(engine) as conn:
        account, snapshot, fault = _locked_account(conn, account_id)
        if fault is None:
            if account.mode != expected_mode:
                raise PaperCommandBlocked("paper account mode mismatch")
            if risk_check is not None:
                risk_check(conn, account, snapshot, None)
            existing = conn.execute(select(paper_order).where(
                paper_order.c.account_id == account_id,
                paper_order.c.client_order_key == client_order_key)).one_or_none()
            if existing is not None:
                previous_reserve = conn.scalar(select(account_ledger.c.reserved_cash_delta).where(
                    account_ledger.c.order_id == existing.id,
                    account_ledger.c.event_type == "RESERVE"))
                if side == "SELL":
                    previous_reserve = Decimal("0")
                if (existing.instrument_id, existing.side, existing.quantity,
                        existing.limit_price, existing.submitted_at, existing.strategy_run_id,
                        previous_reserve) != (instrument_id, side, quantity, limit_price,
                                             submitted_at, strategy_run_id, reserved_amount):
                    raise OrderConflict("same order key has different input")
                result_id = existing.id
            else:
                last_event_at = conn.scalar(select(func.max(account_ledger.c.occurred_at)).where(
                    account_ledger.c.account_id == account_id))
                if last_event_at is not None and submitted_at < last_event_at:
                    raise PaperCommandBlocked("order submission precedes committed account event")
                if side == "BUY" and snapshot.cash - snapshot.reserved_cash < reserved_amount:
                    raise PaperCommandBlocked("insufficient available cash")
                if side == "SELL" and (snapshot.quantities.get(instrument_id, Decimal("0"))
                                       - snapshot.reserved_quantities.get(instrument_id, Decimal("0")) < quantity):
                    raise PaperCommandBlocked("insufficient available quantity")
                result_id = uuid4()
                conn.execute(paper_order.insert().values(
                    id=result_id, account_id=account_id,
                    client_order_key=client_order_key, strategy_run_id=strategy_run_id,
                    instrument_id=instrument_id, side=side, type="LIMIT",
                    quantity=quantity, limit_price=limit_price,
                    filled_quantity=Decimal("0"), status="OPEN",
                    submitted_at=submitted_at, version=0))
                _ledger(conn, account_id=account_id, event_key=f"order:{result_id}:reserve",
                        event_type="RESERVE", order_id=result_id,
                        instrument_id=instrument_id, at=submitted_at,
                        reserved_cash_delta=reserved_amount if side == "BUY" else Decimal("0"),
                        reserved_quantity_delta=quantity if side == "SELL" else Decimal("0"))
    if fault is not None:
        raise fault
    return result_id


def _reserved_for_order(conn: Connection, order_id: UUID, side: str) -> Decimal:
    column = (account_ledger.c.reserved_cash_delta if side == "BUY"
              else account_ledger.c.reserved_quantity_delta)
    return conn.scalar(select(func.coalesce(func.sum(column), 0)).where(
        account_ledger.c.order_id == order_id))


@_fixed_decimal
def record_paper_fill(engine: Engine | Connection, *, order_id: UUID, fill_key: str,
                      quantity: Decimal, price: Decimal, fee: Decimal,
                      tax: Decimal, slippage: Decimal, data_snapshot_hash: str,
                      filled_at: datetime, risk_check=None, expected_mode: str = "SYNTHETIC") -> UUID:
    if risk_check is None:
        raise PaperCommandBlocked("risk gate required")
    fill = PaperFill(fill_key, quantity, price, fee, tax, slippage)
    if (filled_at.tzinfo is None or len(data_snapshot_hash) != 64
            or any(char not in "0123456789abcdef" for char in data_snapshot_hash.lower())):
        raise ValueError("invalid paper fill provenance")
    fault = None
    result_id = None
    with command_transaction(engine) as conn:
        order_account = conn.scalar(select(paper_order.c.account_id).where(paper_order.c.id == order_id))
        if order_account is None:
            raise ValueError("paper order missing")
        account, snapshot, fault = _locked_account(conn, order_account)
        if fault is None:
            if account.mode != expected_mode:
                raise PaperCommandBlocked("paper account mode mismatch")
            row = conn.execute(select(paper_order).where(
                paper_order.c.id == order_id).with_for_update()).one()
            if risk_check is not None:
                risk_check(conn, account, snapshot, row)
            existing = conn.execute(select(paper_fill).where(
                paper_fill.c.order_id == order_id, paper_fill.c.fill_key == fill_key)).one_or_none()
            if existing is not None:
                if (existing.quantity, existing.price, existing.fee, existing.tax,
                        existing.slippage, existing.data_snapshot_hash, existing.filled_at) != (
                        quantity, price, fee, tax, slippage, data_snapshot_hash, filled_at):
                    raise OrderConflict("same fill key has different input")
                result_id = existing.id
            else:
                last_event_at = conn.scalar(select(func.max(account_ledger.c.occurred_at)).where(
                    account_ledger.c.account_id == row.account_id))
                if last_event_at is not None and filled_at <= last_event_at:
                    raise PaperCommandBlocked("fill time must follow prior account event")
                if filled_at <= row.submitted_at:
                    raise PaperCommandBlocked("fill is not after order submission")
                if (row.side == "BUY" and price > row.limit_price
                        or row.side == "SELL" and price < row.limit_price):
                    raise PaperCommandBlocked("fill violates limit price")
                current = PaperOrder(row.id, row.account_id, row.instrument_id,
                                     row.side, row.quantity, row.filled_quantity,
                                     row.status, row.version, _order_fills(conn, order_id))
                try:
                    updated = apply_fill(current, fill)
                except OrderStateError as error:
                    raise PaperCommandBlocked(str(error)) from error
                remaining = row.quantity - row.filled_quantity
                reserved = _reserved_for_order(conn, order_id, row.side)
                release = (reserved if quantity == remaining else
                           _rounded_money(reserved * quantity / remaining))
                with localcontext() as context:
                    context.prec = 38
                    gross = _rounded_money(quantity * price)
                    cash_delta = _rounded_money(
                        -(gross + fee + tax) if row.side == "BUY" else gross - fee - tax)
                if snapshot.cash + cash_delta < snapshot.reserved_cash - (
                        release if row.side == "BUY" else Decimal("0")):
                    raise PaperCommandBlocked("fill would spend reserved cash")
                if row.side == "SELL" and snapshot.quantities.get(row.instrument_id, Decimal("0")) < quantity:
                    raise PaperCommandBlocked("insufficient quantity at fill")
                result_id = uuid4()
                conn.execute(paper_fill.insert().values(
                    id=result_id, order_id=order_id, fill_key=fill_key,
                    filled_at=filled_at, quantity=quantity, price=price,
                    fee=fee, tax=tax, slippage=slippage,
                    data_snapshot_hash=data_snapshot_hash))
                conn.execute(paper_order.update().where(paper_order.c.id == order_id).values(
                    filled_quantity=updated.filled_quantity, status=updated.status,
                    version=updated.version))
                _ledger(conn, account_id=row.account_id,
                        event_key=f"fill:{result_id}", event_type="FILL",
                        order_id=order_id, fill_id=result_id,
                        instrument_id=row.instrument_id, at=filled_at,
                        cash_delta=cash_delta,
                        reserved_cash_delta=-release if row.side == "BUY" else Decimal("0"),
                        quantity_delta=quantity if row.side == "BUY" else -quantity,
                        reserved_quantity_delta=-release if row.side == "SELL" else Decimal("0"))
                _update_position(conn, row.account_id, row.instrument_id,
                                 row.side, quantity, price, fee, tax)
    if fault is not None:
        raise fault
    return result_id


def _update_position(conn: Connection, account_id: UUID, instrument_id: UUID,
                     side: str, quantity: Decimal, price: Decimal,
                     fee: Decimal, tax: Decimal) -> None:
    row = conn.execute(select(position).where(
        position.c.account_id == account_id,
        position.c.instrument_id == instrument_id).with_for_update()).one_or_none()
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        if side == "BUY":
            old_quantity = row.quantity if row else Decimal("0")
            old_cost = row.average_cost if row else Decimal("0")
            new_quantity = old_quantity + quantity
            average_cost = _rounded_money((old_quantity * old_cost + quantity * price + fee + tax) / new_quantity)
            if row is None:
                conn.execute(position.insert().values(
                    account_id=account_id, instrument_id=instrument_id,
                    quantity=new_quantity, average_cost=average_cost,
                    realized_pnl=Decimal("0"), version=0))
            else:
                conn.execute(position.update().where(
                    position.c.account_id == account_id,
                    position.c.instrument_id == instrument_id).values(
                    quantity=new_quantity, average_cost=average_cost,
                    version=row.version + 1))
        else:
            if row is None or row.quantity < quantity:
                raise PaperCommandBlocked("position missing at sell fill")
            realized = _rounded_money((price - row.average_cost) * quantity - fee - tax)
            new_quantity = row.quantity - quantity
            conn.execute(position.update().where(
                position.c.account_id == account_id,
                position.c.instrument_id == instrument_id).values(
                quantity=new_quantity,
                average_cost=Decimal("0") if new_quantity == 0 else row.average_cost,
                realized_pnl=row.realized_pnl + realized,
                version=row.version + 1))


@_fixed_decimal
def cancel_paper_order(engine: Engine | Connection, *, order_id: UUID,
                       cancelled_at: datetime) -> None:
    _close_paper_order(engine, order_id=order_id, at=cancelled_at, operation="CANCEL")


@_fixed_decimal
def expire_paper_order(engine: Engine | Connection, *, order_id: UUID,
                       expired_at: datetime) -> None:
    _close_paper_order(engine, order_id=order_id, at=expired_at, operation="EXPIRE")


def _close_paper_order(engine: Engine | Connection, *, order_id: UUID,
                       at: datetime, operation: str) -> None:
    if at.tzinfo is None:
        raise ValueError("close time must be aware")
    fault = None
    with command_transaction(engine) as conn:
        account_id = conn.scalar(select(paper_order.c.account_id).where(paper_order.c.id == order_id))
        if account_id is None:
            raise ValueError("paper order missing")
        account, snapshot, fault = _locked_account(conn, account_id, allow_stopped=True)
        if fault is None:
            row = conn.execute(select(paper_order).where(
                paper_order.c.id == order_id).with_for_update()).one()
            target = "CANCELLED" if operation == "CANCEL" else "EXPIRED"
            if row.status == target:
                return
            if at < row.submitted_at:
                raise ValueError("close precedes submission")
            last_event_at = conn.scalar(select(func.max(account_ledger.c.occurred_at)).where(
                account_ledger.c.account_id == account_id))
            if last_event_at is not None and at <= last_event_at:
                raise PaperCommandBlocked("close time must follow prior account event")
            current = PaperOrder(row.id, row.account_id, row.instrument_id,
                                 row.side, row.quantity, row.filled_quantity,
                                 row.status, row.version, _order_fills(conn, order_id))
            try:
                updated = cancel_order(current) if operation == "CANCEL" else expire_order(current)
            except OrderStateError as error:
                raise PaperCommandBlocked(str(error)) from error
            reserved = _reserved_for_order(conn, order_id, row.side)
            conn.execute(paper_order.update().where(paper_order.c.id == order_id).values(
                status=updated.status, version=updated.version))
            _ledger(conn, account_id=account_id,
                    event_key=f"order:{order_id}:{operation.lower()}", event_type=operation,
                    order_id=order_id, instrument_id=row.instrument_id,
                    at=at,
                    reserved_cash_delta=-reserved if row.side == "BUY" else Decimal("0"),
                    reserved_quantity_delta=-reserved if row.side == "SELL" else Decimal("0"))
    if fault is not None:
        raise fault
