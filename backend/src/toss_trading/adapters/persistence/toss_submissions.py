"""Durable order identity and recovery. No broker transport is used here."""

from typing import Callable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Engine, Row
from sqlalchemy.exc import IntegrityError

from toss_trading.adapters.persistence.models import toss_submission
from toss_trading.domain.risk.submission import Submission, SubmissionBlocked, SubmissionState


class TossSubmissionJournal:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def prepare(self, identity: Submission) -> Submission:
        if identity.state is not SubmissionState.PREPARED:
            raise SubmissionBlocked("expected a prepared submission identity")
        with self._engine.begin() as conn:
            conn.execute(insert(toss_submission).values(
                account_seq=identity.account_seq, client_order_id=identity.client_order_id,
                request_hash=identity.request_hash, state=SubmissionState.PREPARED.value,
            ).on_conflict_do_nothing(index_elements=["account_seq", "client_order_id"]))
            return self._lock(conn, identity)

    def begin_send(self, identity: Submission, *, expected_acknowledgements: int | None = None,
                   pre_dispatch: Callable[[], None] | None = None) -> Submission:
        """Return only after the exclusive SENDING state has been committed."""
        blocked = None
        try:
            with self._engine.begin() as conn:
                if expected_acknowledgements is not None:
                    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                current = self._lock(conn, identity)
                active = self._persist(conn, current, current.begin_send())
                # Check after acquiring the account's unique active slot. An earlier
                # ACK can commit while the slot is being acquired.
                if (expected_acknowledgements is not None
                        and self._acknowledged_count(conn, identity.account_seq) != expected_acknowledgements):
                    raise SubmissionBlocked("account evidence predates a broker acknowledgement")
                if pre_dispatch is not None:
                    try:
                        pre_dispatch()
                    except Exception as error:
                        blocked = error
                        self._persist(conn, active, active.abort_before_dispatch())
        except IntegrityError as error:
            if getattr(getattr(error.orig, "diag", None), "constraint_name", None) == (
                    "uq_toss_submission_active_account"):
                raise SubmissionBlocked("account has an unresolved submission") from None
            raise
        if blocked is not None:
            raise blocked
        return active

    def recover_account(self, account_seq: int) -> Submission | None:
        return self._unresolved(account_seq, recover=True)

    def unresolved(self, account_seq: int) -> Submission | None:
        return self._unresolved(account_seq, recover=False)

    def _unresolved(self, account_seq: int, *, recover: bool) -> Submission | None:
        if type(account_seq) is not int or not 0 < account_seq < 2**63:
            raise SubmissionBlocked("invalid submission account")
        with self._engine.begin() as conn:
            row = conn.execute(select(toss_submission).where(
                toss_submission.c.account_seq == account_seq,
                toss_submission.c.state.in_((SubmissionState.SENDING.value, SubmissionState.UNKNOWN.value)),
            ).with_for_update()).one_or_none()
            if row is None:
                return None
            current = self._submission(row)
            return self._persist(conn, current, current.recover()) if recover else current

    def lookup(self, identity: Submission) -> Submission:
        with self._engine.begin() as conn:
            return self._lock(conn, identity)

    def acknowledged_count(self, account_seq: int) -> int:
        with self._engine.connect() as conn:
            return self._acknowledged_count(conn, account_seq)

    @staticmethod
    def _acknowledged_count(conn: Connection, account_seq: int) -> int:
        return conn.scalar(select(func.count()).select_from(toss_submission).where(
            toss_submission.c.account_seq == account_seq,
            toss_submission.c.state == SubmissionState.ACKNOWLEDGED.value,
        ))

    def mark_unknown(self, identity: Submission) -> Submission:
        with self._engine.begin() as conn:
            current = self._lock(conn, identity)
            return self._persist(conn, current, current.recover())

    def acknowledge(self, evidence: Submission, broker_order_id: str) -> Submission:
        """Record a broker ID and identity already matched against trusted evidence by the caller."""
        with self._engine.begin() as conn:
            current = self._lock(conn, evidence)
            verified = current.acknowledge(
                account_seq=evidence.account_seq, client_order_id=evidence.client_order_id,
                request_hash=evidence.request_hash, broker_order_id=broker_order_id,
            )
            return self._persist(conn, current, verified)

    @staticmethod
    def _lock(conn: Connection, identity: Submission) -> Submission:
        row = conn.execute(select(toss_submission).where(
            toss_submission.c.account_seq == identity.account_seq,
            toss_submission.c.client_order_id == identity.client_order_id,
        ).with_for_update()).one_or_none()
        if row is None or row.request_hash != identity.request_hash:
            raise SubmissionBlocked("submission identity mismatch")
        return TossSubmissionJournal._submission(row)

    @staticmethod
    def _submission(row: Row) -> Submission:
        return Submission(row.account_seq, row.client_order_id, row.request_hash,
                          SubmissionState(row.state), row.broker_order_id)

    @staticmethod
    def _persist(conn: Connection, current: Submission, target: Submission) -> Submission:
        if target != current:
            conn.execute(toss_submission.update().where(
                toss_submission.c.account_seq == current.account_seq,
                toss_submission.c.client_order_id == current.client_order_id,
            ).values(state=target.state.value, broker_order_id=target.broker_order_id))
        return target
