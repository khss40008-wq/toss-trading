from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from datetime import date
from uuid import UUID, uuid4

import pytest

from toss_trading.domain.backtest.costs import CostModel, price_and_cost
from toss_trading.domain.backtest.metrics import EquityPoint, ClosedTrade, calculate_metrics
from toss_trading.domain.backtest.comparison import ComparableRun, compare_runs, ComparisonError
from toss_trading.application.backtests import BacktestConfig, config_hash, run_synthetic_backtest
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.strategy.interface import StrategyDecision
from toss_trading.domain.strategy.version import create_strategy_version


T0 = datetime(2025, 1, 1, tzinfo=timezone.utc)


def test_costs_are_decimal_and_side_specific():
    model = CostModel(fee_bps=Decimal("10"), sell_tax_bps=Decimal("20"), slippage_bps=Decimal("5"))
    buy = price_and_cost(model, "BUY", Decimal("10"), Decimal("100"))
    sell = price_and_cost(model, "SELL", Decimal("10"), Decimal("100"))
    assert (buy.execution_price, buy.fee, buy.tax, buy.gross) == (
        Decimal("100.05"), Decimal("1.0005"), Decimal("0"), Decimal("1000.50"))
    assert (sell.execution_price, sell.fee, sell.tax, sell.gross) == (
        Decimal("99.95"), Decimal("0.9995"), Decimal("1.999"), Decimal("999.50"))
    with pytest.raises(ValueError):
        CostModel(fee_bps=Decimal("NaN"), sell_tax_bps=Decimal("0"), slippage_bps=Decimal("0"))


def test_metrics_hand_calculated_and_zero_trade_is_undefined():
    points = (EquityPoint(T0, Decimal("100")),
              EquityPoint(T0 + timedelta(days=182), Decimal("80")),
              EquityPoint(T0 + timedelta(days=365), Decimal("121")))
    result = calculate_metrics(points, (ClosedTrade(Decimal("10")), ClosedTrade(Decimal("-2"))))
    assert result.total_return == Decimal("0.21")
    assert result.cagr == Decimal("0.21")
    assert result.max_drawdown == Decimal("0.2")
    assert result.win_rate == Decimal("0.5")
    assert calculate_metrics(points, ()).win_rate is None
    assert calculate_metrics((EquityPoint(T0, Decimal("100")),), ()).cagr is None


def test_compare_rejects_different_conditions():
    base = ComparableRun("a", "dataset", "KRW", T0, T0 + timedelta(days=365),
                         "cost", Decimal("100"), Decimal("0.1"), "engine-1", "metrics-1",
                         "SYN001", "instrument-1")
    peer = ComparableRun("b", "dataset", "KRW", T0, T0 + timedelta(days=365),
                         "cost", Decimal("100"), Decimal("0.2"), "engine-1", "metrics-1",
                         "SYN001", "instrument-1")
    assert compare_runs(base, peer).return_difference == Decimal("0.1")
    with pytest.raises(ComparisonError):
        compare_runs(base, ComparableRun("b", "other", "KRW", T0,
                                        T0 + timedelta(days=365), "cost",
                                        Decimal("100"), Decimal("0.2"), "engine-1", "metrics-1",
                                        "SYN001", "instrument-1"))
    with pytest.raises(ComparisonError):
        compare_runs(base, ComparableRun("b", "dataset", "KRW", T0,
                                        T0 + timedelta(days=365), "cost",
                                        Decimal("100"), Decimal("0.2"), "engine-2", "metrics-1",
                                        "SYN001", "instrument-1"))
    with pytest.raises(ComparisonError):
        compare_runs(base, ComparableRun("b", "dataset", "KRW", T0,
                                        T0 + timedelta(days=365), "cost",
                                        Decimal("100"), Decimal("0.2"), "engine-1", "metrics-1",
                                        "SYN002", "instrument-2"))


def test_config_hash_normalizes_decimal_and_timezone():
    instrument_id = UUID("00000000-0000-0000-0000-000000000001")
    first = BacktestConfig("data", "strategy", "engine-1", "KRW", T0,
                           T0 + timedelta(days=1), 42, Decimal("100.00"),
                           CostModel(Decimal("1.0"), Decimal("2"), Decimal("3")),
                           "SYN001", instrument_id)
    same = BacktestConfig("data", "strategy", "engine-1", "KRW",
                          T0.astimezone(timezone(timedelta(hours=9))),
                          (T0 + timedelta(days=1)).astimezone(timezone(timedelta(hours=9))),
                          42, Decimal("100"), CostModel(Decimal("1"), Decimal("2.0"), Decimal("3.00")),
                          "SYN001", instrument_id)
    assert config_hash(first) == config_hash(same)
    assert config_hash(first) == "4f2b9db6694b221a90251b711ad67b3e557df647231a63efa1b299f743c7f417"
    with pytest.raises(ValueError):
        config_hash(replace(first, engine_version="unknown-engine"))


def test_runner_records_next_open_trade_cost_and_equity():
    class BuyOnce:
        implementation_id = "test-buy-once"
        code_hash = "b" * 64

        def evaluate(self, context):
            if len(context.candles) == 1:
                return StrategyDecision("TARGET_WEIGHT", context.symbol, context.instrument_id,
                                        Decimal("1"), "BUY_ONCE", context.candles[-1].bar_end_at, ())
            return StrategyDecision("HOLD", None, None, None, "HOLD",
                                    context.candles[-1].bar_end_at, ())

    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3, symbols=("SYN001",))
    version = create_strategy_version(strategy_id=uuid4(), version=1,
        implementation_id="test-buy-once", code_hash="b" * 64,
        schema_version="1", market="KRX", interval="1d", parameters={})
    model = CostModel(Decimal("10"), Decimal("20"), Decimal("5"))
    instrument_id = uuid4()
    config = BacktestConfig(dataset.content_hash, version.fingerprint, "engine-1", "KRW",
                            dataset.sessions[0].opens_at, dataset.sessions[-1].closes_at,
                            dataset.seed, Decimal("100000"), model, "SYN001", instrument_id)
    result = run_synthetic_backtest(dataset, "SYN001", instrument_id, BuyOnce(), version, config)
    assert len(result.trades) == 1
    assert result.trades[0].side == "BUY"
    assert result.trades[0].fill_at == dataset.candles[1].bar_start_at
    assert result.trades[0].fill_at > result.trades[0].signal_at
    assert result.trades[0].fee > 0 and result.trades[0].slippage > 0
    assert result.equity_curve[0].equity == Decimal("100000")
    assert result.final_cash >= 0
    assert result.input_hash == config_hash(config)


def test_total_loss_cagr_and_decimal_context_are_deterministic():
    points = (EquityPoint(T0, Decimal("100")),
              EquityPoint(T0 + timedelta(days=366), Decimal("121")))
    with localcontext() as context:
        context.prec = 8
        low = calculate_metrics(points, ()).cagr
    with localcontext() as context:
        context.prec = 28
        high = calculate_metrics(points, ()).cagr
    assert low == high
    total_loss = (EquityPoint(T0, Decimal("100")),
                  EquityPoint(T0 + timedelta(days=365), Decimal("0")))
    assert calculate_metrics(total_loss, ()).cagr == Decimal("-1")


def test_cost_values_match_database_precision_and_context():
    model = CostModel(Decimal("3.3"), Decimal("2.2"), Decimal("1"))
    with localcontext() as context:
        context.prec = 8
        low = price_and_cost(model, "BUY", Decimal("17"), Decimal("100.01"))
    with localcontext() as context:
        context.prec = 28
        high = price_and_cost(model, "BUY", Decimal("17"), Decimal("100.01"))
    assert low == high
    assert all(value.as_tuple().exponent >= -8 for value in (
        low.execution_price, low.gross, low.fee, low.tax, low.slippage))
