from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from toss_trading.adapters.persistence.models import (
    backtest_result, backtest_run, backtest_trade, instrument,
    strategy_definition, strategy_version, data_source, dataset_version, candle,
)
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.application.backtests import (
    BacktestConfig, store_backtest_result, run_synthetic_backtest,
)
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.domain.backtest.costs import CostModel
from toss_trading.domain.backtest.metrics import EquityPoint, calculate_metrics
from toss_trading.domain.strategy.interface import StrategyDecision
from toss_trading.domain.strategy.version import create_strategy_version


class BuyOnce:
    implementation_id = "test-v1"
    code_hash = "a" * 64

    def evaluate(self, context):
        if len(context.candles) == 1:
            return StrategyDecision("TARGET_WEIGHT", context.symbol, context.instrument_id,
                                    Decimal("1"), "BUY_ONCE", context.candles[-1].bar_end_at, ())
        return StrategyDecision("HOLD", None, None, None, "HOLD",
                                context.candles[-1].bar_end_at, ())


@pytest.fixture
def prepared(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=2, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, dataset)
    strategy_id, version_id = uuid4(), uuid4()
    version = create_strategy_version(
        strategy_id=strategy_id, version=1, implementation_id="test-v1",
        code_hash="a" * 64, schema_version="1", market="KRX",
        interval="1d", parameters={})
    with engine.begin() as conn:
        instrument_id = conn.scalar(select(instrument.c.id))
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug="test-strategy", display_name="Test",
            kind="REFERENCE", status="ACTIVE"))
        conn.execute(strategy_version.insert().values(
            id=version_id, strategy_id=strategy_id, version=1, implementation_id="test-v1",
            code_hash="a" * 64, parameters_json={}, schema_version="1",
            market="KRX", interval="1d", created_at=datetime.now(timezone.utc)))
    model = CostModel(Decimal("1"), Decimal("2"), Decimal("3"))
    config = BacktestConfig(dataset.content_hash, version.fingerprint, "engine-1", "KRW",
                            dataset.sessions[0].opens_at, dataset.sessions[-1].closes_at,
                            17, Decimal("100000"), model, "SYN001", instrument_id)
    result = run_synthetic_backtest(dataset, "SYN001", instrument_id, BuyOnce(), version, config)
    return engine, dataset_id, version_id, config, result, (dataset, BuyOnce(), version)


def test_backtest_run_result_and_trade_are_saved_together(prepared):
    engine, dataset_id, version_id, config, result, proof = prepared
    run_id = store_backtest_result(engine, version_id, dataset_id, config, result, *proof)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(backtest_run)) == 1
        assert conn.scalar(select(func.count()).select_from(backtest_result)) == 1
        assert conn.scalar(select(func.count()).select_from(backtest_trade)) == 1
        row = conn.execute(select(backtest_run.c.config_hash, backtest_run.c.config_json,
                                  backtest_run.c.status).where(backtest_run.c.id == run_id)).one()
        assert row.config_hash == result.input_hash
        assert row.config_json["dataset_hash"] == config.dataset_hash
        assert row.status == "COMPLETED"
        assert conn.scalar(select(backtest_result.c.summary_json).where(
            backtest_result.c.run_id == run_id))["metrics"]["win_rate"] is None
        stored_trade = conn.execute(select(backtest_trade.c.price, backtest_trade.c.fee,
                                           backtest_trade.c.slippage)).one()
        assert stored_trade.price == result.trades[0].price
        assert stored_trade.fee == result.trades[0].fee
        assert stored_trade.slippage == result.trades[0].slippage


def test_store_rejects_wrong_strategy_and_inconsistent_replay(prepared):
    engine, dataset_id, version_id, config, result, proof = prepared
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id,
                              replace(config, strategy_hash="b" * 64), result, *proof)
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config,
                              replace(result, final_cash=result.final_cash + Decimal("1")), *proof)
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config,
                              replace(result, equity_curve=(result.equity_curve[0],
                                                           replace(result.equity_curve[1], equity=Decimal("1")))), *proof)
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config,
                              replace(result, trades=(replace(result.trades[0], fee=Decimal("0")),)), *proof)
    flat = tuple(EquityPoint(point.at, config.initial_cash) for point in result.equity_curve)
    forged = replace(result, trades=(), equity_curve=flat,
                     metrics=calculate_metrics(flat, ()),
                     final_cash=config.initial_cash, final_quantity=Decimal("0"))
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config, forged, *proof)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(backtest_run)) == 0


def test_store_checks_strategy_row_and_synthetic_provenance(prepared):
    engine, dataset_id, version_id, config, result, proof = prepared
    with engine.begin() as conn:
        conn.execute(strategy_version.update().where(strategy_version.c.id == version_id)
                     .values(code_hash="b" * 64))
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config, result, *proof)
    with engine.begin() as conn:
        conn.execute(strategy_version.update().where(strategy_version.c.id == version_id)
                     .values(code_hash="a" * 64))
        source_id = conn.scalar(select(dataset_version.c.source_id).where(dataset_version.c.id == dataset_id))
        conn.execute(data_source.update().where(data_source.c.id == source_id)
                     .values(kind="APPROVED_SAMPLE"))
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config, result, *proof)


def test_store_rejects_stale_dataset_hash_after_candle_change(prepared):
    engine, dataset_id, version_id, config, result, proof = prepared
    with engine.begin() as conn:
        row_id = conn.scalar(select(candle.c.id).where(candle.c.dataset_version_id == dataset_id).limit(1))
        conn.execute(candle.update().where(candle.c.id == row_id)
                     .values(high=Decimal("999999")))
    with pytest.raises(ValueError):
        store_backtest_result(engine, version_id, dataset_id, config, result, *proof)
