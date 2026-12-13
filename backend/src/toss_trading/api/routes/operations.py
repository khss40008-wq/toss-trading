"""Operational views and the authenticated Paper emergency stop command."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from toss_trading.adapters.persistence.models import job, paper_account, risk_event, system_event
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.application.manual_live import lock_live_control
from toss_trading.application.paper_commands import emergency_stop_all


Limit = Annotated[int, Query(ge=1, le=200)]


def install_operations_routes(router: APIRouter, engine: Engine) -> None:
    authenticated = [Depends(require_admin)]

    def page(table, fields, limit, cursor):
        query = select(*fields)
        if cursor is not None:
            query = query.where(table.c.id > cursor)
        with engine.connect() as conn:
            rows = conn.execute(query.order_by(table.c.id).limit(limit + 1)).all()
        return {"items": [dict(row._mapping) for row in rows[:limit]],
                "next_cursor": rows[limit - 1].id if len(rows) > limit else None}

    @router.get("/system/events", dependencies=authenticated)
    def events(limit: Limit = 50, cursor: UUID | None = None):
        column = system_event.c
        return page(system_event, (column.id, column.kind, column.severity, column.subject_type,
                                   column.subject_id, column.message_code, column.occurred_at), limit, cursor)

    @router.get("/system/jobs", dependencies=authenticated)
    def jobs(limit: Limit = 50, cursor: UUID | None = None):
        column = job.c
        return page(job, (column.id, column.kind, column.status, column.attempts, column.created_at),
                    limit, cursor)

    @router.get("/risk/events", dependencies=authenticated)
    def events_risk(limit: Limit = 50, cursor: UUID | None = None):
        column = risk_event.c
        return page(risk_event, (column.id, column.account_id, column.order_id, column.policy_id,
                                 column.code, column.decision, column.occurred_at), limit, cursor)

    @router.get("/system/status", dependencies=authenticated)
    def status():
        with engine.connect() as conn:
            rows = conn.execute(select(paper_account.c.mode, paper_account.c.status,
                                       paper_account.c.recovery_state, func.count()).group_by(
                                           paper_account.c.mode, paper_account.c.status,
                                           paper_account.c.recovery_state)).all()
        return {"mode": "synthetic", "accounts": [
            {"status": state, "recovery_state": recovery, "count": count}
            for mode, state, recovery, count in rows if mode == "SYNTHETIC"],
            "toss_paper_accounts": [{"status": state, "recovery_state": recovery, "count": count}
                                    for mode, state, recovery, count in rows if mode == "TOSS_PAPER"]}

    @router.post("/paper/stop-all")
    def stop_all(key: CommandKey, admin: Annotated[tuple, Depends(require_admin_mutation)]):
        try:
            with engine.begin() as conn:
                if not lock_live_control(conn):
                    raise HTTPException(409, "LIVE_MANUAL_BUSY")
                def mutate():
                    count = emergency_stop_all(conn, reason_code="ADMIN_STOP")
                    return None, {"confirmed": True, "stopped_accounts": count}
                return idempotent_command(conn, operation="PAPER_STOP_ALL", username=admin[1],
                                          key=key, body={}, mutate=mutate)
        except SQLAlchemyError:
            raise HTTPException(503, "stop confirmation unavailable") from None
