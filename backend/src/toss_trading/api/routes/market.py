"""Authenticated, bounded reads of synthetic market records."""

from datetime import date, datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import candle, data_source, dataset_version, instrument
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.domain.decimal_utils import canonical_decimal


Limit = Annotated[int, Query(ge=1, le=200)]


class SyntheticDatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    seed: int = Field(ge=0, lt=2**31, strict=True)
    sessions: int = Field(ge=1, le=500, strict=True)
    symbols: list[Annotated[str, Field(pattern=r"^SYN[A-Za-z0-9_-]+$", max_length=32)]] = Field(
        min_length=1, max_length=8)


def _source_allowed():
    return (
        data_source.c.kind == "SYNTHETIC",
        data_source.c.rights_status == "SYNTHETIC_ONLY",
        data_source.c.display_allowed.is_(True),
        or_(data_source.c.valid_until.is_(None),
            data_source.c.valid_until >= func.clock_timestamp()),
    )


def _utc(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat()


def _dataset_allowed():
    rights = dataset_version.c.rights_snapshot
    return (*_source_allowed(), rights["mode"].as_string() == "synthetic",
            rights["rights_status"].as_string() == "SYNTHETIC_ONLY",
            rights["display_allowed"].as_boolean().is_(True),
            rights["corporate_actions_confirmed"].as_boolean().is_(True))


def install_market_routes(router: APIRouter, engine: Engine) -> None:
    authenticated = [Depends(require_admin)]

    @router.post("/datasets", status_code=201)
    def create_dataset(body: SyntheticDatasetInput, key: CommandKey,
                       admin: Annotated[tuple, Depends(require_admin_mutation)]):
        with engine.begin() as conn:
            def mutate():
                conn.execute(select(func.pg_advisory_xact_lock(
                    0x54535344, func.hashtext(func.current_schema()))))
                try:
                    dataset = SyntheticMarketDataProvider().generate(
                        start=body.start, seed=body.seed, sessions=body.sessions,
                        symbols=tuple(body.symbols))
                    dataset_id = store_synthetic_dataset(conn, dataset)
                except (ValueError, OverflowError):
                    raise HTTPException(422, "invalid synthetic dataset input") from None
                return dataset_id, {"id": str(dataset_id), "content_hash": dataset.content_hash,
                                    "data_mode": "synthetic"}
            return idempotent_command(conn, operation="DATASET_CREATE", username=admin[1],
                                      key=key, body=body.model_dump(mode="json"), mutate=mutate)

    @router.get("/datasets", dependencies=authenticated)
    def datasets(limit: Limit = 50, cursor: UUID | None = None):
        query = select(dataset_version.c.id, dataset_version.c.source_id, dataset_version.c.seed,
                       dataset_version.c.content_hash, dataset_version.c.rights_snapshot["symbols"].label("symbols"),
                       ).join(data_source).where(*_dataset_allowed())
        if cursor is not None:
            query = query.where(dataset_version.c.id > cursor)
        with engine.connect() as conn:
            rows = conn.execute(query.order_by(dataset_version.c.id).limit(limit + 1)).all()
        return {"items": [{**row._mapping, "data_mode": "synthetic"} for row in rows[:limit]],
                "next_cursor": rows[limit - 1].id if len(rows) > limit else None}

    @router.get("/market/instruments", dependencies=authenticated)
    def instruments(limit: Limit = 50, cursor: UUID | None = None):
        statement = select(instrument.c.id, instrument.c.symbol, instrument.c.name,
                           instrument.c.currency, instrument.c.market, instrument.c.source_id,
                           data_source.c.rights_status).join(data_source).where(*_source_allowed())
        if cursor is not None:
            statement = statement.where(instrument.c.id > cursor)
        with engine.connect() as conn:
            rows = conn.execute(statement.order_by(instrument.c.id).limit(limit + 1)).all()
        return {
            "items": [{**row._mapping, "data_mode": "synthetic"} for row in rows[:limit]],
            "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None,
        }

    @router.get("/market/candles", dependencies=authenticated)
    def candles(dataset_version_id: UUID, instrument_id: UUID, limit: Limit = 50,
                cursor: datetime | None = None, interval: str = "1d"):
        if interval != "1d" or (cursor is not None and cursor.utcoffset() is None):
            raise HTTPException(422, "invalid interval or cursor")
        statement = select(candle, dataset_version.c.source_id, data_source.c.rights_status
                           ).select_from(candle).join(dataset_version).join(data_source).join(
            instrument, candle.c.instrument_id == instrument.c.id
        ).where(*_dataset_allowed(), candle.c.dataset_version_id == dataset_version_id,
                candle.c.instrument_id == instrument_id, candle.c.interval == "1d",
                instrument.c.source_id == dataset_version.c.source_id)
        if cursor is not None:
            statement = statement.where(candle.c.bar_start_at > cursor)
        with engine.connect() as conn:
            rows = conn.execute(statement.order_by(candle.c.bar_start_at).limit(limit + 1)).all()
        items = []
        for row in rows[:limit]:
            amounts = {name: canonical_decimal(getattr(row, name))
                       for name in ("open", "high", "low", "close", "volume")}
            items.append({**amounts, "dataset_version_id": row.dataset_version_id,
                          "instrument_id": row.instrument_id, "source_id": row.source_id,
                          "as_of": _utc(row.bar_end_at), "collected_at": _utc(row.available_at),
                          "bar_start_at": _utc(row.bar_start_at), "interval": row.interval,
                          "quality_status": row.quality_status, "rights_status": row.rights_status,
                          "data_mode": "synthetic"})
        return {"items": items, "next_cursor": _utc(rows[limit - 1].bar_start_at) if len(rows) > limit else None}

    @router.get("/datasets/{dataset_id}", dependencies=authenticated)
    def dataset(dataset_id: UUID):
        with engine.connect() as conn:
            row = conn.execute(select(dataset_version.c.id, dataset_version.c.source_id,
                                      dataset_version.c.seed, dataset_version.c.content_hash,
                                      dataset_version.c.generator_version,
                                      dataset_version.c.calendar_version, data_source.c.rights_status
                                      ).join(data_source).where(
                dataset_version.c.id == dataset_id, *_dataset_allowed())).one_or_none()
        if row is None:
            raise HTTPException(404, "dataset not found")
        return {**row._mapping, "data_mode": "synthetic"}
