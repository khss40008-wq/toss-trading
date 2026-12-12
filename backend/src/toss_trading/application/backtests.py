"""Canonical backtest input identity for reproducible synthetic runs."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN, localcontext
from uuid import UUID
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from toss_trading.adapters.persistence.transactions import command_transaction

from toss_trading.domain.backtest.clock import PortfolioSnapshot, run_backtest_clock
from toss_trading.domain.backtest.costs import CostModel, price_and_cost
from toss_trading.domain.backtest.metrics import (
    BacktestMetrics, ClosedTrade, EquityPoint, calculate_metrics,
)
from toss_trading.domain.decimal_utils import canonical_decimal
from toss_trading.domain.market.models import MarketDataset
from toss_trading.domain.strategy.interface import StrategyEvaluator
from toss_trading.domain.strategy.version import StrategyVersion
from toss_trading.adapters.persistence.models import (
    backtest_run, backtest_result, backtest_trade, dataset_version,
    strategy_version, data_source, instrument, candle,
)
from toss_trading.domain.strategy.version import create_strategy_version


ENGINE_VERSION = "engine-1"
CALCULATION_VERSION = "metrics-1"


@dataclass(frozen=True)
class BacktestConfig:
    dataset_hash: str
    strategy_hash: str
    engine_version: str
    currency: str
    start_at: datetime
    end_at: datetime
    seed: int
    initial_cash: Decimal
    cost_model: CostModel
    symbol: str
    instrument_id: UUID


def config_payload(config: BacktestConfig) -> dict:
    if (config.start_at.tzinfo is None or config.end_at.tzinfo is None
            or config.start_at >= config.end_at or config.initial_cash <= 0
            or config.currency != "KRW" or not config.dataset_hash or not config.strategy_hash
            or config.engine_version != ENGINE_VERSION or not isinstance(config.seed, int)
            or not config.symbol or not isinstance(config.instrument_id, UUID)):
        raise ValueError("invalid backtest configuration")
    as_utc = lambda at: at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "dataset_hash": config.dataset_hash,
        "strategy_hash": config.strategy_hash,
        "engine_version": config.engine_version,
        "currency": config.currency,
        "start_at": as_utc(config.start_at),
        "end_at": as_utc(config.end_at),
        "seed": config.seed,
        "initial_cash": canonical_decimal(config.initial_cash),
        "symbol": config.symbol,
        "instrument_id": str(config.instrument_id),
        "cost_model": {name: canonical_decimal(getattr(config.cost_model, name))
                       for name in ("fee_bps", "sell_tax_bps", "slippage_bps")},
    }
def config_hash(config: BacktestConfig) -> str:
    return hashlib.sha256(json.dumps(config_payload(config), sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BacktestTrade:
    sequence: int
    instrument_id: UUID
    signal_at: datetime
    fill_at: datetime
    side: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    tax: Decimal
    slippage: Decimal
    reason: str


@dataclass(frozen=True)
class BacktestResult:
    input_hash: str
    trades: tuple[BacktestTrade, ...]
    equity_curve: tuple[EquityPoint, ...]
    metrics: BacktestMetrics
    final_cash: Decimal
    final_quantity: Decimal


def run_synthetic_backtest(dataset: MarketDataset, symbol: str, instrument_id: UUID,
                           evaluator: StrategyEvaluator, version: StrategyVersion,
                           config: BacktestConfig) -> BacktestResult:
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        return _run_synthetic_backtest(dataset, symbol, instrument_id, evaluator, version, config)


def _run_synthetic_backtest(dataset: MarketDataset, symbol: str, instrument_id: UUID,
                            evaluator: StrategyEvaluator, version: StrategyVersion,
                            config: BacktestConfig) -> BacktestResult:
    fingerprint = config_hash(config)
    bars = tuple(bar for bar in dataset.candles if bar.symbol == symbol)
    if (config.dataset_hash != dataset.content_hash or config.strategy_hash != version.fingerprint
            or config.seed != dataset.seed or config.currency != dataset.currency
            or config.symbol != symbol or config.instrument_id != instrument_id
            or not bars or config.start_at != bars[0].bar_start_at
            or config.end_at != bars[-1].bar_end_at):
        raise ValueError("backtest input does not match frozen data and strategy")
    cash = config.initial_cash
    quantity = Decimal("0")
    basis = Decimal("0")
    open_trade_pnl = Decimal("0")
    trades: list[BacktestTrade] = []
    closed: list[ClosedTrade] = []
    curve: list[EquityPoint] = []

    def apply_execution(opportunity, previous):
        nonlocal cash, quantity, basis, open_trade_pnl
        if previous != PortfolioSnapshot(cash, quantity):
            raise ValueError("stale backtest portfolio")
        mark_price = opportunity.price
        equity = cash + quantity * mark_price
        target_quantity = (equity * opportunity.target_weight / mark_price).to_integral_value(rounding=ROUND_FLOOR)
        delta = target_quantity - quantity
        if delta > 0:
            side = "BUY"
            # Bound the whole-share order analytically before a rounding adjustment.
            unit_cost = price_and_cost(config.cost_model, side, Decimal("1"), mark_price)
            affordable = (cash / (unit_cost.gross + unit_cost.fee)).to_integral_value(rounding=ROUND_FLOOR)
            delta = min(delta, affordable)
            while delta > 0:
                modeled = price_and_cost(config.cost_model, side, delta, mark_price)
                if modeled.gross + modeled.fee <= cash:
                    break
                delta -= 1
            if delta <= 0:
                return previous
            modeled = price_and_cost(config.cost_model, side, delta, mark_price)
            cash -= modeled.gross + modeled.fee
            basis += modeled.gross + modeled.fee
            quantity += delta
        elif delta < 0:
            side = "SELL"
            sold = -delta
            modeled = price_and_cost(config.cost_model, side, sold, mark_price)
            released_basis = basis * sold / quantity
            basis -= released_basis
            quantity -= sold
            proceeds = modeled.gross - modeled.fee - modeled.tax
            cash += proceeds
            open_trade_pnl += proceeds - released_basis
            if quantity == 0:
                closed.append(ClosedTrade(open_trade_pnl))
                open_trade_pnl = Decimal("0")
            delta = sold
        else:
            return previous
        trades.append(BacktestTrade(
            len(trades) + 1, opportunity.instrument_id, opportunity.signal_at,
            opportunity.fill_at, side, delta, modeled.execution_price,
            modeled.fee, modeled.tax, modeled.slippage, "TARGET_WEIGHT"))
        return PortfolioSnapshot(cash, quantity)

    run_backtest_clock(dataset, symbol=symbol, instrument_id=instrument_id,
                       evaluator=evaluator, version=version, cash=cash,
                       position_quantity=quantity, apply_execution=apply_execution)
    # Rebuild marks from the immutable trade log so each point uses prior fills.
    replay_cash = config.initial_cash
    replay_quantity = Decimal("0")
    trade_index = 0
    for bar in bars:
        while trade_index < len(trades) and trades[trade_index].fill_at <= bar.available_at:
            trade = trades[trade_index]
            modeled_amount = trade.quantity * trade.price
            if trade.side == "BUY":
                replay_cash -= modeled_amount + trade.fee
                replay_quantity += trade.quantity
            else:
                replay_cash += modeled_amount - trade.fee - trade.tax
                replay_quantity -= trade.quantity
            trade_index += 1
        curve.append(EquityPoint(bar.available_at, replay_cash + replay_quantity * bar.close))
    return BacktestResult(fingerprint, tuple(trades), tuple(curve),
                          calculate_metrics(tuple(curve), tuple(closed)), cash, quantity)


def store_backtest_result(engine: Engine | Connection, strategy_version_id: UUID,
                          dataset_version_id: UUID, config: BacktestConfig,
                          result: BacktestResult, dataset: MarketDataset,
                          evaluator: StrategyEvaluator, version: StrategyVersion) -> UUID:
    """Persist one completed synthetic backtest and its immutable detail atomically."""
    if result.input_hash != config_hash(config) or not result.equity_curve:
        raise ValueError("backtest result and input mismatch")
    expected_result = run_synthetic_backtest(
        dataset, config.symbol, config.instrument_id, evaluator, version, config)
    if result != expected_result:
        raise ValueError("backtest result differs from deterministic strategy replay")
    if result.equity_curve[0].at < config.start_at or result.equity_curve[-1].at < config.end_at:
        # The final close becomes available after end_at, so the latter is valid.
        raise ValueError("backtest equity period mismatch")
    run_id = uuid4()
    now = datetime.now(timezone.utc)
    summary = {
        "source_kind": "SYNTHETIC",
        "input_hash": result.input_hash,
        "metrics": {
            "total_return": canonical_decimal(result.metrics.total_return),
            "cagr": None if result.metrics.cagr is None else canonical_decimal(result.metrics.cagr),
            "max_drawdown": canonical_decimal(result.metrics.max_drawdown),
            "win_rate": None if result.metrics.win_rate is None else canonical_decimal(result.metrics.win_rate),
            "closed_trade_count": result.metrics.closed_trade_count,
        },
        "final_cash": canonical_decimal(result.final_cash),
        "final_quantity": canonical_decimal(result.final_quantity),
        "equity_curve": [{"at": point.at.astimezone(timezone.utc).isoformat(),
                          "equity": canonical_decimal(point.equity)}
                         for point in result.equity_curve],
    }
    with command_transaction(engine) as conn:
        version_row = conn.execute(select(strategy_version).where(
            strategy_version.c.id == strategy_version_id)).one_or_none()
        if version_row is None:
            raise ValueError("strategy version missing")
        parameters = _decode_parameters(version_row.parameters_json)
        stored_version = create_strategy_version(
            strategy_id=version_row.strategy_id, version=version_row.version,
            implementation_id=version_row.implementation_id,
            code_hash=version_row.code_hash, schema_version=version_row.schema_version,
            market=version_row.market, interval=version_row.interval,
            parameters=parameters)
        if stored_version.fingerprint != config.strategy_hash:
            raise ValueError("stored strategy does not match backtest input")
        source_row = conn.execute(select(
            dataset_version.c.content_hash, dataset_version.c.source_id, dataset_version.c.seed,
            dataset_version.c.generator_version, dataset_version.c.calendar_version,
            data_source.c.kind, data_source.c.name, data_source.c.rights_status,
            data_source.c.rights_version, data_source.c.display_allowed,
        ).join(data_source, dataset_version.c.source_id == data_source.c.id).where(
            dataset_version.c.id == dataset_version_id)).one_or_none()
        if (source_row is None or source_row.content_hash != config.dataset_hash
                or source_row.seed != config.seed
                or source_row.kind != "SYNTHETIC" or source_row.rights_status != "SYNTHETIC_ONLY"
                or not source_row.display_allowed
                or source_row.name != dataset.source_name
                or source_row.rights_version != dataset.rights_version
                or source_row.generator_version != dataset.generator_version
                or source_row.calendar_version != dataset.calendar_version):
            raise ValueError("stored synthetic dataset does not match backtest input")
        instrument_row = conn.execute(select(instrument.c.symbol, instrument.c.source_id).where(
            instrument.c.id == config.instrument_id)).one_or_none()
        if (instrument_row is None or instrument_row.symbol != config.symbol
                or instrument_row.source_id != source_row.source_id):
            raise ValueError("instrument does not match backtest input")
        stored_bars = conn.execute(select(
            instrument.c.symbol, candle.c.instrument_id, candle.c.interval,
            candle.c.bar_start_at, candle.c.bar_end_at, candle.c.available_at,
            candle.c.open, candle.c.high, candle.c.low, candle.c.close,
            candle.c.volume, candle.c.quality_status,
        ).join(instrument, candle.c.instrument_id == instrument.c.id).where(
            candle.c.dataset_version_id == dataset_version_id)).all()
        expected_bars = {(bar.symbol, bar.bar_start_at): bar for bar in dataset.candles}
        if len(stored_bars) != len(expected_bars):
            raise ValueError("stored candles differ from replay input")
        for stored in stored_bars:
            source = expected_bars.get((stored.symbol, stored.bar_start_at))
            if (source is None or stored.interval != "1d"
                    or (stored.symbol == config.symbol and stored.instrument_id != config.instrument_id)
                    or (stored.bar_end_at, stored.available_at, stored.open, stored.high,
                        stored.low, stored.close, stored.volume, stored.quality_status) !=
                       (source.bar_end_at, source.available_at, source.open, source.high,
                        source.low, source.close, source.volume, source.quality_status)):
                raise ValueError("stored candles differ from replay input")
        bars = tuple(sorted((bar for bar in stored_bars if bar.symbol == config.symbol),
                            key=lambda bar: bar.bar_start_at))
        _verify_result_replay(config, result, bars)
        conn.execute(backtest_run.insert().values(
            id=run_id, strategy_version_id=strategy_version_id,
            dataset_version_id=dataset_version_id, config_json=config_payload(config),
            config_hash=result.input_hash, engine_version=config.engine_version,
            seed=config.seed, started_at=now, finished_at=now, status="COMPLETED"))
        conn.execute(backtest_result.insert().values(
            run_id=run_id, summary_json=summary, equity_curve_ref=None,
            warnings_json=[], calculation_version=CALCULATION_VERSION))
        if result.trades:
            conn.execute(backtest_trade.insert(), [
                {"id": uuid4(), "run_id": run_id, "sequence": item.sequence,
                 "instrument_id": item.instrument_id, "signal_at": item.signal_at,
                 "fill_at": item.fill_at, "side": item.side, "quantity": item.quantity,
                 "price": item.price, "fee": item.fee, "tax": item.tax,
                 "slippage": item.slippage, "reason": item.reason}
                for item in result.trades
            ])
    return run_id


def _decode_parameters(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("invalid stored strategy parameters")
    decoded = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            kind, content = value.get("type"), value.get("value")
            if kind == "decimal":
                value = Decimal(content)
            elif kind == "int":
                value = int(content)
            elif kind == "str":
                value = content
            elif kind == "bool" and content in ("true", "false"):
                value = content == "true"
            else:
                raise ValueError("invalid stored strategy parameter")
        decoded[key] = value
    return decoded


def _verify_result_replay(config: BacktestConfig, result: BacktestResult, bars) -> None:
    if (not bars or len(bars) != len(result.equity_curve)
            or bars[0].bar_start_at != config.start_at
            or bars[-1].bar_end_at != config.end_at
            or bars[-1].available_at != result.equity_curve[-1].at):
        raise ValueError("backtest curve does not match stored candles")
    with localcontext() as context:
        context.prec = 38
        context.rounding = ROUND_HALF_EVEN
        cash = config.initial_cash
        quantity = Decimal("0")
        basis = Decimal("0")
        open_pnl = Decimal("0")
        closed = []
        index = 0
        valid_signals = set()
        for bar, point in zip(bars, result.equity_curve, strict=True):
            while index < len(result.trades) and result.trades[index].fill_at <= bar.available_at:
                trade = result.trades[index]
                if (trade.sequence != index + 1 or trade.instrument_id != config.instrument_id
                        or trade.signal_at not in valid_signals
                        or trade.fill_at != bar.bar_start_at
                        or trade.fill_at <= trade.signal_at
                        or trade.quantity <= 0 or trade.quantity != trade.quantity.to_integral_value()):
                    raise ValueError("invalid backtest trade chronology")
                modeled = price_and_cost(config.cost_model, trade.side, trade.quantity, bar.open)
                if (trade.price, trade.fee, trade.tax, trade.slippage) != (
                        modeled.execution_price, modeled.fee, modeled.tax, modeled.slippage):
                    raise ValueError("backtest trade costs do not replay")
                if trade.side == "BUY":
                    cash -= modeled.gross + modeled.fee
                    quantity += trade.quantity
                    basis += modeled.gross + modeled.fee
                else:
                    if trade.quantity > quantity:
                        raise ValueError("backtest trade oversells")
                    released = basis * trade.quantity / quantity
                    basis -= released
                    quantity -= trade.quantity
                    proceeds = modeled.gross - modeled.fee - modeled.tax
                    cash += proceeds
                    open_pnl += proceeds - released
                    if quantity == 0:
                        closed.append(ClosedTrade(open_pnl))
                        open_pnl = Decimal("0")
                if cash < 0:
                    raise ValueError("backtest trade exceeds cash")
                index += 1
            if point.at != bar.available_at or point.equity != cash + quantity * bar.close:
                raise ValueError("backtest equity curve does not replay")
            valid_signals.add(bar.available_at)
        if (index != len(result.trades) or result.final_cash != cash
                or result.final_quantity != quantity
                or result.metrics != calculate_metrics(result.equity_curve, tuple(closed))):
            raise ValueError("backtest result does not replay")
