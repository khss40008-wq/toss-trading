"""Submit and read synthetic backtest jobs and their verified results."""

from datetime import datetime, timezone
from decimal import Decimal
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import (
    backtest_result, backtest_run, backtest_trade, data_source, dataset_version, job,
)
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.api.routes.market import _dataset_allowed
from toss_trading.domain.backtest.comparison import ComparableRun, ComparisonError, compare_runs
from toss_trading.domain.decimal_utils import canonical_decimal


PositiveCash = Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=8)]
CostRate = Annotated[Decimal, Field(ge=0, lt=10000, max_digits=12, decimal_places=8)]


class BacktestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy_version_id: UUID
    dataset_version_id: UUID
    instrument_id: UUID
    seed: int = Field(ge=0, lt=2**31, strict=True)
    initial_cash: PositiveCash
    fee_bps: CostRate
    sell_tax_bps: CostRate
    slippage_bps: CostRate


class CompareInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left_id: UUID
    right_id: UUID


def _completed_result(conn, job_id: UUID):
    row = conn.execute(select(job).where(job.c.id == job_id, job.c.kind == "BACKTEST")).one_or_none()
    if row is None:
        raise HTTPException(404, "backtest not found")
    if row.status != "COMPLETED":
        raise HTTPException(409, "backtest has no completed result")
    result = conn.execute(select(
        backtest_run.c.id, backtest_run.c.config_json, backtest_run.c.engine_version,
        backtest_result.c.summary_json, backtest_result.c.calculation_version,
    ).join(backtest_result, backtest_run.c.id == backtest_result.c.run_id)
        .join(dataset_version, backtest_run.c.dataset_version_id == dataset_version.c.id)
        .join(data_source, dataset_version.c.source_id == data_source.c.id)
        .where(backtest_run.c.id == UUID(row.payload_json["result_id"]),
               *_dataset_allowed())).one_or_none()
    if result is None:
        raise HTTPException(423, "backtest data rights are unavailable")
    return result


def _comparable(job_id, result):
    config = result.config_json
    return ComparableRun(
        str(job_id), config["dataset_hash"], config["currency"],
        datetime.fromisoformat(config["start_at"]), datetime.fromisoformat(config["end_at"]),
        json.dumps(config["cost_model"], sort_keys=True), Decimal(config["initial_cash"]),
        Decimal(result.summary_json["metrics"]["total_return"]), result.engine_version,
        result.calculation_version, config["symbol"], config["instrument_id"],
    )


def install_backtest_routes(router: APIRouter, engine: Engine) -> None:
    authenticated = [Depends(require_admin)]

    @router.post("/backtests", status_code=202)
    def enqueue(body: BacktestInput, key: CommandKey,
                admin: Annotated[tuple, Depends(require_admin_mutation)]):
        payload = body.model_dump(mode="json")
        for name in ("initial_cash", "fee_bps", "sell_tax_bps", "slippage_bps"):
            payload[name] = canonical_decimal(getattr(body, name))
        with engine.begin() as conn:
            def mutate():
                job_id = uuid4()
                conn.execute(job.insert().values(
                    id=job_id, kind="BACKTEST", idempotency_key=f"backtest:{job_id}",
                    status="PENDING", payload_json=payload, attempts=0,
                    created_at=datetime.now(timezone.utc)))
                return job_id, {"id": str(job_id), "status": "PENDING", "data_mode": "synthetic"}
            return idempotent_command(conn, operation="BACKTEST_CREATE", username=admin[1],
                                      key=key, body=payload, mutate=mutate)

    @router.get("/backtests/{job_id}", dependencies=authenticated)
    def detail(job_id: UUID):
        with engine.connect() as conn:
            row = conn.execute(select(job).where(job.c.id == job_id,
                                                job.c.kind == "BACKTEST")).one_or_none()
            if row is None:
                raise HTTPException(404, "backtest not found")
            response = {"id": job_id, "status": row.status, "data_mode": "synthetic",
                        "failure_code": row.payload_json.get("failure_code")}
            if row.status == "COMPLETED":
                result = _completed_result(conn, job_id)
                response.update(config=result.config_json, summary=result.summary_json,
                                calculation_version=result.calculation_version)
            return response

    @router.get("/backtests/{job_id}/trades", dependencies=authenticated)
    def trades(job_id: UUID, limit: Annotated[int, Query(ge=1, le=200)] = 50,
               cursor: int = Query(0, ge=0)):
        with engine.connect() as conn:
            result = _completed_result(conn, job_id)
            rows = conn.execute(select(backtest_trade).where(
                backtest_trade.c.run_id == result.id, backtest_trade.c.sequence > cursor
            ).order_by(backtest_trade.c.sequence).limit(limit + 1)).all()
        items = [{name: canonical_decimal(value) if isinstance(value, Decimal) else value
                  for name, value in row._mapping.items()} for row in rows[:limit]]
        return {"items": items, "next_cursor": rows[limit - 1].sequence if len(rows) > limit else None,
                "data_mode": "synthetic"}

    @router.post("/backtests/compare", dependencies=authenticated)
    def compare(body: CompareInput):
        with engine.connect() as conn:
            left = _comparable(body.left_id, _completed_result(conn, body.left_id))
            right = _comparable(body.right_id, _completed_result(conn, body.right_id))
        try:
            result = compare_runs(left, right)
        except ComparisonError:
            raise HTTPException(409, "backtest conditions differ") from None
        return {"left_id": result.left_id, "right_id": result.right_id,
                "return_difference": canonical_decimal(result.return_difference)}
