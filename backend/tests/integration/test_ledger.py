from datetime import date
from decimal import Decimal, localcontext
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from toss_trading.adapters.persistence.models import (
    account_ledger, instrument, paper_account, paper_fill, paper_order,
    position, strategy_definition,
)
from toss_trading.adapters.persistence.paper_repository import (
    LedgerInvariantError, OrderConflict, PaperCommandBlocked,
    record_approved_order as _record_approved_order,
    record_paper_fill as _record_paper_fill, cancel_paper_order,
    replay_account,
)
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.application.market_data import store_synthetic_dataset


def _test_risk_approval(_conn, _account, _snapshot, _order):
    """E1 storage tests isolate ledger behavior from the F1 risk policy."""


def record_approved_order(*args, **kwargs):
    return _record_approved_order(*args, risk_check=_test_risk_approval, **kwargs)


def record_paper_fill(*args, **kwargs):
    return _record_paper_fill(*args, risk_check=_test_risk_approval, **kwargs)


@pytest.fixture
def paper_context(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3, symbols=("SYN001",))
    store_synthetic_dataset(engine, dataset)
    strategy_id, account_id = uuid4(), uuid4()
    with engine.begin() as conn:
        instrument_id = conn.scalar(select(instrument.c.id))
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug="paper-test", display_name="Paper test",
            kind="REFERENCE", status="ACTIVE"))
        conn.execute(paper_account.insert().values(
            id=account_id, strategy_id=strategy_id, currency="KRW",
            initial_cash=Decimal("1000"), status="READY", recovery_state="OK"))
    return engine, dataset, account_id, instrument_id


def _open(paper_context, *, key="order-1", quantity=Decimal("5")):
    engine, dataset, account_id, instrument_id = paper_context
    return record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key=key, side="BUY", quantity=quantity,
        limit_price=Decimal("100"), reserved_amount=quantity * Decimal("101"),
        submitted_at=dataset.candles[0].available_at,
    )


def test_order_key_idempotency_and_conflict(paper_context):
    engine, _, account_id, _ = paper_context
    first = _open(paper_context)
    assert _open(paper_context) == first
    with pytest.raises(OrderConflict):
        _open(paper_context, quantity=Decimal("4"))
    _, dataset, _, instrument_id = paper_context
    with pytest.raises(OrderConflict):
        record_approved_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            client_order_key="order-1", side="BUY", quantity=Decimal("5"),
            limit_price=Decimal("100"), reserved_amount=Decimal("510"),
            submitted_at=dataset.candles[0].available_at)
    with pytest.raises(OrderConflict):
        record_approved_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            client_order_key="order-1", side="BUY", quantity=Decimal("5"),
            limit_price=Decimal("100"), reserved_amount=Decimal("505"),
            submitted_at=dataset.candles[1].available_at)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_order)) == 1
        assert conn.scalar(select(func.count()).select_from(account_ledger)) == 1
    assert replay_account(engine, account_id).reserved_cash == Decimal("505")


def test_partial_fill_then_cancel_releases_reserve_and_replays(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    fill_id = record_paper_fill(
        engine, order_id=order_id, fill_key="fill-1", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    assert record_paper_fill(
        engine, order_id=order_id, fill_key="fill-1", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at) == fill_id
    cancel_paper_order(engine, order_id=order_id, cancelled_at=dataset.candles[1].available_at)
    cancel_paper_order(engine, order_id=order_id, cancelled_at=dataset.candles[1].available_at)
    state = replay_account(engine, account_id)
    assert (state.cash, state.reserved_cash, state.quantities[instrument_id]) == (
        Decimal("799"), Decimal("0"), Decimal("2"))
    with engine.connect() as conn:
        order = conn.execute(select(paper_order.c.status, paper_order.c.filled_quantity)
                             .where(paper_order.c.id == order_id)).one()
        assert order == ("CANCELLED", Decimal("2"))
        assert conn.scalar(select(func.count()).select_from(paper_fill)) == 1
    with pytest.raises(PaperCommandBlocked):
        record_paper_fill(
            engine, order_id=order_id, fill_key="late", quantity=Decimal("1"),
            price=Decimal("100"), fee=Decimal("0"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[2].bar_start_at)


def test_filled_quantity_mismatch_pauses_recovery_and_blocks_fill(paper_context):
    engine, dataset, account_id, _ = paper_context
    order_id = _open(paper_context)
    with engine.begin() as conn:
        conn.execute(paper_order.update().where(paper_order.c.id == order_id)
                     .values(filled_quantity=Decimal("1")))
    with pytest.raises(LedgerInvariantError):
        record_paper_fill(
            engine, order_id=order_id, fill_key="unsafe", quantity=Decimal("1"),
            price=Decimal("100"), fee=Decimal("0"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[1].bar_start_at)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_fill)) == 0
        assert conn.scalar(select(paper_account.c.recovery_state).where(
            paper_account.c.id == account_id)) == "PAUSED_RECOVERY"


def test_partial_fill_expiry_releases_remaining_reserve_once(paper_context):
    from toss_trading.adapters.persistence.paper_repository import expire_paper_order

    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    record_paper_fill(
        engine, order_id=order_id, fill_key="before-expiry", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    expire_paper_order(engine, order_id=order_id, expired_at=dataset.candles[1].available_at)
    expire_paper_order(engine, order_id=order_id, expired_at=dataset.candles[1].available_at)
    state = replay_account(engine, account_id)
    assert state.reserved_cash == Decimal("0")
    assert state.quantities[instrument_id] == Decimal("2")
    with engine.connect() as conn:
        assert conn.scalar(select(paper_order.c.status).where(paper_order.c.id == order_id)) == "EXPIRED"
        assert conn.scalar(select(func.count()).select_from(account_ledger)) == 3


def test_reservations_prevent_double_spend_and_oversell(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    first = _open(paper_context)
    with pytest.raises(PaperCommandBlocked):
        _open(paper_context, key="order-2", quantity=Decimal("5"))
    record_paper_fill(
        engine, order_id=first, fill_key="buy-all", quantity=Decimal("5"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    sell = record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key="sell-1", side="SELL", quantity=Decimal("3"),
        limit_price=Decimal("110"), reserved_amount=Decimal("0"),
        submitted_at=dataset.candles[1].available_at)
    with pytest.raises(PaperCommandBlocked):
        record_approved_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            client_order_key="sell-2", side="SELL", quantity=Decimal("3"),
            limit_price=Decimal("110"), reserved_amount=Decimal("0"),
            submitted_at=dataset.candles[1].available_at)
    record_paper_fill(
        engine, order_id=sell, fill_key="sell-part", quantity=Decimal("2"),
        price=Decimal("120"), fee=Decimal("1"), tax=Decimal("1"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[2].bar_start_at)
    state = replay_account(engine, account_id)
    assert (state.cash, state.quantities[instrument_id],
            state.reserved_quantities[instrument_id]) == (
        Decimal("737"), Decimal("3"), Decimal("1"))
    with engine.connect() as conn:
        projected = conn.execute(select(position.c.average_cost, position.c.realized_pnl)
                                 .where(position.c.account_id == account_id,
                                        position.c.instrument_id == instrument_id)).one()
        assert projected == (Decimal("100.2"), Decimal("37.6"))


def test_fill_failure_rolls_back_fill_order_ledger_and_position(paper_context):
    engine, dataset, account_id, _ = paper_context
    order_id = _open(paper_context)
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE FUNCTION reject_test_fill_ledger() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NEW.event_type = 'FILL' THEN
                RAISE EXCEPTION 'injected fill ledger failure';
              END IF;
              RETURN NEW;
            END $$
        """))
        conn.execute(text("""
            CREATE TRIGGER reject_test_fill_ledger BEFORE INSERT ON account_ledger
            FOR EACH ROW EXECUTE FUNCTION reject_test_fill_ledger()
        """))
    with pytest.raises(Exception, match="injected fill ledger failure"):
        record_paper_fill(
            engine, order_id=order_id, fill_key="rollback", quantity=Decimal("2"),
            price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[1].bar_start_at)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_fill)) == 0
        assert conn.scalar(select(func.count()).select_from(position)) == 0
        assert conn.scalar(select(paper_order.c.filled_quantity).where(
            paper_order.c.id == order_id)) == Decimal("0")
        assert conn.scalar(select(func.count()).select_from(account_ledger)) == 1
    assert replay_account(engine, account_id).reserved_cash == Decimal("505")


def test_fill_cannot_spend_another_orders_reserved_cash(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    first = record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key="first", side="BUY", quantity=Decimal("5"),
        limit_price=Decimal("100"), reserved_amount=Decimal("500"),
        submitted_at=dataset.candles[0].available_at)
    record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key="second", side="BUY", quantity=Decimal("5"),
        limit_price=Decimal("100"), reserved_amount=Decimal("500"),
        submitted_at=dataset.candles[0].available_at)
    with pytest.raises(PaperCommandBlocked):
        record_paper_fill(
            engine, order_id=first, fill_key="fee-overrun", quantity=Decimal("5"),
            price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[1].bar_start_at)
    assert replay_account(engine, account_id).reserved_cash == Decimal("1000")


def test_replay_detects_missing_fill_ledger_and_corrupt_average_cost(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    with engine.begin() as conn:
        conn.execute(paper_fill.insert().values(
            id=uuid4(), order_id=order_id, fill_key="orphan",
            filled_at=dataset.candles[1].bar_start_at,
            quantity=Decimal("1"), price=Decimal("100"), fee=Decimal("0"),
            tax=Decimal("0"), slippage=Decimal("0"),
            data_snapshot_hash=dataset.content_hash))
        conn.execute(paper_order.update().where(paper_order.c.id == order_id)
                     .values(filled_quantity=Decimal("1"), status="PARTIALLY_FILLED"))
    with pytest.raises(LedgerInvariantError):
        replay_account(engine, account_id)


def test_replay_detects_corrupt_position_cost(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    record_paper_fill(
        engine, order_id=order_id, fill_key="valid", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    with engine.begin() as conn:
        conn.execute(position.update().where(position.c.account_id == account_id,
                                             position.c.instrument_id == instrument_id)
                     .values(average_cost=Decimal("1")))
    with pytest.raises(LedgerInvariantError):
        replay_account(engine, account_id)


def test_replay_rejects_open_order_without_reservation(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    with engine.begin() as conn:
        conn.execute(paper_order.insert().values(
            id=uuid4(), account_id=account_id, client_order_key="orphan-order",
            strategy_run_id=None, instrument_id=instrument_id,
            side="BUY", type="LIMIT", quantity=Decimal("2"),
            limit_price=Decimal("100"), filled_quantity=Decimal("0"),
            status="OPEN", submitted_at=dataset.candles[0].available_at,
            version=0))
    with pytest.raises(LedgerInvariantError):
        replay_account(engine, account_id)


def test_replay_rejects_fake_cancel_on_active_order(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    with engine.begin() as conn:
        conn.execute(account_ledger.insert().values(
            id=uuid4(), account_id=account_id, event_key="fake-release",
            event_type="CANCEL", order_id=order_id, fill_id=None,
            instrument_id=instrument_id, cash_delta=Decimal("0"),
            reserved_cash_delta=Decimal("-505"), quantity_delta=Decimal("0"),
            reserved_quantity_delta=Decimal("0"), currency="KRW",
            occurred_at=dataset.candles[1].available_at))
    with pytest.raises(LedgerInvariantError):
        replay_account(engine, account_id)


def test_same_time_fills_are_blocked_until_ordering_is_unambiguous(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    first = _open(paper_context)
    second = record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key="second", side="BUY", quantity=Decimal("2"),
        limit_price=Decimal("100"), reserved_amount=Decimal("202"),
        submitted_at=dataset.candles[0].available_at)
    record_paper_fill(
        engine, order_id=first, fill_key="first-fill", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    with pytest.raises(PaperCommandBlocked):
        record_paper_fill(
            engine, order_id=second, fill_key="same-time", quantity=Decimal("1"),
            price=Decimal("100"), fee=Decimal("0"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[1].bar_start_at)
    assert replay_account(engine, account_id).quantities[instrument_id] == Decimal("2")


def test_replay_is_independent_of_global_decimal_precision(paper_context):
    engine, dataset, account_id, _ = paper_context
    order_id = _open(paper_context)
    record_paper_fill(
        engine, order_id=order_id, fill_key="precise", quantity=Decimal("2"),
        price=Decimal("100"), fee=Decimal("1"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[1].bar_start_at)
    expected = replay_account(engine, account_id)
    with localcontext() as context:
        context.prec = 6
        assert replay_account(engine, account_id) == expected


def test_replay_rejects_underreserved_active_order_after_partial_fill(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    order_id = _open(paper_context)
    fill_id = uuid4()
    with engine.begin() as conn:
        conn.execute(paper_fill.insert().values(
            id=fill_id, order_id=order_id, fill_key="forged-partial",
            filled_at=dataset.candles[1].bar_start_at,
            quantity=Decimal("1"), price=Decimal("100"), fee=Decimal("0"),
            tax=Decimal("0"), slippage=Decimal("0"),
            data_snapshot_hash=dataset.content_hash))
        conn.execute(paper_order.update().where(paper_order.c.id == order_id).values(
            filled_quantity=Decimal("1"), status="PARTIALLY_FILLED", version=1))
        conn.execute(account_ledger.insert().values(
            id=uuid4(), account_id=account_id, event_key="forged-fill",
            event_type="FILL", order_id=order_id, fill_id=fill_id,
            instrument_id=instrument_id, cash_delta=Decimal("-100"),
            reserved_cash_delta=Decimal("-504"), quantity_delta=Decimal("1"),
            reserved_quantity_delta=Decimal("0"), currency="KRW",
            occurred_at=dataset.candles[1].bar_start_at))
        conn.execute(position.insert().values(
            account_id=account_id, instrument_id=instrument_id,
            quantity=Decimal("1"), average_cost=Decimal("100"),
            realized_pnl=Decimal("0"), version=0))
    with pytest.raises(LedgerInvariantError):
        replay_account(engine, account_id)


def test_fill_time_must_follow_last_account_fill(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    later = _open(paper_context)
    earlier = record_approved_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        client_order_key="earlier", side="BUY", quantity=Decimal("2"),
        limit_price=Decimal("100"), reserved_amount=Decimal("202"),
        submitted_at=dataset.candles[0].available_at)
    record_paper_fill(
        engine, order_id=later, fill_key="t3", quantity=Decimal("1"),
        price=Decimal("100"), fee=Decimal("0"), tax=Decimal("0"),
        slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
        filled_at=dataset.candles[2].bar_start_at)
    with pytest.raises(PaperCommandBlocked):
        record_paper_fill(
            engine, order_id=earlier, fill_key="t2", quantity=Decimal("1"),
            price=Decimal("100"), fee=Decimal("0"), tax=Decimal("0"),
            slippage=Decimal("0"), data_snapshot_hash=dataset.content_hash,
            filled_at=dataset.candles[1].bar_start_at)


def test_low_decimal_precision_cannot_overreserve_cash(paper_context):
    engine, dataset, account_id, instrument_id = paper_context
    with engine.begin() as conn:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(initial_cash=Decimal("1000.006")))
    with localcontext() as context:
        context.prec = 6
        with pytest.raises(PaperCommandBlocked):
            record_approved_order(
                engine, account_id=account_id, instrument_id=instrument_id,
                client_order_key="rounded-overdraw", side="BUY",
                quantity=Decimal("1"), limit_price=Decimal("100"),
                reserved_amount=Decimal("1000.01"),
                submitted_at=dataset.candles[0].available_at)
    assert replay_account(engine, account_id).reserved_cash == Decimal("0")
