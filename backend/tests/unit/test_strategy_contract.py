"""Pure, versioned strategy decisions over available synthetic snapshots."""

from dataclasses import FrozenInstanceError
from datetime import date, timedelta
from decimal import Decimal, localcontext
from uuid import uuid4

import pytest

from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.strategy.interface import (
    FutureDataError, StrategyContext, StrategyContractError, StrategyDecision,
    evaluate_strategy,
)
from toss_trading.domain.strategy.registry import StrategyRegistry
from toss_trading.domain.strategy.version import create_strategy_version


def _version(parameters=None):
    return create_strategy_version(
        strategy_id=uuid4(), version=1, implementation_id="reference-test-v1",
        code_hash="a" * 64, schema_version="1", market="KRX", interval="1d",
        parameters={"short_window": 2, "long_window": 3} if parameters is None else parameters,
    )


def _context(version=None):
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3, symbols=("SYN001",),
    )
    return StrategyContext(
        decision_at=dataset.candles[-1].available_at,
        market="KRX", symbol="SYN001", instrument_id=uuid4(), interval="1d",
        candles=dataset.candles, dataset_hash=dataset.content_hash,
        source_kind="SYNTHETIC", quality_version="1",
        strategy_version=version or _version(), cash=Decimal("100000"),
        position_quantity=Decimal("0"), previous_state=(),
    )


class HoldEvaluator:
    implementation_id = "reference-test-v1"
    code_hash = "a" * 64

    def evaluate(self, context: StrategyContext) -> StrategyDecision:
        return StrategyDecision(
            action="HOLD", symbol=None, instrument_id=None, target_weight=None,
            reason_code="NO_SIGNAL", reference_at=context.candles[-1].bar_end_at,
            next_state=context.previous_state,
        )


def test_same_version_and_snapshot_give_same_decision():
    context = _context()
    registry = StrategyRegistry()
    registry.register("test", HoldEvaluator())
    assert registry.evaluate("test", context) == registry.evaluate("test", context)
    assert registry.evaluate("test", context).action == "HOLD"


def test_future_snapshot_is_rejected_before_evaluator_runs():
    context = _context()
    early = context.candles[0].available_at - timedelta(seconds=1)
    with pytest.raises(FutureDataError):
        evaluate_strategy(HoldEvaluator(), StrategyContext(
            decision_at=early, market=context.market, symbol=context.symbol,
            instrument_id=context.instrument_id,
            interval=context.interval, candles=context.candles[:1],
            dataset_hash=context.dataset_hash, source_kind=context.source_kind,
            quality_version=context.quality_version,
            strategy_version=context.strategy_version, cash=context.cash,
            position_quantity=context.position_quantity, previous_state=(),
        ))


def test_version_parameters_are_immutable_and_canonical():
    strategy_id = uuid4()
    base = dict(strategy_id=strategy_id, version=1, implementation_id="ref-v1",
                code_hash="a" * 64, schema_version="1", market="KRX", interval="1d")
    first = create_strategy_version(**base, parameters={"b": 3, "a": 2})
    second = create_strategy_version(**base, parameters={"a": 2, "b": 3})
    assert first == second
    assert first.fingerprint == second.fingerprint
    with pytest.raises(FrozenInstanceError):
        first.version = 2
    for bad in ({"x": []}, {"x": float("nan")}, {"x": {"nested": 1}}):
        with pytest.raises(ValueError):
            create_strategy_version(**base, parameters=bad)


def test_unregistered_code_and_invalid_decision_are_rejected():
    registry = StrategyRegistry()
    with pytest.raises(StrategyContractError):
        registry.evaluate("missing", _context())

    class BadEvaluator(HoldEvaluator):
        def evaluate(self, context):
            return StrategyDecision(
                action="TARGET_WEIGHT", symbol="SYN001",
                instrument_id=context.instrument_id, target_weight=Decimal("1.5"),
                reason_code="BAD", reference_at=context.candles[-1].bar_end_at,
                next_state=(),
            )

    with pytest.raises(StrategyContractError):
        evaluate_strategy(BadEvaluator(), _context())


def test_decision_cannot_cite_a_bar_missing_from_its_snapshot():
    class InventedReference(HoldEvaluator):
        def evaluate(self, context):
            return StrategyDecision(
                action="HOLD", symbol=None, instrument_id=None, target_weight=None,
                reason_code="NO_SIGNAL",
                reference_at=context.candles[-1].bar_end_at - timedelta(hours=1),
                next_state=(),
            )

    with pytest.raises(StrategyContractError):
        evaluate_strategy(InventedReference(), _context())


def test_evaluator_code_must_match_pinned_version():
    class ChangedEvaluator(HoldEvaluator):
        code_hash = "b" * 64

    with pytest.raises(StrategyContractError):
        evaluate_strategy(ChangedEvaluator(), _context())


def test_target_must_use_the_context_instrument_id():
    class WrongInstrument(HoldEvaluator):
        def evaluate(self, context):
            return StrategyDecision(
                action="TARGET_WEIGHT", symbol=context.symbol,
                instrument_id=uuid4(), target_weight=Decimal("1"),
                reason_code="WRONG_ID", reference_at=context.candles[-1].bar_end_at,
                next_state=(),
            )

    with pytest.raises(StrategyContractError):
        evaluate_strategy(WrongInstrument(), _context())


def test_decimal_parameter_fingerprint_ignores_decimal_context():
    strategy_id = uuid4()
    args = dict(strategy_id=strategy_id, version=1, implementation_id="ref-v1",
                code_hash="a" * 64, schema_version="1", market="KRX", interval="1d",
                parameters={"threshold": Decimal("123456789.123456789")})
    baseline = create_strategy_version(**args).fingerprint
    with localcontext() as decimal_context:
        decimal_context.prec = 6
        assert create_strategy_version(**args).fingerprint == baseline
