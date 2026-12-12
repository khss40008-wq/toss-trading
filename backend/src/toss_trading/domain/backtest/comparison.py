"""Refuse ranked comparisons when backtest conditions differ."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext


class ComparisonError(ValueError):
    pass


@dataclass(frozen=True)
class ComparableRun:
    run_id: str
    dataset_hash: str
    currency: str
    start_at: datetime
    end_at: datetime
    cost_hash: str
    initial_cash: Decimal
    total_return: Decimal
    engine_version: str
    calculation_version: str
    symbol: str
    instrument_id: str


@dataclass(frozen=True)
class Comparison:
    left_id: str
    right_id: str
    return_difference: Decimal


def compare_runs(left: ComparableRun, right: ComparableRun) -> Comparison:
    conditions = lambda run: (run.dataset_hash, run.currency, run.start_at, run.end_at,
                              run.cost_hash, run.initial_cash, run.engine_version,
                              run.calculation_version, run.symbol, run.instrument_id)
    if conditions(left) != conditions(right):
        raise ComparisonError("backtest conditions differ")
    with localcontext() as context:
        context.prec = 38
        return Comparison(left.run_id, right.run_id, right.total_return - left.total_return)
