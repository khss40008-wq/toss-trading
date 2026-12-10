"""Deterministic synthetic daily candles and fail-closed quality checks."""

import socket
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext

import pytest

from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.domain.market.quality import DataQualityError, validate_dataset
from toss_trading.domain.market.quality import dataset_hash


@pytest.fixture
def dataset():
    return SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3,
        symbols=("SYN001", "SYN002"),
    )


def test_seeded_dataset_is_reproducible_and_explicitly_synthetic(dataset):
    provider = SyntheticMarketDataProvider()
    same = provider.generate(seed=17, start=date(2026, 1, 5), sessions=3,
                             symbols=("SYN001", "SYN002"))
    other = provider.generate(seed=18, start=date(2026, 1, 5), sessions=3,
                              symbols=("SYN001", "SYN002"))
    assert dataset == same
    assert dataset.content_hash == same.content_hash
    assert dataset.content_hash == "9a058f8ad024b8cfa889c69634a3223471e3a18a9b128a65603bc33a26fa6439"
    assert dataset.content_hash != other.content_hash
    assert dataset.source_kind == "SYNTHETIC"
    assert dataset.rights_status == "SYNTHETIC_ONLY"
    assert dataset.calendar_version == "synthetic-weekdays-v1"
    assert len(dataset.candles) == 6
    assert all(bar.bar_end_at < bar.available_at for bar in dataset.candles)
    assert all(bar.bar_start_at.tzinfo is not None for bar in dataset.candles)
    validate_dataset(dataset)
    with localcontext() as decimal_context:
        decimal_context.prec = 6
        assert dataset_hash(dataset) == dataset.content_hash


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        (lambda d: replace(d, candles=d.candles[:-1]), "MISSING_BAR"),
        (lambda d: replace(d, candles=d.candles + (d.candles[-1],)), "DUPLICATE_BAR"),
        (lambda d: replace(d, candles=tuple(reversed(d.candles))), "OUT_OF_ORDER"),
        (lambda d: replace(d, rights_status="UNCONFIRMED"), "RIGHTS_UNCONFIRMED"),
        (lambda d: replace(d, corporate_actions_confirmed=False), "CORPORATE_ACTION_UNCONFIRMED"),
        (lambda d: replace(d, candles=(replace(d.candles[0], close=Decimal("-1")),) + d.candles[1:]), "INVALID_BAR"),
        (lambda d: replace(d, candles=(replace(d.candles[0], available_at=d.candles[0].bar_end_at - timedelta(seconds=1)),) + d.candles[1:]), "FUTURE_LEAK"),
        (lambda d: replace(d, content_hash="0" * 64), "HASH_MISMATCH"),
    ],
)
def test_bad_data_is_rejected_before_strategy_input(dataset, change, expected_code):
    with pytest.raises(DataQualityError) as error:
        validate_dataset(change(dataset))
    assert error.value.code == expected_code


def test_provider_needs_no_network(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("network use is forbidden")

    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "socket", denied)
    result = SyntheticMarketDataProvider().generate(
        seed=7, start=date(2026, 1, 5), sessions=2, symbols=("SYN001",),
    )
    assert len(result.candles) == 2


def test_large_decimal_candle_hash_ignores_decimal_context(dataset):
    first = dataset.candles[0]
    large = Decimal("123456789.123456789")
    changed = replace(dataset, candles=(replace(first, open=large, high=large,
                                                 low=large, close=large),) + dataset.candles[1:])
    baseline = dataset_hash(changed)
    with localcontext() as decimal_context:
        decimal_context.prec = 6
        assert dataset_hash(changed) == baseline
