"""Only validated synthetic candles may enter the MVP database."""

from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select

from toss_trading.adapters.persistence.models import candle, data_source, dataset_version, exchange, instrument, market_session
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.domain.market.quality import DataQualityError
from uuid import uuid4


def _dataset():
    return SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3,
        symbols=("SYN001", "SYN002"),
    )


def test_validated_dataset_is_stored_once(migrated_schema):
    engine, _ = migrated_schema
    dataset = _dataset()
    first_id = store_synthetic_dataset(engine, dataset)
    assert store_synthetic_dataset(engine, dataset) == first_id
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(data_source)) == 1
        assert conn.scalar(select(func.count()).select_from(dataset_version)) == 1
        assert conn.scalar(select(func.count()).select_from(instrument)) == 2
        assert conn.scalar(select(func.count()).select_from(market_session)) == 3
        assert conn.scalar(select(func.count()).select_from(candle)) == 6
        stored = conn.execute(select(dataset_version.c.content_hash, dataset_version.c.rights_snapshot)).one()
        assert stored.content_hash == dataset.content_hash
        assert stored.rights_snapshot["mode"] == "synthetic"
        assert all(row.available_at > row.bar_end_at for row in conn.execute(select(candle.c.available_at, candle.c.bar_end_at)))


def test_invalid_rights_never_write_any_rows(migrated_schema):
    engine, _ = migrated_schema
    dataset = replace(_dataset(), rights_status="UNCONFIRMED")
    with pytest.raises(DataQualityError):
        store_synthetic_dataset(engine, dataset)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(data_source)) == 0
        assert conn.scalar(select(func.count()).select_from(dataset_version)) == 0


def test_calendar_conflict_rolls_back_partial_ingestion(migrated_schema):
    engine, _ = migrated_schema
    with engine.begin() as conn:
        conn.execute(exchange.insert().values(
            id=uuid4(), market="KRX", name="Existing", time_zone="Asia/Seoul",
            calendar_version="different-v1",
        ))
    with pytest.raises(DataQualityError) as error:
        store_synthetic_dataset(engine, _dataset())
    assert error.value.code == "CALENDAR_VERSION_CONFLICT"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(data_source)) == 0
        assert conn.scalar(select(func.count()).select_from(dataset_version)) == 0


def test_new_seed_reuses_calendar_and_instruments(migrated_schema):
    engine, _ = migrated_schema
    first = _dataset()
    second = SyntheticMarketDataProvider().generate(
        seed=18, start=date(2026, 1, 5), sessions=3,
        symbols=("SYN001", "SYN002"),
    )
    assert store_synthetic_dataset(engine, first) != store_synthetic_dataset(engine, second)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(dataset_version)) == 2
        assert conn.scalar(select(func.count()).select_from(instrument)) == 2
        assert conn.scalar(select(func.count()).select_from(market_session)) == 3
        assert conn.scalar(select(func.count()).select_from(candle)) == 12
