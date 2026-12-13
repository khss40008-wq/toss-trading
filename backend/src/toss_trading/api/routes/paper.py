"""Paper account, policy and execution commands for the local administrator."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import (
    account_ledger, instrument, paper_account, paper_order, position, risk_policy, strategy_definition,
    strategy_run, system_event,
)
from toss_trading.adapters.persistence.paper_repository import (
    LedgerInvariantError, PaperCommandBlocked, _replay_account, cancel_paper_order,
)
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.api.routes.backtests import PositiveCash
from toss_trading.application.backtest_jobs import load_inputs
from toss_trading.application.paper_commands import RiskBlocked, _policy, lock_paper_control
from toss_trading.domain.decimal_utils import canonical_decimal


Limit = Annotated[int, Query(ge=1, le=200)]
Admin = Annotated[tuple, Depends(require_admin_mutation)]
PAPER_MODE = "paper_from_synthetic"
TOSS_MODE = "paper_from_toss"
AccountMode = Literal["SYNTHETIC", "TOSS_PAPER"]


class AccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy_id: UUID
    initial_cash: PositiveCash
    mode: AccountMode = "SYNTHETIC"


class PolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    allowed_symbols: list[Annotated[str, Field(max_length=32)]] = Field(min_length=1, max_length=32)
    max_order_amount: PositiveCash
    max_position_amount: PositiveCash
    max_positions: int = Field(ge=1, le=32, strict=True)
    stale_data_limit: int = Field(ge=1, le=86400, strict=True)


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    strategy_version_id: UUID
    dataset_version_id: UUID
    instrument_id: UUID
    policy_id: UUID


def _record(row):
    return {key: canonical_decimal(value) if isinstance(value, Decimal) else value
            for key, value in row._mapping.items()}


def _account(conn, account_id, *, lock=False):
    query = select(paper_account).where(paper_account.c.id == account_id)
    row = conn.execute(query.with_for_update() if lock else query).one_or_none()
    if row is None:
        raise HTTPException(404, "Paper account not found")
    return row


def _page(conn, statement, key, cursor, limit, *, data_mode=PAPER_MODE):
    if cursor is not None:
        statement = statement.where(key > cursor)
    rows = conn.execute(statement.order_by(key).limit(limit + 1)).all()
    return {"items": [_record(row) for row in rows[:limit]], "data_mode": data_mode,
            "next_cursor": rows[limit - 1]._mapping[key] if len(rows) > limit else None}


def _data_mode(mode: AccountMode):
    return TOSS_MODE if mode == "TOSS_PAPER" else PAPER_MODE


def install_paper_routes(router: APIRouter, engine: Engine) -> None:
    reads = [Depends(require_admin)]

    def command(operation, admin, key, body, mutate):
        with engine.begin() as conn:
            return idempotent_command(conn, operation=operation, username=admin[1], key=key,
                                      body=body, mutate=lambda: mutate(conn))

    @router.post("/paper/accounts", status_code=201)
    def create_account(body: AccountInput, key: CommandKey, admin: Admin):
        def mutate(conn):
            lock_paper_control(conn)
            if conn.scalar(select(strategy_definition.c.id).where(
                    strategy_definition.c.id == body.strategy_id)) is None:
                raise HTTPException(404, "strategy not found")
            stopped = conn.scalar(select(system_event.c.id).where(
                system_event.c.message_code == "PAPER_STOP_ALL").limit(1))
            account_id = uuid4()
            state = "EMERGENCY_STOP" if stopped is not None else "READY"
            conn.execute(paper_account.insert().values(
                id=account_id, strategy_id=body.strategy_id, currency="KRW",
                initial_cash=body.initial_cash, status=state, recovery_state="OK",
                created_at=datetime.now(timezone.utc), mode=body.mode))
            return account_id, {"id": str(account_id), "status": state, "data_mode": _data_mode(body.mode)}
        payload = body.model_dump(mode="json")
        if body.mode == "SYNTHETIC":
            payload.pop("mode")
        return command("PAPER_ACCOUNT_CREATE", admin, key, payload, mutate)

    @router.get("/paper/accounts", dependencies=reads)
    def accounts(limit: Limit = 50, cursor: UUID | None = None, mode: AccountMode = "SYNTHETIC"):
        with engine.connect() as conn:
            return _page(conn, select(paper_account).where(paper_account.c.mode == mode),
                         paper_account.c.id, cursor, limit, data_mode=_data_mode(mode))

    @router.get("/paper/accounts/{account_id}", dependencies=reads)
    def account_detail(account_id: UUID):
        with engine.begin() as conn:
            account = _account(conn, account_id, lock=True)
            try:
                snapshot = _replay_account(conn, account)
            except LedgerInvariantError:
                raise HTTPException(423, "Paper ledger requires recovery") from None
            return {**_record(account), "data_mode": _data_mode(account.mode),
                    "cash": canonical_decimal(snapshot.cash),
                    "reserved_cash": canonical_decimal(snapshot.reserved_cash)}

    @router.get("/paper/accounts/{account_id}/ledger", dependencies=reads)
    def ledger(account_id: UUID, limit: Limit = 50, cursor: UUID | None = None):
        with engine.connect() as conn:
            account = _account(conn, account_id)
            return _page(conn, select(account_ledger).where(account_ledger.c.account_id == account_id),
                         account_ledger.c.id, cursor, limit, data_mode=_data_mode(account.mode))

    @router.get("/paper/accounts/{account_id}/positions", dependencies=reads)
    def positions(account_id: UUID, limit: Limit = 50, cursor: UUID | None = None):
        with engine.connect() as conn:
            account = _account(conn, account_id)
            query = select(position)
            if account.mode == "TOSS_PAPER":
                query = query.add_columns(instrument.c.symbol).join(instrument)
            return _page(conn, query.where(position.c.account_id == account_id),
                         position.c.instrument_id, cursor, limit, data_mode=_data_mode(account.mode))

    @router.get("/risk/policies", dependencies=reads)
    def policies(account_id: UUID, limit: Limit = 50, cursor: UUID | None = None):
        with engine.connect() as conn:
            account = _account(conn, account_id)
            return _page(conn, select(risk_policy).where(risk_policy.c.account_id == account_id),
                         risk_policy.c.id, cursor, limit, data_mode=_data_mode(account.mode))

    @router.post("/risk/policies", status_code=201)
    def create_policy(body: PolicyInput, key: CommandKey, admin: Admin):
        if len(set(body.allowed_symbols)) != len(body.allowed_symbols):
            raise HTTPException(422, "duplicate symbol in policy")

        def mutate(conn):
            account = _account(conn, body.account_id, lock=True)
            pattern = r"[A-Z0-9]{6}" if account.mode == "TOSS_PAPER" else r"SYN[A-Za-z0-9_-]+"
            if any(re.fullmatch(pattern, symbol) is None for symbol in body.allowed_symbols):
                raise HTTPException(422, "invalid symbol for Paper account mode")
            previous = conn.scalar(select(func.max(risk_policy.c.version)).where(
                risk_policy.c.account_id == body.account_id))
            policy_id = uuid4()
            conn.execute(risk_policy.insert().values(
                id=policy_id, account_id=body.account_id, version=(previous or 0) + 1,
                allowed_symbols_json=body.allowed_symbols, max_order_amount=body.max_order_amount,
                max_position_amount=body.max_position_amount, max_positions=body.max_positions,
                stale_data_limit=body.stale_data_limit, enabled_at=datetime.now(timezone.utc)))
            return policy_id, {"id": str(policy_id), "version": (previous or 0) + 1}
        return command("RISK_POLICY_CREATE", admin, key, body.model_dump(mode="json"), mutate)

    @router.post("/paper/runs", status_code=201)
    def start(body: RunInput, key: CommandKey, admin: Admin):
        def mutate(conn):
            lock_paper_control(conn)
            account = _account(conn, body.account_id, lock=True)
            if account.mode != "SYNTHETIC":
                raise HTTPException(423, "synthetic runs require a synthetic Paper account")
            if account.status != "READY":
                raise HTTPException(423, "Paper account is stopped")
            now = datetime.now(timezone.utc)
            try:
                version, _, bars = load_inputs(conn, body.strategy_version_id,
                                               body.dataset_version_id, body.instrument_id)
                policy = _policy(conn, account.id, now, body.policy_id)
                _replay_account(conn, account)
            except (RiskBlocked, ValueError):
                raise HTTPException(423, "Paper input or ledger failed verification") from None
            if (policy is None or version.strategy_id != account.strategy_id
                    or bars[0].symbol not in policy.allowed_symbols):
                raise HTTPException(423, "strategy or risk policy is unavailable")
            active = conn.execute(select(strategy_run).where(
                strategy_run.c.account_id == account.id,
                strategy_run.c.state.in_(("RUNNING", "PAUSED", "PAUSED_RECOVERY"))
            ).with_for_update()).one_or_none()
            if active is not None and active.state == "RUNNING":
                raise HTTPException(409, "Paper account already has an active run")
            if conn.scalar(select(paper_order.c.id).where(
                    paper_order.c.account_id == account.id,
                    paper_order.c.status.in_(("OPEN", "PARTIALLY_FILLED"))).limit(1)) is not None:
                raise HTTPException(423, "close previous open orders before starting another run")
            prior_evaluation = conn.scalar(select(func.max(strategy_run.c.last_evaluated_at)).where(
                strategy_run.c.account_id == account.id))
            prior_event = conn.scalar(select(func.max(account_ledger.c.occurred_at)).where(
                account_ledger.c.account_id == account.id))
            since = max((at for at in (prior_evaluation, prior_event) if at is not None), default=None)
            if since is not None and bars[-1].available_at <= since:
                raise HTTPException(423, "dataset has no new Paper sessions")
            if active is not None:
                conn.execute(strategy_run.update().where(strategy_run.c.id == active.id)
                             .values(state="STOPPED", stopped_at=now))
            conn.execute(paper_account.update().where(paper_account.c.id == account.id)
                         .values(recovery_state="OK"))
            run_id = uuid4()
            conn.execute(strategy_run.insert().values(
                id=run_id, strategy_version_id=body.strategy_version_id, account_id=account.id,
                dataset_version_id=body.dataset_version_id, state="RUNNING", started_at=now,
                last_evaluated_at=since,
                checkpoint_json={"instrument_id": str(body.instrument_id), "policy_id": str(body.policy_id)}))
            return run_id, {"id": str(run_id), "state": "RUNNING", "data_mode": PAPER_MODE}
        return command("PAPER_RUN_START", admin, key, body.model_dump(mode="json"), mutate)

    @router.get("/paper/runs", dependencies=reads)
    def runs(limit: Limit = 50, cursor: UUID | None = None):
        columns = (strategy_run.c.id, strategy_run.c.account_id, strategy_run.c.state,
                   strategy_run.c.started_at, strategy_run.c.last_evaluated_at)
        with engine.connect() as conn:
            return _page(conn, select(*columns), strategy_run.c.id, cursor, limit)

    def transition(run_id, key, admin, state):
        def mutate(conn):
            account_id = conn.scalar(select(strategy_run.c.account_id).where(strategy_run.c.id == run_id))
            if account_id is None:
                raise HTTPException(404, "Paper run not found")
            _account(conn, account_id, lock=True)
            current = conn.scalar(select(strategy_run.c.state).where(
                strategy_run.c.id == run_id).with_for_update())
            if current not in {"RUNNING", "PAUSED", "PAUSED_RECOVERY", state}:
                raise HTTPException(409, "Paper run cannot change state")
            if current != state:
                values = {"state": state}
                if state == "STOPPED":
                    values["stopped_at"] = datetime.now(timezone.utc)
                conn.execute(strategy_run.update().where(strategy_run.c.id == run_id).values(**values))
            return run_id, {"id": str(run_id), "state": state}
        return command(f"PAPER_RUN_{state}:{run_id}", admin, key, {}, mutate)

    @router.post("/paper/runs/{run_id}/pause")
    def pause(run_id: UUID, key: CommandKey, admin: Admin):
        return transition(run_id, key, admin, "PAUSED")

    @router.post("/paper/runs/{run_id}/stop")
    def stop(run_id: UUID, key: CommandKey, admin: Admin):
        return transition(run_id, key, admin, "STOPPED")

    @router.get("/paper/orders", dependencies=reads)
    def orders(limit: Limit = 50, cursor: UUID | None = None, mode: AccountMode = "SYNTHETIC",
               account_id: UUID | None = None):
        query = select(paper_order).join(paper_account).where(paper_account.c.mode == mode)
        if mode == "TOSS_PAPER":
            query = query.add_columns(instrument.c.symbol).join(instrument, instrument.c.id == paper_order.c.instrument_id)
        if account_id is not None:
            query = query.where(paper_order.c.account_id == account_id)
        with engine.connect() as conn:
            return _page(conn, query, paper_order.c.id, cursor, limit, data_mode=_data_mode(mode))

    @router.get("/paper/orders/{order_id}", dependencies=reads)
    def order(order_id: UUID):
        with engine.connect() as conn:
            row = conn.execute(select(paper_order, paper_account.c.mode).join(paper_account)
                               .where(paper_order.c.id == order_id)).one_or_none()
        if row is None:
            raise HTTPException(404, "Paper order not found")
        return {**_record(row), "data_mode": _data_mode(row.mode)}

    @router.post("/paper/orders/{order_id}/cancel")
    def cancel(order_id: UUID, key: CommandKey, admin: Admin):
        def mutate(conn):
            account_id = conn.scalar(select(paper_order.c.account_id).where(paper_order.c.id == order_id))
            if account_id is None:
                raise HTTPException(404, "Paper order not found")
            _account(conn, account_id, lock=True)
            event_at = conn.scalar(select(func.max(account_ledger.c.occurred_at)).where(
                account_ledger.c.account_id == account_id))
            cancelled_at = (event_at + timedelta(microseconds=1)
                            if event_at is not None else datetime.now(timezone.utc))
            try:
                cancel_paper_order(conn, order_id=order_id, cancelled_at=cancelled_at)
            except (PaperCommandBlocked, LedgerInvariantError):
                raise HTTPException(423, "Paper order cannot be cancelled") from None
            return order_id, {"id": str(order_id), "status": "CANCELLED"}
        return command(f"PAPER_ORDER_CANCEL:{order_id}", admin, key, {}, mutate)
