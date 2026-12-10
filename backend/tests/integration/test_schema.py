"""PostgreSQL schema contract; runs only against the local synthetic test DB."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from toss_trading.adapters.persistence.models import metadata


EXPECTED_TABLES = {
    "data_source", "instrument", "exchange", "market_session", "dataset_version",
    "candle", "strategy_definition", "strategy_version", "backtest_run",
    "backtest_result", "backtest_trade", "paper_account", "paper_order",
    "paper_fill", "account_ledger", "position", "risk_policy", "risk_event",
    "strategy_run", "system_event", "job", "admin_user", "admin_session",
}


def _database_url() -> URL:
    env_file = Path(__file__).resolve().parents[3] / "infra" / ".env"
    values = {}
    if env_file.exists():
        values = dict(
            line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#") and "=" in line
        )
    password = os.environ.get("POSTGRES_PASSWORD") or values.get("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError("local PostgreSQL test configuration is required")
    return URL.create(
        "postgresql+psycopg", username="toss_trading_test", password=password,
        host=os.environ.get("B1_DB_HOST", "127.0.0.1"), port=55432,
        database="toss_trading_test",
    )


@pytest.fixture
def migrated_schema():
    schema = "b1_test_" + uuid4().hex
    base_url = _database_url()
    admin_engine = create_engine(base_url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = base_url.update_query_dict({"options": f"-csearch_path={schema}"})
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    try:
        command.upgrade(config, "head")
        yield create_engine(url), config
        command.downgrade(config, "base")
        assert set(inspect(create_engine(url)).get_table_names()) == {"alembic_version"}
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def test_model_and_migration_table_contract(migrated_schema):
    engine, config = migrated_schema
    assert set(metadata.tables) == EXPECTED_TABLES
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    assert "broker_order_id" not in metadata.tables["paper_order"].columns
    command.check(config)


def test_paper_order_constraints_reject_invalid_values(migrated_schema):
    engine, _ = migrated_schema
    with engine.begin() as conn:
        source = uuid4()
        strategy = uuid4()
        account = uuid4()
        instrument = uuid4()
        conn.execute(text("INSERT INTO data_source (id, kind, name, rights_status, rights_version, display_allowed) VALUES (:id, 'SYNTHETIC', 'test', 'APPROVED', '1', true)"), {"id": source})
        conn.execute(text("INSERT INTO instrument (id, market, symbol, name, currency, listed_from, source_id) VALUES (:id, 'KRX', 'TEST', 'Test', 'KRW', '2020-01-01', :source)"), {"id": instrument, "source": source})
        conn.execute(text("INSERT INTO strategy_definition (id, slug, display_name, kind, status) VALUES (:id, 'test', 'Test', 'BUILTIN', 'ACTIVE')"), {"id": strategy})
        conn.execute(text("INSERT INTO paper_account (id, strategy_id, currency, initial_cash, status, recovery_state) VALUES (:id, :strategy, 'KRW', 100000, 'PAUSED', 'CLEAR')"), {"id": account, "strategy": strategy})
    order_sql = text("INSERT INTO paper_order (id, account_id, client_order_key, instrument_id, side, type, quantity, filled_quantity, status, submitted_at, version) VALUES (:id, :account, :key, :instrument, 'BUY', 'MARKET', :quantity, :filled, 'NEW', now(), 0)")
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(order_sql, {"id": uuid4(), "account": account, "key": "bad", "instrument": instrument, "quantity": 1, "filled": 2})
    with engine.begin() as conn:
        conn.execute(order_sql, {"id": uuid4(), "account": account, "key": "same", "instrument": instrument, "quantity": 1, "filled": 0})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(order_sql, {"id": uuid4(), "account": account, "key": "same", "instrument": instrument, "quantity": 1, "filled": 0})


def test_ledger_idempotency_and_nonnegative_cash(migrated_schema):
    engine, _ = migrated_schema
    source, strategy, instrument, account, other_account, other_order = (uuid4() for _ in range(6))
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO data_source (id, kind, name, rights_status, rights_version, display_allowed) VALUES (:id, 'SYNTHETIC', 'test', 'APPROVED', '1', true)"), {"id": source})
        conn.execute(text("INSERT INTO instrument (id, market, symbol, name, currency, listed_from, source_id) VALUES (:id, 'KRX', 'TEST', 'Test', 'KRW', '2020-01-01', :source)"), {"id": instrument, "source": source})
        conn.execute(text("INSERT INTO strategy_definition (id, slug, display_name, kind, status) VALUES (:id, 'test', 'Test', 'BUILTIN', 'ACTIVE')"), {"id": strategy})
    account_sql = text("INSERT INTO paper_account (id, strategy_id, currency, initial_cash, status, recovery_state) VALUES (:id, :strategy, 'KRW', :cash, 'PAUSED', 'CLEAR')")
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(account_sql, {"id": uuid4(), "strategy": strategy, "cash": -1})
    with engine.begin() as conn:
        conn.execute(account_sql, {"id": account, "strategy": strategy, "cash": 100})
        conn.execute(account_sql, {"id": other_account, "strategy": strategy, "cash": 100})
        conn.execute(text("INSERT INTO paper_order (id, account_id, client_order_key, instrument_id, side, type, quantity, filled_quantity, status, submitted_at, version) VALUES (:id, :account, 'other', :instrument, 'BUY', 'MARKET', 1, 0, 'NEW', now(), 0)"), {"id": other_order, "account": other_account, "instrument": instrument})
    ledger_sql = text("INSERT INTO account_ledger (id, account_id, event_key, event_type, instrument_id, cash_delta, reserved_cash_delta, quantity_delta, reserved_quantity_delta, currency, occurred_at) VALUES (:id, :account, 'event-1', 'FILL', :instrument, -10, 0, 1, 0, 'KRW', now())")
    with engine.begin() as conn:
        conn.execute(ledger_sql, {"id": uuid4(), "account": account, "instrument": instrument})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("UPDATE account_ledger SET cash_delta = 999 WHERE account_id = :account"), {"account": account})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(ledger_sql, {"id": uuid4(), "account": account, "instrument": instrument})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("INSERT INTO account_ledger (id, account_id, event_key, event_type, order_id, cash_delta, reserved_cash_delta, quantity_delta, reserved_quantity_delta, currency, occurred_at) VALUES (:id, :account, 'cross-account', 'FILL', :order, -10, 0, 1, 0, 'KRW', now())"), {"id": uuid4(), "account": account, "order": other_order})


def test_cumulative_fills_cannot_exceed_order_quantity(migrated_schema):
    engine, _ = migrated_schema
    source, strategy, instrument, account, order = (uuid4() for _ in range(5))
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO data_source (id, kind, name, rights_status, rights_version, display_allowed) VALUES (:id, 'SYNTHETIC', 'test', 'APPROVED', '1', true)"), {"id": source})
        conn.execute(text("INSERT INTO instrument (id, market, symbol, name, currency, listed_from, source_id) VALUES (:id, 'KRX', 'TEST', 'Test', 'KRW', '2020-01-01', :source)"), {"id": instrument, "source": source})
        conn.execute(text("INSERT INTO strategy_definition (id, slug, display_name, kind, status) VALUES (:id, 'test', 'Test', 'BUILTIN', 'ACTIVE')"), {"id": strategy})
        conn.execute(text("INSERT INTO paper_account (id, strategy_id, currency, initial_cash, status, recovery_state) VALUES (:id, :strategy, 'KRW', 100, 'PAUSED', 'CLEAR')"), {"id": account, "strategy": strategy})
        conn.execute(text("INSERT INTO paper_order (id, account_id, client_order_key, instrument_id, side, type, quantity, filled_quantity, status, submitted_at, version) VALUES (:id, :account, 'one', :instrument, 'BUY', 'MARKET', 1, 0, 'NEW', now(), 0)"), {"id": order, "account": account, "instrument": instrument})
    fill_sql = text("INSERT INTO paper_fill (id, order_id, fill_key, filled_at, quantity, price, fee, tax, slippage, data_snapshot_hash) VALUES (:id, :order, :key, now(), 0.6, 10, 0, 0, 0, 'abc')")
    first_fill = uuid4()
    with engine.begin() as conn:
        conn.execute(fill_sql, {"id": first_fill, "order": order, "key": "first"})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(fill_sql, {"id": uuid4(), "order": order, "key": "second"})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("UPDATE paper_fill SET quantity = 0.1 WHERE id = :id"), {"id": first_fill})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("UPDATE paper_order SET quantity = 0.1 WHERE id = :id"), {"id": order})
