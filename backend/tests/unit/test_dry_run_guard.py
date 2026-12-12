from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from toss_trading.domain.risk.dry_run import (
    AccountEvidence, DryRunBlocked, LimitIntent, RiskLimits, TradingWindow, prepare_dry_run,
)
from toss_trading.domain.risk.submission import Submission, SubmissionBlocked, SubmissionState


NOW = datetime(2026, 3, 25, 4, tzinfo=timezone.utc)
INTENT = LimitIntent(12, "a" * 64, "005930", "BUY", 2, Decimal("100"), NOW, 0)
RULES = RiskLimits(12, "a" * 64, frozenset({"005930"}), Decimal("500"),
                   Decimal("600"), Decimal("700"), Decimal("100"), 30)
BALANCE = AccountEvidence(12, "005930", NOW, Decimal("500"), 3,
                          Decimal("300"), Decimal("400"), Decimal("0"), False)
SESSION = TradingWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1), True)


def test_dry_run_has_deterministic_order_key_but_no_transport():
    proposal = prepare_dry_run(INTENT, RULES, BALANCE, SESSION, now=NOW)
    assert proposal == prepare_dry_run(INTENT, RULES, BALANCE, SESSION, now=NOW)
    assert len(proposal.client_order_id) <= 36
    assert proposal.notional == Decimal("200")
    assert proposal.mode == "DRY_RUN"


@pytest.mark.parametrize("evidence,reason", [
    (replace(BALANCE, account_seq=13), "ACCOUNT_MISMATCH"),
    (replace(BALANCE, observed_at=NOW - timedelta(seconds=31)), "STALE_ACCOUNT"),
    (replace(BALANCE, pending_submission_unknown=True), "UNRESOLVED_SUBMISSION"),
    (replace(BALANCE, net_daily_pnl=Decimal("-100")), "DAILY_LOSS_LIMIT"),
    (replace(BALANCE, symbol_exposure=Decimal("401"), account_exposure=Decimal("450")), "SYMBOL_LIMIT"),
    (replace(BALANCE, available_cash=Decimal("199")), "INSUFFICIENT_CASH"),
])
def test_risk_limits_fail_closed(evidence, reason):
    with pytest.raises(DryRunBlocked, match=reason):
        prepare_dry_run(INTENT, RULES, evidence, SESSION, now=NOW)


def test_closed_session_and_halt_block_even_a_valid_intent():
    with pytest.raises(DryRunBlocked, match="OUTSIDE_SESSION"):
        prepare_dry_run(INTENT, RULES, BALANCE, replace(SESSION, closes_at=NOW), now=NOW)
    with pytest.raises(DryRunBlocked, match="EMERGENCY_STOP"):
        prepare_dry_run(INTENT, RULES, BALANCE, SESSION, now=NOW, stopped=True)


def test_same_decision_key_can_detect_different_quantity():
    first = prepare_dry_run(INTENT, RULES, BALANCE, SESSION, now=NOW)
    second = prepare_dry_run(replace(INTENT, quantity=1), RULES, BALANCE, SESSION, now=NOW)
    assert first.client_order_id == second.client_order_id
    assert first.request_hash != second.request_hash


def test_unknown_after_worker_crash_requires_exact_acknowledgement_and_never_resends():
    proposal = prepare_dry_run(INTENT, RULES, BALANCE, SESSION, now=NOW)
    sending = Submission(INTENT.account_seq, proposal.client_order_id, proposal.request_hash).begin_send()
    unknown = sending.recover()
    assert unknown.state is SubmissionState.UNKNOWN
    for state in (sending, unknown):
        with pytest.raises(SubmissionBlocked, match="resent"):
            state.begin_send()
    with pytest.raises(SubmissionBlocked, match="mismatch"):
        unknown.acknowledge(account_seq=13, client_order_id=proposal.client_order_id,
                            request_hash=proposal.request_hash, broker_order_id="official-id")
    with pytest.raises(SubmissionBlocked, match="mismatch"):
        unknown.acknowledge(account_seq=12, client_order_id=proposal.client_order_id,
                            request_hash=proposal.request_hash, broker_order_id=" ")
    verified = unknown.acknowledge(account_seq=12, client_order_id=proposal.client_order_id,
                                   request_hash=proposal.request_hash, broker_order_id="official-id")
    assert verified.state is SubmissionState.ACKNOWLEDGED
    with pytest.raises(SubmissionBlocked, match="resent"):
        verified.begin_send()
