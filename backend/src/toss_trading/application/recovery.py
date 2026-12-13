"""Restart into a paused state; never infer successful Paper continuation."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import job, paper_account, strategy_run
from toss_trading.adapters.persistence.paper_repository import LedgerInvariantError, _replay_account
from toss_trading.application.paper_commands import RiskBlocked, _verify_synthetic_dataset


@dataclass(frozen=True)
class RecoverySummary:
    paused_accounts: int
    paused_runs: int
    paused_jobs: int
    ledger_mismatches: int = 0
    invalid_datasets: int = 0


def recover_on_start(engine: Engine) -> RecoverySummary:
    with engine.begin() as conn:
        accounts = conn.execute(paper_account.update().where(
            paper_account.c.mode == "SYNTHETIC",
            paper_account.c.status == "READY",
            paper_account.c.recovery_state == "OK").values(
            recovery_state="PAUSED_RECOVERY").returning(paper_account))
        paused_accounts = accounts.all()
        runs = conn.execute(strategy_run.update().where(
            strategy_run.c.state.in_(("RUNNING", "PAUSED"))).values(
            state="PAUSED_RECOVERY").returning(strategy_run.c.dataset_version_id))
        paused_runs = runs.scalars().all()
        jobs = conn.execute(job.update().where(
            job.c.kind == "PAPER_TICK",
            job.c.status.in_(("PENDING", "RUNNING"))).values(
            status="PAUSED_RECOVERY", owner=None, lease_until=None))
        ledger_mismatches = 0
        for account in paused_accounts:
            try:
                _replay_account(conn, account)
            except (LedgerInvariantError, ValueError):
                ledger_mismatches += 1
        invalid_datasets = 0
        for dataset_id in set(paused_runs):
            try:
                _verify_synthetic_dataset(conn, dataset_id)
            except RiskBlocked:
                invalid_datasets += 1
    return RecoverySummary(len(paused_accounts), len(paused_runs), jobs.rowcount,
                           ledger_mismatches, invalid_datasets)
