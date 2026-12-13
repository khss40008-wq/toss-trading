"""Durable single-worker job claims with fail-closed stop latch."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, Lock
from typing import Callable
from uuid import UUID, uuid4

from sqlalchemy import String, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine

from toss_trading.adapters.persistence.models import candle, job, paper_account, risk_event, strategy_run
from toss_trading.adapters.persistence.paper_repository import LedgerInvariantError, _replay_account
from toss_trading.application.paper_commands import RiskBlocked, _verify_synthetic_dataset, emergency_stop_all
from toss_trading.application.recovery import recover_on_start
from toss_trading.application.backtest_jobs import run_pending_backtest
from toss_trading.worker.paper_tick import evaluate_paper_tick


class JobConflict(ValueError):
    pass


class StopFailed(RuntimeError):
    pass


class StopLatched(RuntimeError):
    pass


@dataclass(frozen=True)
class JobClaim:
    id: UUID
    kind: str
    payload: dict
    status: str
    owner: str
    attempts: int


class StopLatch:
    def __init__(self) -> None:
        self._stopped = Event()
        self._commit_lock = Lock()

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def trip(self) -> None:
        with self._commit_lock:
            self._stopped.set()

    def commit_tick(self, transaction) -> None:
        with self._commit_lock:
            if self.stopped:
                raise StopLatched("worker stopped before tick commit")
            transaction.commit()

    def stop_all(self, engine: Engine, *, reason_code: str) -> int:
        self.trip()
        try:
            return emergency_stop_all(engine, reason_code=reason_code)
        except Exception as error:
            raise StopFailed("emergency stop was not confirmed") from error


def schedule_job(engine: Engine, *, kind: str, key: str, payload: dict) -> UUID:
    if (kind != "PAPER_TICK" or not key or len(key) > 256
            or not isinstance(payload, dict)):
        raise ValueError("invalid Paper job")
    try:
        serialized = json.dumps(payload, sort_keys=True, allow_nan=False)
        if str(UUID(payload["run_id"])) != payload["run_id"]:
            raise ValueError
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ValueError("job payload must be JSON with a canonical run ID") from None
    new_id = uuid4()
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.execute(pg_insert(job).values(
            id=new_id, kind=kind, idempotency_key=key,
            status="PENDING", owner=None, lease_until=None,
            payload_json=payload, attempts=0, created_at=now)
            .on_conflict_do_nothing(index_elements=[job.c.idempotency_key]))
        stored = conn.execute(select(job.c.id, job.c.kind, job.c.payload_json).where(
            job.c.idempotency_key == key)).one()
        if (stored.kind != kind
                or json.dumps(stored.payload_json, sort_keys=True, allow_nan=False) != serialized):
            raise JobConflict("same job key has different payload")
        return stored.id


def claim_pending_job(engine: Engine, *, owner: str,
                      latch: StopLatch | None = None,
                      lease_seconds: int = 30) -> JobClaim | None:
    if latch is not None and latch.stopped:
        raise StopLatched("worker is stopped")
    if not owner or not 1 <= lease_seconds <= 3600:
        raise ValueError("invalid worker lease")
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        row = conn.execute(select(job).select_from(job).join(
            strategy_run, job.c.payload_json["run_id"].as_string() == cast(strategy_run.c.id, String)
        ).join(paper_account, strategy_run.c.account_id == paper_account.c.id).where(
            job.c.kind == "PAPER_TICK", job.c.status == "PENDING",
            strategy_run.c.state == "RUNNING", paper_account.c.status == "READY",
            paper_account.c.recovery_state == "OK")
            .order_by(job.c.created_at, job.c.id)
            .limit(1)).one_or_none()
        if row is None:
            return None
        attempts = row.attempts + 1
        run = lock_active_run(conn, UUID(row.payload_json["run_id"]))
        if run is None:
            return None
        claimed = conn.execute(job.update().where(
            job.c.id == row.id, job.c.status == "PENDING").values(
            status="RUNNING", owner=owner,
            lease_until=now + timedelta(seconds=lease_seconds),
            attempts=attempts).returning(job.c.id)).scalar_one_or_none()
        if claimed is None:
            return None
        return JobClaim(row.id, row.kind, row.payload_json,
                        "RUNNING", owner, attempts)


def lock_active_run(conn, run_id: UUID):
    account_id = conn.scalar(select(strategy_run.c.account_id).where(strategy_run.c.id == run_id))
    if account_id is None:
        return None
    account = conn.execute(select(paper_account).where(
        paper_account.c.id == account_id).with_for_update()).one_or_none()
    if account is None or (account.mode, account.status, account.recovery_state) != ("SYNTHETIC", "READY", "OK"):
        return None
    run = conn.execute(select(strategy_run).where(
        strategy_run.c.id == run_id, strategy_run.c.account_id == account_id
    ).with_for_update()).one_or_none()
    return (run, account) if run is not None and run.state == "RUNNING" else None


def schedule_due_ticks(engine: Engine) -> None:
    """Queue one evaluation per active run cursor when its next daily candle is confirmed."""
    with engine.connect() as conn:
        rows = conn.execute(select(
            strategy_run.c.id, strategy_run.c.last_evaluated_at,
        ).join(paper_account, strategy_run.c.account_id == paper_account.c.id).where(
            strategy_run.c.state == "RUNNING", paper_account.c.mode == "SYNTHETIC", paper_account.c.status == "READY",
            paper_account.c.recovery_state == "OK",
            select(candle.c.id).where(
                candle.c.dataset_version_id == strategy_run.c.dataset_version_id,
                cast(candle.c.instrument_id, String) ==
                strategy_run.c.checkpoint_json["instrument_id"].as_string(),
                candle.c.available_at <= func.clock_timestamp(),
                candle.c.available_at > func.coalesce(
                    strategy_run.c.last_evaluated_at, candle.c.bar_start_at),
            ).exists(),
        )).all()
    for row in rows:
        cursor = _cursor(row.last_evaluated_at)
        schedule_job(engine, kind="PAPER_TICK", key=f"{row.id}:{cursor}",
                     payload={"run_id": str(row.id), "cursor": cursor})


def _cursor(at: datetime | None) -> str:
    return at.astimezone(timezone.utc).isoformat() if at is not None else "start"


class PaperWorker:
    """Process a claimed tick inside its guarded database transaction."""

    def __init__(self, engine: Engine, owner: str,
                 handle_tick: Callable[[Connection, object, dict], None] | None = None) -> None:
        self.engine = engine
        self.owner = owner
        self.handle_tick = handle_tick
        self.latch = StopLatch()
        self._started = False
        self._execution_lock = Lock()

    def start(self):
        with self._execution_lock:
            if self.latch.stopped or self._started:
                raise StopLatched("worker requires a fresh instance")
            try:
                summary = recover_on_start(self.engine)
            except Exception:
                self.latch.trip()
                raise
            self._started = True
            return summary

    def run_once(self) -> str | None:
        with self._execution_lock:
            if self.latch.stopped or not self._started:
                raise StopLatched("worker is stopped or has not recovered")
            try:
                claim = claim_pending_job(self.engine, owner=self.owner, latch=self.latch)
                return None if claim is None else self._execute(claim)
            except Exception:
                self.latch.trip()
                raise

    def serve(self, shutdown: Event, *, poll_seconds: float = 1.0) -> None:
        """Run one worker per database schema until stopped or explicitly shut down."""
        if poll_seconds <= 0:
            raise ValueError("poll interval must be positive")
        try:
            with self.engine.connect() as guard:
                key = guard.scalar(select(func.hashtext(func.current_schema())))
                lock = (0x54535350, key)
                if not guard.scalar(select(func.pg_try_advisory_lock(*lock))):
                    raise StopLatched("another worker owns this schema")
                try:
                    guard.commit()
                    self.start()
                    while not shutdown.is_set() and not self.latch.stopped:
                        guard.execute(select(1))
                        guard.commit()
                        schedule_due_ticks(self.engine)
                        if self.run_once() is None and not run_pending_backtest(self.engine):
                            shutdown.wait(poll_seconds)
                finally:
                    # Close the physical session so even a failed unlock releases ownership.
                    guard.invalidate()
        except Exception:
            self.latch.trip()
            raise

    def _execute(self, claim: JobClaim) -> str:
        with self.engine.connect() as conn, conn.begin() as transaction:
            active = lock_active_run(conn, UUID(claim.payload["run_id"]))
            current = conn.execute(select(job).where(job.c.id == claim.id)
                                   .with_for_update()).one()
            if (current.status, current.owner, current.attempts) != (
                    "RUNNING", claim.owner, claim.attempts):
                return "OWNERSHIP_LOST"
            status = "PAUSED_RECOVERY"
            if active is not None:
                run, account = active
                scheduled_cursor = claim.payload.get("cursor")
                if scheduled_cursor is not None and scheduled_cursor != _cursor(run.last_evaluated_at):
                    conn.execute(job.update().where(job.c.id == claim.id).values(
                        status="SUPERSEDED", owner=None, lease_until=None))
                    return "SUPERSEDED"
                try:
                    snapshot = _replay_account(conn, account)
                    dataset = _verify_synthetic_dataset(conn, run.dataset_version_id)
                except (LedgerInvariantError, RiskBlocked):
                    conn.execute(paper_account.update().where(paper_account.c.id == account.id)
                                 .values(recovery_state="PAUSED_RECOVERY"))
                    conn.execute(strategy_run.update().where(strategy_run.c.id == run.id)
                                 .values(state="PAUSED_RECOVERY"))
                else:
                    now = conn.scalar(select(func.clock_timestamp()))
                    if (not self.latch.stopped and current.lease_until is not None
                            and current.lease_until > now):
                        try:
                            with conn.begin_nested():
                                if self.handle_tick is None:
                                    evaluate_paper_tick(conn, run, account, snapshot, dataset)
                                else:
                                    self.handle_tick(conn, run, claim.payload)
                        except RiskBlocked as blocked:
                            conn.execute(risk_event.insert().values(
                                id=uuid4(), account_id=account.id, code=blocked.code,
                                decision="BLOCK", observed_json={"mode": "SYNTHETIC_PAPER"},
                                occurred_at=now))
                            conn.execute(strategy_run.update().where(strategy_run.c.id == run.id)
                                         .values(state="PAUSED_RECOVERY"))
                        else:
                            if self.latch.stopped or current.lease_until <= conn.scalar(
                                    select(func.clock_timestamp())):
                                raise StopLatched("tick lost execution authority")
                            status = "COMPLETED"
            conn.execute(job.update().where(job.c.id == claim.id).values(
                status=status, owner=None, lease_until=None))
            if status == "COMPLETED":
                self.latch.commit_tick(transaction)
            return status
