"""Exercise submission recovery and concurrency without a broker transport."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from toss_trading.adapters.persistence.toss_submissions import TossSubmissionJournal
from toss_trading.domain.risk.submission import Submission, SubmissionBlocked, SubmissionState


def test_restart_requires_exact_evidence_before_releasing_account(migrated_schema):
    engine, _ = migrated_schema
    first = Submission(1, "first", "a" * 64)
    second = Submission(1, "second", "b" * 64)
    journal = TossSubmissionJournal(engine)
    assert journal.prepare(first) == first
    journal.prepare(second)
    assert journal.begin_send(first).state == SubmissionState.SENDING

    restarted = TossSubmissionJournal(engine)
    assert restarted.prepare(first).state == SubmissionState.SENDING
    unknown = restarted.recover_account(1)
    assert unknown.state == SubmissionState.UNKNOWN
    assert unknown.client_order_id == first.client_order_id
    assert unknown.request_hash == first.request_hash
    assert restarted.recover_account(1) == unknown
    assert restarted.recover_account(2) is None
    for candidate in (first, second):
        with pytest.raises(SubmissionBlocked):
            restarted.begin_send(candidate)
    with pytest.raises(SubmissionBlocked):
        restarted.acknowledge(Submission(1, "first", "0" * 64), "broker-1")

    result = restarted.acknowledge(first, "broker-1")
    assert result.state == SubmissionState.ACKNOWLEDGED
    assert restarted.acknowledge(first, "broker-1") == result
    with pytest.raises(SubmissionBlocked):
        restarted.acknowledge(first, "broker-2")
    assert restarted.begin_send(second).state == SubmissionState.SENDING


@pytest.mark.parametrize("same_identity", [True, False])
def test_only_one_concurrent_send_per_account(migrated_schema, same_identity):
    engine, _ = migrated_schema
    left = Submission(1, "left", "a" * 64)
    right = left if same_identity else Submission(1, "right", "b" * 64)
    journal = TossSubmissionJournal(engine)
    journal.prepare(left)
    journal.prepare(right)
    barrier = Barrier(2, timeout=5)

    def begin(candidate):
        barrier.wait()
        try:
            return TossSubmissionJournal(engine).begin_send(candidate).state
        except SubmissionBlocked:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(begin, [left, right])) == {SubmissionState.SENDING, "blocked"}

    other_account = Submission(2, "left", "c" * 64)
    journal.prepare(other_account)
    assert journal.begin_send(other_account).state == SubmissionState.SENDING


def test_identity_and_unresolved_state_cannot_be_rewritten(migrated_schema):
    engine, _ = migrated_schema
    journal = TossSubmissionJournal(engine)
    first = Submission(1, "first", "a" * 64)
    journal.prepare(first)
    with pytest.raises(SubmissionBlocked):
        journal.prepare(Submission(1, "first", "c" * 64))
    with pytest.raises(SubmissionBlocked):
        journal.acknowledge(first, "broker-1")
    journal.begin_send(first)
    journal.recover_account(1)

    for attempt in (
        "UPDATE toss_submission SET request_hash = repeat('c', 64)",
        "UPDATE toss_submission SET state = 'PREPARED'",
        "DELETE FROM toss_submission",
        "TRUNCATE toss_submission",
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(attempt))
