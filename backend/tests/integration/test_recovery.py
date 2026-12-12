from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from decimal import Decimal

import pytest
from sqlalchemy import select

from toss_trading.adapters.persistence.models import (
    candle, job, paper_account, paper_order, position, instrument, risk_event, risk_policy, strategy_definition,
    strategy_run, strategy_version,
)
from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.application.recovery import recover_on_start
from toss_trading.application.paper_commands import RiskBlocked, submit_paper_order
from toss_trading.domain.strategy.moving_average import CODE_HASH, IMPLEMENTATION_ID
from toss_trading.worker.scheduler import (
    JobConflict, StopFailed, StopLatch, StopLatched, PaperWorker,
    schedule_job, claim_pending_job, schedule_due_ticks,
)


@pytest.fixture
def active_worker_state(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=12, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, dataset)
    strategy_id, version_id, account_id, run_id = (uuid4() for _ in range(4))
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        instrument_id = conn.scalar(select(instrument.c.id))
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug="recovery-test", display_name="Recovery",
            kind="REFERENCE", status="ACTIVE"))
        conn.execute(strategy_version.insert().values(
            id=version_id, strategy_id=strategy_id, version=1,
            implementation_id=IMPLEMENTATION_ID, code_hash=CODE_HASH,
            parameters_json={"short_window": 1, "long_window": 2}, schema_version="1", market="KRX",
            interval="1d", created_at=now))
        conn.execute(paper_account.insert().values(
            id=account_id, strategy_id=strategy_id, currency="KRW",
            initial_cash=Decimal("1000"), status="READY", recovery_state="OK"))
        conn.execute(strategy_run.insert().values(
            id=run_id, strategy_version_id=version_id, account_id=account_id,
            dataset_version_id=dataset_id, state="RUNNING", started_at=now,
            checkpoint_json={"instrument_id": str(instrument_id)}))
        conn.execute(job.insert().values(
            id=uuid4(), kind="PAPER_TICK", idempotency_key="running-tick",
            status="RUNNING", owner="worker-1", lease_until=now + timedelta(minutes=1),
            payload_json={"run_id": str(run_id)}, attempts=1, created_at=now))
    return engine, account_id, run_id


def test_startup_recovery_never_auto_resumes_running_state(active_worker_state):
    engine, account_id, run_id = active_worker_state
    pending = schedule_job(engine, kind="PAPER_TICK", key="queued-before-crash",
                           payload={"run_id": str(run_id)})
    summary = recover_on_start(engine)
    assert summary.paused_accounts == 1
    assert summary.paused_runs == 1
    assert summary.paused_jobs == 2
    with engine.connect() as conn:
        assert conn.scalar(select(paper_account.c.recovery_state).where(
            paper_account.c.id == account_id)) == "PAUSED_RECOVERY"
        assert conn.scalar(select(strategy_run.c.state).where(
            strategy_run.c.id == run_id)) == "PAUSED_RECOVERY"
        assert conn.scalar(select(job.c.status).where(
            job.c.idempotency_key == "running-tick")) == "PAUSED_RECOVERY"
        assert conn.scalar(select(job.c.status).where(job.c.id == pending)) == "PAUSED_RECOVERY"
    assert claim_pending_job(engine, owner="worker-2") is None


def test_duplicate_job_key_is_idempotent_or_conflicts(active_worker_state):
    engine, account_id, run_id = active_worker_state
    payload = {"run_id": str(run_id), "day": "2026-01-05"}
    first = schedule_job(engine, kind="PAPER_TICK", key="daily-1", payload=payload)
    assert schedule_job(engine, kind="PAPER_TICK", key="daily-1",
                        payload=payload) == first
    with pytest.raises(JobConflict):
        schedule_job(engine, kind="PAPER_TICK", key="daily-1",
                     payload={**payload, "day": "2026-01-06"})
    claim = claim_pending_job(engine, owner="worker-1")
    assert claim.id == first
    assert claim.status == "RUNNING"
    with engine.begin() as conn:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(status="EMERGENCY_STOP"))
    schedule_job(engine, kind="PAPER_TICK", key="after-stop", payload=payload)
    assert claim_pending_job(engine, owner="worker-1") is None


def test_startup_classifies_ledger_divergence_and_data_gap(active_worker_state):
    engine, account_id, run_id = active_worker_state
    with engine.begin() as conn:
        instrument_id = conn.scalar(select(instrument.c.id))
        dataset_id = conn.scalar(select(strategy_run.c.dataset_version_id).where(
            strategy_run.c.id == run_id))
        conn.execute(position.insert().values(
            account_id=account_id, instrument_id=instrument_id, quantity=1,
            average_cost=100, realized_pnl=0, version=0))
        conn.execute(candle.delete().where(candle.c.id == select(candle.c.id).where(
            candle.c.dataset_version_id == dataset_id).limit(1).scalar_subquery()))
    summary = recover_on_start(engine)
    assert (summary.ledger_mismatches, summary.invalid_datasets) == (1, 1)
    assert claim_pending_job(engine, owner="worker-2") is None


def test_failed_stop_all_latches_memory_and_never_reports_success():
    class BrokenEngine:
        def begin(self):
            raise OSError("database unavailable")

    latch = StopLatch()
    with pytest.raises(StopFailed):
        latch.stop_all(BrokenEngine(), reason_code="DB_OUTAGE")
    assert latch.stopped
    with pytest.raises(StopLatched):
        claim_pending_job(BrokenEngine(), owner="worker-1", latch=latch)


def test_worker_runs_one_claim_and_does_not_repeat_it(active_worker_state):
    engine, _, run_id = active_worker_state
    invoked = []
    worker = PaperWorker(engine, "worker-test", lambda conn, run, payload: invoked.append(run.id))
    worker.start()
    with engine.begin() as conn:
        # Simulate a deliberate administrative restart after recovery.
        account_id = conn.scalar(select(strategy_run.c.account_id).where(strategy_run.c.id == run_id))
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="OK"))
        conn.execute(strategy_run.update().where(strategy_run.c.id == run_id).values(state="RUNNING"))
    job_id = schedule_job(engine, kind="PAPER_TICK", key="fresh", payload={"run_id": str(run_id)})
    assert worker.run_once() == "COMPLETED"
    assert worker.run_once() is None
    assert invoked == [run_id]
    with engine.connect() as conn:
        assert conn.scalar(select(job.c.status).where(job.c.id == job_id)) == "COMPLETED"


def test_worker_stays_latched_after_database_failure():
    class BrokenEngine:
        def begin(self):
            raise OSError("database unavailable")

    worker = PaperWorker(BrokenEngine(), "worker-test", lambda *_: pytest.fail("unexpected tick"))
    with pytest.raises(OSError):
        worker.start()
    with pytest.raises(StopLatched):
        worker.run_once()


def test_tick_failure_rolls_back_handler_changes_and_latches_worker(active_worker_state):
    engine, _, run_id = active_worker_state

    def interrupted(conn, run, _payload):
        bar = conn.execute(select(candle).where(
            candle.c.dataset_version_id == run.dataset_version_id
        ).order_by(candle.c.bar_start_at).limit(1)).one()
        submit_paper_order(
            conn, account_id=run.account_id, instrument_id=bar.instrument_id,
            dataset_version_id=run.dataset_version_id, bar_start_at=bar.bar_start_at,
            client_order_key="crashed-tick", side="BUY", quantity=Decimal("1"),
            limit_price=Decimal("500"), reserved_amount=Decimal("501"), now=bar.available_at)
        conn.execute(strategy_run.update().where(strategy_run.c.id == run.id)
                     .values(checkpoint_json={"incomplete": True}))
        raise OSError("connection lost during tick")

    worker = PaperWorker(engine, "worker-test", interrupted)
    worker.start()
    with engine.begin() as conn:
        account_id = conn.scalar(select(strategy_run.c.account_id).where(strategy_run.c.id == run_id))
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="OK"))
        conn.execute(strategy_run.update().where(strategy_run.c.id == run_id).values(state="RUNNING"))
        conn.execute(risk_policy.insert().values(
            id=uuid4(), account_id=account_id, version=1, allowed_symbols_json=["SYN001"],
            max_order_amount=1000, max_position_amount=1000, max_positions=1,
            stale_data_limit=300, enabled_at=datetime(2026, 1, 5, tzinfo=timezone.utc)))
    job_id = schedule_job(engine, kind="PAPER_TICK", key="interrupted", payload={"run_id": str(run_id)})
    with pytest.raises(OSError):
        worker.run_once()
    with pytest.raises(StopLatched):
        worker.run_once()
    with engine.connect() as conn:
        checkpoint = conn.scalar(select(strategy_run.c.checkpoint_json).where(strategy_run.c.id == run_id))
        assert "incomplete" not in checkpoint
        assert conn.scalar(select(job.c.status).where(job.c.id == job_id)) == "RUNNING"
        assert conn.scalar(select(paper_order.c.id)) is None
    PaperWorker(engine, "replacement", interrupted).start()
    with engine.connect() as conn:
        assert conn.scalar(select(job.c.status).where(job.c.id == job_id)) == "PAUSED_RECOVERY"


def test_default_worker_evaluates_reference_strategy_and_records_paper_order(active_worker_state):
    engine, account_id, run_id = active_worker_state
    worker = PaperWorker(engine, "reference-worker")
    worker.start()
    with engine.begin() as conn:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="OK"))
        conn.execute(strategy_run.update().where(strategy_run.c.id == run_id).values(state="RUNNING"))
        conn.execute(risk_policy.insert().values(
            id=uuid4(), account_id=account_id, version=1, allowed_symbols_json=["SYN001"],
            max_order_amount=5000, max_position_amount=5000, max_positions=1,
            stale_data_limit=300, enabled_at=datetime(2026, 1, 5, tzinfo=timezone.utc)))
    for index in range(12):
        schedule_due_ticks(engine)
        schedule_due_ticks(engine)
        assert worker.run_once() == "COMPLETED"
    schedule_due_ticks(engine)
    assert worker.run_once() is None
    with engine.connect() as conn:
        assert conn.scalar(select(paper_order.c.id).limit(1)) is not None
        checkpoint = conn.scalar(select(strategy_run.c.checkpoint_json).where(strategy_run.c.id == run_id))
        assert checkpoint["cost_model"] == "synthetic-zero-v1"


def test_risk_rejection_pauses_tick_and_preserves_reason(active_worker_state):
    engine, account_id, run_id = active_worker_state

    def blocked(conn, run, _payload):
        conn.execute(strategy_run.update().where(strategy_run.c.id == run.id)
                     .values(checkpoint_json={"discard": True}))
        raise RiskBlocked("POLICY_MISSING")

    worker = PaperWorker(engine, "worker-test", blocked)
    worker.start()
    with engine.begin() as conn:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="OK"))
        conn.execute(strategy_run.update().where(strategy_run.c.id == run_id).values(state="RUNNING"))
    schedule_due_ticks(engine)
    assert worker.run_once() == "PAUSED_RECOVERY"
    with engine.connect() as conn:
        run = conn.execute(select(strategy_run).where(strategy_run.c.id == run_id)).one()
        assert run.state == "PAUSED_RECOVERY"
        assert "discard" not in run.checkpoint_json
        assert conn.scalar(select(risk_event.c.code)) == "POLICY_MISSING"


def test_direct_future_tick_cannot_bypass_scheduler_time_check(active_worker_state):
    engine, account_id, run_id = active_worker_state
    future = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2099, 1, 5), sessions=2, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, future)
    worker = PaperWorker(engine, "future-test")
    worker.start()
    with engine.begin() as conn:
        conn.execute(paper_account.update().where(paper_account.c.id == account_id)
                     .values(recovery_state="OK"))
        conn.execute(strategy_run.update().where(strategy_run.c.id == run_id)
                     .values(state="RUNNING", dataset_version_id=dataset_id))
    schedule_due_ticks(engine)
    assert worker.run_once() is None
    schedule_job(engine, kind="PAPER_TICK", key="direct-future", payload={"run_id": str(run_id)})
    assert worker.run_once() == "PAUSED_RECOVERY"
    with engine.connect() as conn:
        assert conn.scalar(select(risk_event.c.code)) == "DATA_NOT_AVAILABLE"
        assert conn.scalar(select(paper_order.c.id)) is None
