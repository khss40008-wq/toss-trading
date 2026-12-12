"""Evaluate one confirmed synthetic daily bar for the built-in strategy."""

from decimal import Context, Decimal, ROUND_FLOOR, localcontext
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from toss_trading.adapters.persistence.models import (
    dataset_version, instrument, paper_order, strategy_run, strategy_version,
)
from toss_trading.adapters.persistence.paper_repository import _replay_account
from toss_trading.application.paper_commands import (
    RiskBlocked, _market, fill_paper_order, submit_paper_order,
)
from toss_trading.domain.market.models import MarketDataset
from toss_trading.domain.strategy.interface import StrategyContext, evaluate_strategy
from toss_trading.domain.strategy.moving_average import MovingAverageCrossStrategy, create_reference_version


def evaluate_paper_tick(conn: Connection, run, account, snapshot, dataset: MarketDataset) -> None:
    """Advance one bar using the run's frozen instrument and strategy."""
    instrument_id = UUID(run.checkpoint_json["instrument_id"])
    symbol = conn.scalar(select(instrument.c.symbol).join(
        dataset_version, dataset_version.c.source_id == instrument.c.source_id
    ).where(instrument.c.id == instrument_id, dataset_version.c.id == run.dataset_version_id))
    bars = tuple(bar for bar in dataset.candles if bar.symbol == symbol)
    if not bars:
        raise RiskBlocked("DATA_MISSING")
    index = next((index for index, bar in enumerate(bars)
                  if run.last_evaluated_at is None or bar.available_at > run.last_evaluated_at), None)
    if index is None:
        return
    bar = bars[index]
    if bar.available_at > conn.scalar(select(func.clock_timestamp())):
        raise RiskBlocked("DATA_NOT_AVAILABLE")
    _market(conn, run.dataset_version_id, instrument_id, bar.bar_start_at)
    record = conn.execute(select(strategy_version).where(
        strategy_version.c.id == run.strategy_version_id)).one()
    version = create_reference_version(
        strategy_id=record.strategy_id, version=record.version, **record.parameters_json)
    if (version.implementation_id, version.code_hash, version.schema_version,
            version.market, version.interval) != (record.implementation_id, record.code_hash,
            record.schema_version, record.market, record.interval):
        raise RiskBlocked("STRATEGY_VERSION_MISMATCH")
    with localcontext(Context(prec=38)):
        pending = conn.execute(select(paper_order).where(
            paper_order.c.account_id == account.id,
            paper_order.c.instrument_id == instrument_id,
            paper_order.c.status.in_(("OPEN", "PARTIALLY_FILLED")),
            paper_order.c.strategy_run_id == run.id,
            paper_order.c.submitted_at < bar.bar_start_at,
        ).order_by(paper_order.c.submitted_at, paper_order.c.id).limit(1)).one_or_none()
        if pending is not None:
            crosses = (bar.close <= pending.limit_price if pending.side == "BUY"
                       else bar.close >= pending.limit_price)
            if crosses:
                fill_paper_order(
                    conn, order_id=pending.id, dataset_version_id=run.dataset_version_id,
                    bar_start_at=bar.bar_start_at, fill_key=f"{run.id}:{index}:fill",
                    quantity=pending.quantity - pending.filled_quantity,
                    fee=Decimal(0), tax=Decimal(0), slippage=Decimal(0), now=bar.available_at)
                snapshot = _replay_account(conn, account)
        held = snapshot.quantities.get(instrument_id, Decimal(0))
        decision = evaluate_strategy(MovingAverageCrossStrategy(), StrategyContext(
            decision_at=bar.available_at, market=dataset.market, symbol=symbol,
            instrument_id=instrument_id, interval="1d", candles=bars[:index + 1],
            dataset_hash=dataset.content_hash, source_kind=dataset.source_kind,
            quality_version=dataset.generator_version, strategy_version=version,
            cash=snapshot.cash - snapshot.reserved_cash, position_quantity=held, previous_state=(),
        ))
        if pending is None and decision.target_weight is not None:
            target = ((snapshot.cash + held * bar.close) * decision.target_weight
                      / bar.close).to_integral_value(rounding=ROUND_FLOOR)
            delta = target - held
            if delta:
                amount = abs(delta)
                submit_paper_order(
                    conn, account_id=account.id, instrument_id=instrument_id,
                    dataset_version_id=run.dataset_version_id, bar_start_at=bar.bar_start_at,
                    client_order_key=f"{run.id}:{index}:order", side="BUY" if delta > 0 else "SELL",
                    quantity=amount, limit_price=bar.close,
                    reserved_amount=amount * bar.close if delta > 0 else Decimal(0),
                    now=bar.available_at, strategy_run_id=run.id)
    conn.execute(strategy_run.update().where(strategy_run.c.id == run.id).values(
        last_evaluated_at=bar.available_at,
        checkpoint_json={**run.checkpoint_json, "cost_model": "synthetic-zero-v1",
                         "last_reason": decision.reason_code}))
