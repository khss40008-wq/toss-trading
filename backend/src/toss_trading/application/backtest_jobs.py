"""Process queued synthetic backtests with atomic result publication."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import dataset_version, instrument, job, strategy_version
from toss_trading.application.backtests import (
    ENGINE_VERSION, BacktestConfig, run_synthetic_backtest, store_backtest_result,
)
from toss_trading.application.paper_commands import RiskBlocked, _market, _verify_synthetic_dataset
from toss_trading.domain.backtest.costs import CostModel
from toss_trading.domain.strategy.moving_average import MovingAverageCrossStrategy, create_reference_version


def run_pending_backtest(engine: Engine) -> bool:
    with engine.begin() as conn:
        row = conn.execute(select(job).where(
            job.c.kind == "BACKTEST", job.c.status == "PENDING"
        ).order_by(job.c.created_at, job.c.id).limit(1).with_for_update(skip_locked=True)).one_or_none()
        if row is None:
            return False
        try:
            with conn.begin_nested():
                result_id = _calculate(conn, row.payload_json)
        except RiskBlocked as error:
            status, extra = "BLOCKED", {"failure_code": error.code}
        except (ValueError, TypeError, KeyError, ArithmeticError):
            status, extra = "FAILED", {"failure_code": "BACKTEST_INPUT_INVALID"}
        else:
            status, extra = "COMPLETED", {"result_id": str(result_id)}
        conn.execute(job.update().where(job.c.id == row.id).values(
            attempts=row.attempts + 1, status=status,
            payload_json={**row.payload_json, **extra}))
        return True


def load_inputs(conn, strategy_version_id: UUID, dataset_id: UUID, instrument_id: UUID):
    record = conn.execute(select(strategy_version).where(
        strategy_version.c.id == strategy_version_id)).one_or_none()
    if record is None:
        raise ValueError("strategy version missing")
    version = create_reference_version(strategy_id=record.strategy_id, version=record.version,
                                       **record.parameters_json)
    if (version.implementation_id, version.code_hash, version.schema_version,
            version.market, version.interval) != (record.implementation_id, record.code_hash,
            record.schema_version, record.market, record.interval):
        raise ValueError("strategy version mismatch")
    symbol = conn.scalar(select(instrument.c.symbol).join(
        dataset_version, instrument.c.source_id == dataset_version.c.source_id
    ).where(instrument.c.id == instrument_id, dataset_version.c.id == dataset_id))
    dataset = _verify_synthetic_dataset(conn, dataset_id)
    bars = tuple(bar for bar in dataset.candles if bar.symbol == symbol)
    if not bars:
        raise RiskBlocked("DATA_MISSING")
    _market(conn, dataset_id, instrument_id, bars[0].bar_start_at)
    return version, dataset, bars


def _calculate(conn, payload: dict) -> UUID:
    strategy_version_id = UUID(payload["strategy_version_id"])
    dataset_id = UUID(payload["dataset_version_id"])
    instrument_id = UUID(payload["instrument_id"])
    version, dataset, bars = load_inputs(conn, strategy_version_id, dataset_id, instrument_id)
    if payload["seed"] != dataset.seed:
        raise ValueError("backtest seed mismatch")
    config = BacktestConfig(
        dataset.content_hash, version.fingerprint, ENGINE_VERSION, dataset.currency,
        bars[0].bar_start_at, bars[-1].bar_end_at, dataset.seed, Decimal(payload["initial_cash"]),
        CostModel(*(Decimal(payload[name]) for name in ("fee_bps", "sell_tax_bps", "slippage_bps"))),
        bars[0].symbol, instrument_id,
    )
    evaluator = MovingAverageCrossStrategy()
    result = run_synthetic_backtest(dataset, config.symbol, instrument_id, evaluator, version, config)
    return store_backtest_result(conn, strategy_version_id, dataset_id, config, result,
                                 dataset, evaluator, version)
