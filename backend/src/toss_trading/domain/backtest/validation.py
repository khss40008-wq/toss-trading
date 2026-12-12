"""Chronological candidate selection and one held-out replay.

The caller supplies immutable candidates and a replay which starts each
segment with the same capital and uses only the supplied session window.
This helper does not constrain what an injected callable can access.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Context, Decimal, localcontext
from typing import Callable, Generic, TypeVar


Candidate = TypeVar("Candidate")


@dataclass(frozen=True)
class HoldoutResult(Generic[Candidate]):
    selected: Candidate
    training_return: Decimal
    validation_return: Decimal
    validation_sharpe: Decimal | None


def _check_equity(equity: tuple[Decimal, ...]) -> None:
    last = len(equity) - 1
    if any(not isinstance(value, Decimal) or not value.is_finite() or value < 0
           or (value == 0 and (index == 0 or index != last))
           for index, value in enumerate(equity)):
        raise ValueError("daily equity must be finite and positive before the final mark")


def daily_sharpe(equity: tuple[Decimal, ...], *, periods_per_year: int = 252) -> Decimal | None:
    """Annualized sample Sharpe of simple daily returns with zero risk-free rate."""
    _check_equity(equity)
    if type(periods_per_year) is not int or periods_per_year < 1:
        raise ValueError("periods_per_year must be a positive integer")
    if len(equity) < 3:
        return None
    with localcontext(Context(prec=38)):
        returns = [second / first - 1 for first, second in zip(equity, equity[1:])]
        mean = sum(returns) / len(returns)
        variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
        if variance == 0:
            return None
        return mean / variance.sqrt() * Decimal(periods_per_year).sqrt()


def evaluate_holdout(candidates: tuple[Candidate, ...], sessions: tuple[date, ...], *,
                     train_count: int, initial_equity: Decimal,
                     replay: Callable[[Candidate, tuple[date, ...], Decimal], tuple[Decimal, ...]]) -> HoldoutResult[Candidate]:
    """Select on training total return, then evaluate only that candidate on validation."""
    if (not candidates or type(train_count) is not int or not 3 <= train_count <= len(sessions) - 3
            or any(type(day) is not date for day in sessions)
            or any(first >= second for first, second in zip(sessions, sessions[1:]))):
        raise ValueError("training and validation need separate chronological windows")
    training, validation = sessions[:train_count], sessions[train_count:]
    _check_equity((initial_equity,))

    def score(candidate: Candidate, window: tuple[date, ...]) -> tuple[Decimal, tuple[Decimal, ...]]:
        equity = tuple(replay(candidate, window, initial_equity))
        if len(equity) != len(window):
            raise ValueError("replay must return one equity mark per session")
        _check_equity(equity)
        with localcontext(Context(prec=38)):
            return equity[-1] / initial_equity - 1, (initial_equity, *equity)

    selected = candidates[0]
    training_return, _ = score(selected, training)
    for candidate in candidates[1:]:
        current_return, _ = score(candidate, training)
        if current_return > training_return:
            selected, training_return = candidate, current_return
    validation_return, equity = score(selected, validation)
    return HoldoutResult(selected, training_return, validation_return, daily_sharpe(equity))
