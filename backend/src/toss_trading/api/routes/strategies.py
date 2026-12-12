"""Built-in strategy definitions and immutable user parameter versions."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import strategy_definition, strategy_version
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.domain.strategy.moving_average import create_reference_version


class StrategyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    display_name: str = Field(min_length=1, max_length=128)


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    short_window: int = Field(ge=1, le=249)
    long_window: int = Field(ge=2, le=250)


def install_strategy_routes(router: APIRouter, engine: Engine) -> None:
    limit_type = Annotated[int, Query(ge=1, le=200)]

    @router.get("/strategies", dependencies=[Depends(require_admin)])
    def strategies(limit: limit_type = 50, cursor: UUID | None = None):
        query = select(strategy_definition)
        if cursor is not None:
            query = query.where(strategy_definition.c.id > cursor)
        with engine.connect() as conn:
            rows = conn.execute(query.order_by(strategy_definition.c.id).limit(limit + 1)).all()
        return {"items": [dict(row._mapping) for row in rows[:limit]],
                "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None}

    @router.post("/strategies", status_code=201)
    def create_strategy(body: StrategyInput, key: CommandKey,
                        admin: Annotated[tuple, Depends(require_admin_mutation)]):
        values = body.model_dump()
        with engine.begin() as conn:
            def mutate():
                strategy_id = conn.scalar(insert(strategy_definition).values(
                    id=uuid4(), kind="REFERENCE", status="ACTIVE", **values
                ).on_conflict_do_nothing(index_elements=[strategy_definition.c.slug])
                    .returning(strategy_definition.c.id))
                if strategy_id is None:
                    raise HTTPException(409, "strategy slug already exists")
                return strategy_id, {"id": str(strategy_id), **values}

            return idempotent_command(conn, operation="STRATEGY_CREATE", username=admin[1],
                                      key=key, body=values, mutate=mutate)

    @router.get("/strategies/{strategy_id}/versions", dependencies=[Depends(require_admin)])
    def versions(strategy_id: UUID, limit: limit_type = 50, cursor: int = Query(0, ge=0)):
        with engine.connect() as conn:
            if conn.scalar(select(strategy_definition.c.id).where(
                    strategy_definition.c.id == strategy_id)) is None:
                raise HTTPException(404, "strategy not found")
            rows = conn.execute(select(strategy_version).where(
                strategy_version.c.strategy_id == strategy_id, strategy_version.c.version > cursor
            ).order_by(strategy_version.c.version).limit(limit + 1)).all()
        return {"items": [dict(row._mapping) for row in rows[:limit]],
                "next_cursor": rows[limit - 1].version if len(rows) > limit else None}

    @router.post("/strategies/{strategy_id}/versions", status_code=201)
    def create_version(strategy_id: UUID, body: VersionInput, key: CommandKey,
                       admin: Annotated[tuple, Depends(require_admin_mutation)]):
        if body.short_window >= body.long_window:
            raise HTTPException(422, "short window must be less than long window")
        values = body.model_dump()
        with engine.begin() as conn:
            def mutate():
                strategy = conn.execute(select(strategy_definition).where(
                    strategy_definition.c.id == strategy_id).with_for_update()).one_or_none()
                if strategy is None:
                    raise HTTPException(404, "strategy not found")
                if strategy.kind != "REFERENCE" or strategy.status != "ACTIVE":
                    raise HTTPException(409, "strategy is inactive or unsupported")
                previous = conn.scalar(select(func.max(strategy_version.c.version)).where(
                    strategy_version.c.strategy_id == strategy_id))
                version = create_reference_version(strategy_id=strategy_id,
                                                   version=(previous or 0) + 1, **values)
                version_id = uuid4()
                conn.execute(strategy_version.insert().values(
                    id=version_id, strategy_id=strategy_id, version=version.version,
                    implementation_id=version.implementation_id, code_hash=version.code_hash,
                    parameters_json=values, schema_version=version.schema_version,
                    market=version.market, interval=version.interval,
                    created_at=datetime.now(timezone.utc)))
                return version_id, {"id": str(version_id), "version": version.version,
                                    "fingerprint": version.fingerprint, "parameters": values}

            return idempotent_command(conn, operation=f"STRATEGY_VERSION:{strategy_id}",
                                      username=admin[1], key=key, body=values, mutate=mutate)
