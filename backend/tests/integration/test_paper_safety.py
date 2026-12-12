from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from toss_trading.adapters.persistence.models import (
    instrument, paper_account, paper_fill, paper_order, risk_event,
    risk_policy, strategy_definition, dataset_version, candle, data_source,
)
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.adapters.persistence.paper_repository import (
    PaperCommandBlocked, record_approved_order,
)
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.application.paper_commands import (
    RiskBlocked, emergency_stop_all, submit_paper_order, fill_paper_order,
)


@pytest.fixture
def safe_paper(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, dataset)
    strategy_id, account_id = uuid4(), uuid4()
    with engine.begin() as conn:
        instrument_id = conn.scalar(select(instrument.c.id))
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug="safe-paper-test", display_name="Safe Paper",
            kind="REFERENCE", status="ACTIVE"))
        conn.execute(paper_account.insert().values(
            id=account_id, strategy_id=strategy_id, currency="KRW",
            initial_cash=Decimal("10000"), status="READY", recovery_state="OK"))
    return engine, dataset, dataset_id, account_id, instrument_id


def _policy(safe_paper, *, stale_limit=300):
    engine, dataset, _, account_id, _ = safe_paper
    with engine.begin() as conn:
        conn.execute(risk_policy.insert().values(
            id=uuid4(), account_id=account_id, version=1,
            allowed_symbols_json=["SYN001"], max_order_amount=Decimal("5000"),
            max_position_amount=Decimal("5000"), max_positions=1,
            stale_data_limit=stale_limit,
            enabled_at=dataset.candles[0].available_at - timedelta(minutes=1)))


def _submit(safe_paper, *, key="safe-order", now=None):
    engine, dataset, dataset_id, account_id, instrument_id = safe_paper
    return submit_paper_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        dataset_version_id=dataset_id, bar_start_at=dataset.candles[0].bar_start_at,
        client_order_key=key, side="BUY", quantity=Decimal("2"),
        limit_price=Decimal("1000"), reserved_amount=Decimal("2001"),
        now=now or dataset.candles[0].available_at)


def test_missing_policy_and_stale_data_create_no_order(safe_paper):
    engine, dataset, _, _, _ = safe_paper
    with pytest.raises(RiskBlocked, match="POLICY_MISSING"):
        _submit(safe_paper)
    _policy(safe_paper)
    with pytest.raises(RiskBlocked, match="DATA_STALE"):
        _submit(safe_paper, now=dataset.candles[0].available_at + timedelta(seconds=301))
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_order)) == 0
        assert conn.scalar(select(func.count()).select_from(risk_event)) == 2


def test_repository_cannot_open_order_without_transaction_local_risk_gate(safe_paper):
    engine, dataset, _, account_id, instrument_id = safe_paper
    with pytest.raises(PaperCommandBlocked, match="risk gate required"):
        record_approved_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            client_order_key="bypass", side="BUY", quantity=Decimal("1"),
            limit_price=Decimal("100"), reserved_amount=Decimal("100"),
            submitted_at=dataset.candles[0].available_at)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_order)) == 0


def test_safe_order_then_emergency_stop_blocks_new_order_and_fill(safe_paper):
    engine, dataset, dataset_id, account_id, _ = safe_paper
    _policy(safe_paper)
    order_id = _submit(safe_paper)
    count = emergency_stop_all(engine, reason_code="ADMIN_STOP")
    assert count == 1
    with pytest.raises(RiskBlocked, match="ACCOUNT_STOPPED"):
        _submit(safe_paper, key="after-stop")
    with pytest.raises(RiskBlocked, match="ACCOUNT_STOPPED"):
        fill_paper_order(
            engine, order_id=order_id, dataset_version_id=dataset_id,
            bar_start_at=dataset.candles[1].bar_start_at,
            fill_key="stopped-fill", quantity=Decimal("1"),
            fee=Decimal("0"), tax=Decimal("0"), slippage=Decimal("0"),
            now=dataset.candles[1].available_at)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_fill)) == 0
        assert conn.scalar(select(paper_account.c.status).where(
            paper_account.c.id == account_id)) == "EMERGENCY_STOP"


def test_fill_requires_a_later_available_synthetic_bar(safe_paper):
    engine, dataset, dataset_id, _, _ = safe_paper
    _policy(safe_paper)
    order_id = _submit(safe_paper)
    with pytest.raises(RiskBlocked, match="SAME_BAR_FILL"):
        fill_paper_order(
            engine, order_id=order_id, dataset_version_id=dataset_id,
            bar_start_at=dataset.candles[0].bar_start_at,
            fill_key="same-bar", quantity=Decimal("1"),
            fee=Decimal("0"), tax=Decimal("0"), slippage=Decimal("0"),
            now=dataset.candles[0].available_at)
    fill_id = fill_paper_order(
        engine, order_id=order_id, dataset_version_id=dataset_id,
        bar_start_at=dataset.candles[1].bar_start_at,
        fill_key="next-bar", quantity=Decimal("1"),
        fee=Decimal("0"), tax=Decimal("0"), slippage=Decimal("0"),
        now=dataset.candles[1].available_at)
    assert fill_id is not None


def test_pending_buy_exposure_counts_toward_position_limit(safe_paper):
    engine, dataset, dataset_id, account_id, instrument_id = safe_paper
    _policy(safe_paper)
    with engine.begin() as conn:
        conn.execute(risk_policy.update().where(risk_policy.c.account_id == account_id)
                     .values(max_position_amount=Decimal("1000")))
    first = submit_paper_order(
        engine, account_id=account_id, instrument_id=instrument_id,
        dataset_version_id=dataset_id, bar_start_at=dataset.candles[0].bar_start_at,
        client_order_key="first-pending", side="BUY", quantity=Decimal("1"),
        limit_price=Decimal("500"), reserved_amount=Decimal("501"),
        now=dataset.candles[0].available_at)
    assert first is not None
    with pytest.raises(RiskBlocked, match="POSITION_LIMIT"):
        submit_paper_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            dataset_version_id=dataset_id, bar_start_at=dataset.candles[0].bar_start_at,
            client_order_key="second-pending", side="BUY", quantity=Decimal("2"),
            limit_price=Decimal("500"), reserved_amount=Decimal("1001"),
            now=dataset.candles[0].available_at)


def test_rights_snapshot_and_missing_fill_bar_are_blocked_and_audited(safe_paper):
    engine, dataset, dataset_id, account_id, _ = safe_paper
    _policy(safe_paper)
    with engine.begin() as conn:
        conn.execute(dataset_version.update().where(dataset_version.c.id == dataset_id)
                     .values(rights_snapshot={"mode": "synthetic", "rights_status": "UNCONFIRMED",
                                              "display_allowed": True,
                                              "corporate_actions_confirmed": True}))
    with pytest.raises(RiskBlocked, match="DATA_RIGHTS_BLOCKED"):
        _submit(safe_paper)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(risk_event)) == 1


def test_cash_reservation_rejection_keeps_its_real_reason(safe_paper):
    engine, dataset, dataset_id, account_id, instrument_id = safe_paper
    _policy(safe_paper)
    with pytest.raises(RiskBlocked, match="INSUFFICIENT_CASH"):
        submit_paper_order(
            engine, account_id=account_id, instrument_id=instrument_id,
            dataset_version_id=dataset_id, bar_start_at=dataset.candles[0].bar_start_at,
            client_order_key="too-much-reserve", side="BUY", quantity=Decimal("1"),
            limit_price=Decimal("100"), reserved_amount=Decimal("20000"),
            now=dataset.candles[0].available_at)
    with engine.connect() as conn:
        assert conn.scalar(select(risk_event.c.code)) == "INSUFFICIENT_CASH"


def test_changed_synthetic_candle_cannot_use_old_dataset_hash(safe_paper):
    engine, dataset, dataset_id, account_id, _ = safe_paper
    _policy(safe_paper)
    with engine.begin() as conn:
        conn.execute(candle.update().where(
            candle.c.dataset_version_id == dataset_id,
            candle.c.bar_start_at == dataset.candles[0].bar_start_at)
            .values(high=Decimal("999999")))
    with pytest.raises(RiskBlocked, match="DATA_HASH_MISMATCH"):
        _submit(safe_paper)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_order)) == 0
        assert conn.scalar(select(risk_event.c.code)) == "DATA_HASH_MISMATCH"


def test_expired_synthetic_rights_block_paper_order(safe_paper):
    engine, dataset, dataset_id, account_id, _ = safe_paper
    _policy(safe_paper)
    with engine.begin() as conn:
        source_id = conn.scalar(select(dataset_version.c.source_id).where(
            dataset_version.c.id == dataset_id))
        conn.execute(data_source.update().where(data_source.c.id == source_id)
                     .values(valid_until=dataset.candles[0].available_at - timedelta(seconds=1)))
    with pytest.raises(RiskBlocked, match="DATA_RIGHTS_EXPIRED"):
        _submit(safe_paper)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(paper_order)) == 0
        assert conn.scalar(select(risk_event.c.code).where(
            risk_event.c.account_id == account_id)) == "DATA_RIGHTS_EXPIRED"


def test_historical_market_time_cannot_extend_expired_rights(safe_paper):
    engine, dataset, dataset_id, _, _ = safe_paper
    _policy(safe_paper)
    with engine.begin() as conn:
        source_id = conn.scalar(select(dataset_version.c.source_id).where(
            dataset_version.c.id == dataset_id))
        conn.execute(data_source.update().where(data_source.c.id == source_id)
                     .values(valid_until=datetime.now(timezone.utc) - timedelta(days=1)))
    assert dataset.candles[0].available_at < datetime.now(timezone.utc) - timedelta(days=1)
    with pytest.raises(RiskBlocked, match="DATA_RIGHTS_EXPIRED"):
        _submit(safe_paper, now=dataset.candles[0].available_at)


def test_missing_fill_bar_is_audited(safe_paper):
    engine, dataset, dataset_id, account_id, _ = safe_paper
    _policy(safe_paper)
    order_id = _submit(safe_paper)
    with pytest.raises(RiskBlocked, match="DATA_MISSING"):
        fill_paper_order(
            engine, order_id=order_id, dataset_version_id=dataset_id,
            bar_start_at=dataset.candles[1].bar_start_at + timedelta(days=30),
            fill_key="missing-bar", quantity=Decimal("1"),
            fee=Decimal("0"), tax=Decimal("0"), slippage=Decimal("0"),
            now=dataset.candles[1].available_at)
    with engine.connect() as conn:
        assert conn.scalar(select(risk_event.c.code).where(
            risk_event.c.account_id == account_id)) == "DATA_MISSING"
