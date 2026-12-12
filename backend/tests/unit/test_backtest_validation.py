from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest

from toss_trading.domain.backtest.validation import daily_sharpe, evaluate_holdout


@dataclass(frozen=True)
class Candidate:
    name: str


def test_holdout_is_only_replayed_by_candidate_selected_on_training():
    days = tuple(date(2026, 1, 5) + timedelta(days=index) for index in (0, 1, 2, 3, 4, 7))
    calls = []

    def replay(candidate, sessions, initial_equity):
        assert initial_equity == Decimal("1")
        calls.append((candidate.name, sessions))
        return (Decimal("1"), Decimal("1.1"), Decimal("1.2") if candidate.name == "A" else Decimal("1.15"))

    result = evaluate_holdout((Candidate("B"), Candidate("A")), days, train_count=3,
                              initial_equity=Decimal("1"), replay=replay)
    assert result.selected == Candidate("A")
    assert calls == [("B", days[:3]), ("A", days[:3]), ("A", days[3:])]
    assert result.training_return == Decimal("0.2")
    assert result.validation_return == Decimal("0.2")


def test_non_chronological_or_short_splits_are_rejected_without_running_candidates():
    with pytest.raises(ValueError):
        evaluate_holdout(("A",), (date(2026, 1, 8), date(2026, 1, 7)),
                         train_count=1, initial_equity=Decimal("1"),
                         replay=lambda *_: pytest.fail("ran invalid sample"))


def test_daily_sharpe_uses_sample_std_and_has_undefined_cases():
    # Returns 1/10, 0, -1/10. Mean is zero and sample std is 1/10.
    assert daily_sharpe((Decimal("100"), Decimal("110"), Decimal("110"), Decimal("99"))) == 0
    assert daily_sharpe((Decimal("100"), Decimal("101"), Decimal("102.01"))) is None
    assert daily_sharpe((Decimal("100"),)) is None
    with pytest.raises(ValueError):
        daily_sharpe((Decimal("100"), Decimal("NaN"), Decimal("100")))


def test_holdout_includes_pnl_from_initial_equity_to_first_close():
    days = tuple(date(2026, 1, 5) + timedelta(days=index) for index in (0, 1, 2, 3, 4, 7))
    result = evaluate_holdout(("A",), days, train_count=3, initial_equity=Decimal("100"),
                              replay=lambda *_: (Decimal("90"),) * 3)
    assert result.validation_return == Decimal("-0.1")
    assert result.validation_sharpe is not None and result.validation_sharpe < 0


def test_holdout_accepts_terminal_total_loss():
    days = tuple(date(2026, 1, 5) + timedelta(days=index) for index in (0, 1, 2, 3, 4, 7))
    result = evaluate_holdout(("A",), days, train_count=3, initial_equity=Decimal("100"),
                              replay=lambda *_: (Decimal("100"), Decimal("100"), Decimal("0")))
    assert result.validation_return == Decimal("-1")
