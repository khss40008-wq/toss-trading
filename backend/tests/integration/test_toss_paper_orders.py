from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from toss_trading.adapters.persistence.models import (
    paper_account, paper_fill, risk_policy, strategy_definition,
)
from toss_trading.adapters.persistence.paper_repository import replay_account
from toss_trading.adapters.toss.probe import DomesticQuote
from toss_trading.application.paper_commands import RiskBlocked, emergency_stop_all
from toss_trading.application.recovery import recover_on_start
from toss_trading.application.toss_paper import MarketSample
from toss_trading.application.toss_paper_orders import check_toss_order, submit_toss_order
from toss_trading.domain.risk.dry_run import TradingWindow

pytestmark = pytest.mark.parametrize("migrated_schema", [False], indirect=True)


def _sample(at, quote_at=None, price=69000, symbol="005930"):
    return MarketSample(DomesticQuote(symbol, quote_at or at, Decimal(price)),
                        TradingWindow(at - timedelta(hours=1), at + timedelta(hours=1), True), at)


def _account(engine, at, mode="TOSS_PAPER", cap=100000):
    account_id, strategy_id = uuid4(), uuid4()
    with engine.begin() as conn:
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug=str(strategy_id), display_name="test", kind="REFERENCE", status="ACTIVE"))
        conn.execute(paper_account.insert().values(
            id=account_id, strategy_id=strategy_id, currency="KRW", initial_cash=200000,
            status="READY", recovery_state="OK", mode=mode))
        conn.execute(risk_policy.insert().values(
            id=uuid4(), account_id=account_id, version=1, allowed_symbols_json=["005930"],
            max_order_amount=cap, max_position_amount=180000, max_positions=2,
            stale_data_limit=30, enabled_at=at - timedelta(seconds=60)))
    return account_id


def _submit(engine, account, at):
    return submit_toss_order(engine, account_id=account, client_order_key="test-order", side="BUY",
                             quantity=Decimal(1), limit_price=Decimal(70000), sample=_sample(at), clock=lambda: at)


def _check(engine, order, sample):
    return check_toss_order(engine, order, sample, clock=lambda: sample.checked_at)


def test_toss_paper_reserves_then_fills_once_at_virtual_limit(migrated_schema):
    engine, _ = migrated_schema
    at = datetime.now(timezone.utc)
    account = _account(engine, at)
    order = _submit(engine, account, at)
    assert replay_account(engine, account).reserved_cash == Decimal(70035)
    assert _check(engine, order, _sample(at + timedelta(seconds=1), at)).code == "QUOTE_NOT_LATER_THAN_ORDER"
    assert _check(engine, order, _sample(at + timedelta(seconds=2), price=71000)).code == "LIMIT_NOT_REACHED"
    decision = _check(engine, order, _sample(at + timedelta(seconds=3)))
    assert decision.code == "FILLED"
    assert _check(engine, order, _sample(at + timedelta(seconds=4))).fill_id == decision.fill_id
    snapshot = replay_account(engine, account)
    assert snapshot.cash == Decimal(129965)
    assert snapshot.reserved_cash == 0
    assert list(snapshot.quantities.values()) == [Decimal(1)]
    with engine.connect() as conn:
        fill, = conn.execute(select(paper_fill)).all()
        assert (fill.price, fill.fee, fill.tax) == (Decimal(70000), Decimal(35), Decimal(0))


def test_toss_paper_checks_mode_limits_and_stop(migrated_schema):
    engine, _ = migrated_schema
    at = datetime.now(timezone.utc)
    for account, code in ((_account(engine, at, "SYNTHETIC"), "ACCOUNT_MODE_MISMATCH"),
                          (_account(engine, at, cap=10000), "ORDER_LIMIT")):
        with pytest.raises(RiskBlocked, match=code):
            _submit(engine, account, at)
        assert replay_account(engine, account).reserved_cash == 0
    account = _account(engine, at)
    order = _submit(engine, account, at)
    emergency_stop_all(engine, reason_code="PAPER_STOP_ALL")
    with pytest.raises(RiskBlocked, match="ACCOUNT_STOPPED"):
        _check(engine, order, _sample(at + timedelta(seconds=1)))


def test_manual_account_survives_worker_restart_and_expires_prior_day_order(migrated_schema):
    engine, _ = migrated_schema
    at = datetime(2026, 3, 25, 1, tzinfo=timezone.utc)
    account = _account(engine, at)
    _account(engine, at, "SYNTHETIC")
    order = _submit(engine, account, at)
    assert _submit(engine, account, at + timedelta(seconds=1)) == order
    assert recover_on_start(engine).paused_accounts == 1
    assert check_toss_order(engine, order, None, clock=lambda: at + timedelta(days=1)).code == "EXPIRED"
    snapshot = replay_account(engine, account)
    assert snapshot.cash == Decimal(200000)
    assert snapshot.reserved_cash == 0
