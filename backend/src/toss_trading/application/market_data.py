"""Atomic storage for approved synthetic daily datasets only."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from toss_trading.adapters.persistence.transactions import command_transaction

from toss_trading.adapters.persistence.models import (
    candle, data_source, dataset_version, exchange, instrument, market_session,
)
from toss_trading.domain.market.models import MarketDataset
from toss_trading.domain.market.quality import DataQualityError, validate_dataset


def store_synthetic_dataset(engine: Engine | Connection, dataset: MarketDataset) -> UUID:
    """Validate before opening a transaction; commit only a complete dataset."""
    validate_dataset(dataset)
    with command_transaction(engine) as conn:
        existing_id = conn.scalar(
            select(dataset_version.c.id).where(dataset_version.c.content_hash == dataset.content_hash)
        )
        if existing_id is not None:
            return existing_id

        source_id = conn.scalar(
            select(data_source.c.id).where(
                data_source.c.name == dataset.source_name,
                data_source.c.rights_version == dataset.rights_version,
            )
        )
        if source_id is None:
            source_id = uuid4()
            conn.execute(data_source.insert().values(
                id=source_id, kind="SYNTHETIC", name=dataset.source_name,
                rights_status=dataset.rights_status, rights_version=dataset.rights_version,
                display_allowed=dataset.display_allowed,
            ))

        exchange_row = conn.execute(
            select(exchange.c.id, exchange.c.calendar_version)
            .where(exchange.c.market == dataset.market)
        ).one_or_none()
        if exchange_row is None:
            exchange_id = uuid4()
            conn.execute(exchange.insert().values(
                id=exchange_id, market=dataset.market,
                name="Synthetic weekday calendar", time_zone="Asia/Seoul",
                calendar_version=dataset.calendar_version,
            ))
        else:
            if exchange_row.calendar_version != dataset.calendar_version:
                raise DataQualityError("CALENDAR_VERSION_CONFLICT")
            exchange_id = exchange_row.id

        for session in dataset.sessions:
            existing_session = conn.execute(
                select(market_session.c.source_id, market_session.c.opens_at,
                       market_session.c.closes_at)
                .where(market_session.c.exchange_id == exchange_id,
                       market_session.c.session_date == session.session_date,
                       market_session.c.status == session.status)
            ).one_or_none()
            if existing_session is None:
                conn.execute(market_session.insert().values(
                    id=uuid4(), exchange_id=exchange_id,
                    session_date=session.session_date, opens_at=session.opens_at,
                    closes_at=session.closes_at, status=session.status,
                    source_id=source_id,
                ))
            elif (existing_session.source_id != source_id
                  or existing_session.opens_at != session.opens_at
                  or existing_session.closes_at != session.closes_at):
                raise DataQualityError("CALENDAR_CONFLICT")

        instrument_ids = {}
        for symbol in dataset.symbols:
            instrument_id = conn.scalar(
                select(instrument.c.id).where(
                    instrument.c.market == dataset.market,
                    instrument.c.symbol == symbol,
                    instrument.c.source_id == source_id,
                )
            )
            if instrument_id is None:
                instrument_id = uuid4()
                conn.execute(instrument.insert().values(
                    id=instrument_id, market=dataset.market, symbol=symbol,
                    name=f"Synthetic {symbol}", currency=dataset.currency,
                    listed_from=dataset.sessions[0].session_date, source_id=source_id,
                ))
            instrument_ids[symbol] = instrument_id

        version_id = uuid4()
        conn.execute(dataset_version.insert().values(
            id=version_id, source_id=source_id,
            generator_version=dataset.generator_version, seed=dataset.seed,
            content_hash=dataset.content_hash,
            calendar_version=dataset.calendar_version,
            rights_snapshot={
                "mode": "synthetic", "rights_status": dataset.rights_status,
                "display_allowed": dataset.display_allowed,
                "corporate_actions_confirmed": dataset.corporate_actions_confirmed,
                "symbols": list(dataset.symbols),
            },
            created_at=datetime.now(timezone.utc),
        ))
        conn.execute(candle.insert(), [
            {
                "id": uuid4(), "dataset_version_id": version_id,
                "instrument_id": instrument_ids[bar.symbol], "interval": "1d",
                "bar_start_at": bar.bar_start_at, "bar_end_at": bar.bar_end_at,
                "available_at": bar.available_at, "open": bar.open,
                "high": bar.high, "low": bar.low, "close": bar.close,
                "volume": bar.volume, "quality_status": bar.quality_status,
            }
            for bar in dataset.candles
        ])
        return version_id
