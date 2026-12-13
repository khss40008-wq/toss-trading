from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from unittest.mock import Mock

import pytest

from toss_trading.adapters.persistence.toss_submissions import TossSubmissionJournal
from toss_trading.adapters.toss import live_orders
from toss_trading.adapters.toss.live_orders import LiveOrderApproval, ReconciledAccount, TossLiveOrders
from toss_trading.adapters.toss.order_adapter import OrderBlocked, OrderUnconfirmed
from toss_trading.adapters.toss.read_client import BrokerError, _https
from toss_trading.domain.risk.dry_run import AccountEvidence, LimitIntent, RiskLimits, TradingWindow
from toss_trading.domain.risk.execution_reconciliation import LedgerExecution
from toss_trading.domain.risk.submission import SubmissionBlocked, SubmissionState


NOW = datetime(2026, 3, 25, 1, tzinfo=timezone.utc)
FINGERPRINT = "b" * 64
INTENT = LimitIntent(12, FINGERPRINT, "005930", "BUY", 2, Decimal(70000), NOW, 1)
LIMITS = RiskLimits(12, FINGERPRINT, frozenset({"005930"}), Decimal(200000), Decimal(200000),
                    Decimal(500000), Decimal(20000), 30)
APPROVAL = LiveOrderApproval(LIMITS, NOW - timedelta(seconds=5), NOW + timedelta(seconds=30))
EVIDENCE = ReconciledAccount(
    AccountEvidence(12, "005930", NOW, Decimal(500000), 0, Decimal(0), Decimal(0), Decimal(0), False), 0)
WINDOW = TradingWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1), True)


def gateway(engine, transport, *, enabled=True, dispatch_allowed=lambda: True):
    reader = Mock()
    reader._access_token.return_value.value = "test-token"
    return TossLiveOrders(TossSubmissionJournal(engine), reader, live_enabled=enabled,
                          transport=transport, clock=lambda: NOW, dispatch_allowed=dispatch_allowed), reader


def test_default_disabled_and_expired_grant_never_reach_transport(migrated_schema):
    engine, _ = migrated_schema
    transport = Mock()
    orders, reader = gateway(engine, transport, enabled=False)
    with pytest.raises(OrderBlocked):
        orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    orders, reader = gateway(engine, transport)
    with pytest.raises(OrderBlocked):
        orders.create(INTENT, replace(APPROVAL, expires_at=NOW), EVIDENCE, WINDOW, stopped=False)
    reader._access_token.assert_not_called()
    transport.assert_not_called()


def test_create_modify_cancel_are_owned_and_committed_before_send(migrated_schema):
    engine, _ = migrated_schema
    identifiers = iter(("new", "modified", "cancelled"))

    def wire(method, path, headers, body):
        assert method == "POST" and headers["Authorization"] == "Bearer test-token"
        journal = TossSubmissionJournal(engine)
        active = journal.unresolved(12)
        assert active.state is SubmissionState.SENDING
        result = {"orderId": next(identifiers)}
        if path == "/api/v1/orders":
            result["clientOrderId"] = json.loads(body)["clientOrderId"]
        return 200, {"result": result}

    transport = Mock(side_effect=wire)
    orders, reader = gateway(engine, transport)
    reader.order_detail.side_effect = lambda _, identifier: {
        "orderId": identifier, "symbol": "005930", "side": "BUY", "orderType": "LIMIT",
        "currency": "KRW", "status": "PENDING"}
    original = orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    with pytest.raises(SubmissionBlocked, match="predates"):
        orders.create(replace(INTENT, sequence=2), APPROVAL, EVIDENCE, WINDOW, stopped=False)
    amended = orders.modify(original, replace(INTENT, quantity=1, sequence=2), APPROVAL,
                            replace(EVIDENCE, acknowledged_submissions=1), WINDOW,
                            stopped=False)
    assert orders.cancel(amended, APPROVAL, WINDOW, stopped=False).broker_order_id == "cancelled"
    assert [call.args[1] for call in transport.call_args_list] == [
        "/api/v1/orders", "/api/v1/orders/new/modify", "/api/v1/orders/modified/cancel"]
    with pytest.raises(OrderBlocked):
        orders.cancel(replace(original, broker_order_id="manual"), APPROVAL, WINDOW, stopped=False)
    assert transport.call_count == 3


def test_execution_reconciliation_reads_only_a_managed_order(migrated_schema):
    engine, _ = migrated_schema

    def wire(method, path, headers, body):
        return 200, {"result": {"orderId": "new", "clientOrderId": json.loads(body)["clientOrderId"]}}

    transport = Mock(side_effect=wire)
    orders, reader = gateway(engine, transport)
    source = orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    reader.order_detail.return_value = {
        "orderId": "new", "symbol": "005930", "side": "BUY", "orderType": "LIMIT",
        "currency": "KRW", "status": "FILLED", "quantity": "2", "price": "70000",
        "execution": {"filledQuantity": "2", "filledAmount": "140000", "commission": "70", "tax": "0"},
    }
    assert orders.reconcile(source, ()).code == "FILLED_QUANTITY_MISMATCH"
    ledger = (LedgerExecution("fill", 2, Decimal(140000), Decimal(70), Decimal(0)),)
    assert orders.reconcile(source, ledger).code == "MATCHED"
    transport.assert_called_once()


@pytest.mark.parametrize("failed", [401, 429, 500])
def test_uncertain_status_is_never_resent_by_another_gateway(migrated_schema, failed):
    engine, _ = migrated_schema
    transport = Mock(return_value=(failed, {}))
    orders, _ = gateway(engine, transport)
    with pytest.raises(OrderUnconfirmed):
        orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    assert TossSubmissionJournal(engine).unresolved(12).state is SubmissionState.UNKNOWN
    restarted, _ = gateway(engine, transport)
    with pytest.raises(SubmissionBlocked):
        restarted.create(replace(INTENT, sequence=2), APPROVAL, EVIDENCE, WINDOW, stopped=False)
    transport.assert_called_once()


@pytest.mark.parametrize("migrated_schema", [False], indirect=True)
def test_modify_rechecks_broker_state_before_dispatch(migrated_schema):
    engine, _ = migrated_schema

    def wire(method, path, headers, body):
        return 200, {"result": {"orderId": "new", "clientOrderId": json.loads(body)["clientOrderId"]}}

    transport = Mock(side_effect=wire)
    orders, reader = gateway(engine, transport)
    original = orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    details = {"orderId": "new", "symbol": "005930", "side": "BUY", "orderType": "LIMIT", "currency": "KRW"}
    reader.order_detail.side_effect = [{**details, "status": "PENDING"}, {**details, "status": "FILLED"}]
    with pytest.raises(OrderBlocked, match="TOSS_ORDER_NOT_OPEN"):
        orders.modify(original, replace(INTENT, sequence=2), APPROVAL,
                      replace(EVIDENCE, acknowledged_submissions=1), WINDOW, stopped=False)
    transport.assert_called_once()
    journal = TossSubmissionJournal(engine)
    assert journal.unresolved(12) is None
    cancelled_attempt = live_orders._mutation(replace(INTENT, sequence=2), "modify", original.broker_order_id)
    assert journal.lookup(cancelled_attempt.identity).state is SubmissionState.NOT_SENT
    with pytest.raises(SubmissionBlocked, match="may not be resent"):
        journal.begin_send(cancelled_attempt.identity)


def test_crash_during_transactional_preflight_happens_before_sending(migrated_schema):
    engine, _ = migrated_schema
    transport = Mock()
    checks = iter((True, True))

    def permit():
        try:
            return next(checks)
        except StopIteration:
            raise KeyboardInterrupt from None

    orders, _ = gateway(engine, transport, dispatch_allowed=permit)
    with pytest.raises(KeyboardInterrupt):
        orders.create(INTENT, APPROVAL, EVIDENCE, WINDOW, stopped=False)
    transport.assert_not_called()
    journal = TossSubmissionJournal(engine)
    assert journal.recover_account(12) is None
    assert journal.lookup(live_orders._mutation(INTENT, "create").identity).state is SubmissionState.PREPARED


def test_https_gates_keep_read_client_closed_to_orders(monkeypatch):
    exchange = Mock(return_value=(302, None))
    monkeypatch.setattr(live_orders, "_exchange", exchange)
    for method, target in (("GET", "/api/v1/orders"), ("POST", "/oauth2/token"),
                           ("POST", "/api/v1/orders/id/cancel?x=y"), ("POST", "/api/v1/orders/id/replace")):
        with pytest.raises(BrokerError, match="TOSS_ROUTE_BLOCKED"):
            live_orders._live_https(method, target, {}, None)
    with pytest.raises(BrokerError, match="TOSS_ROUTE_BLOCKED"):
        _https("POST", "/api/v1/orders", {}, None)
    exchange.assert_not_called()
    assert live_orders._live_https("POST", "/api/v1/orders/id/cancel", {}, None) == (302, None)
    exchange.assert_called_once_with("POST", "/api/v1/orders/id/cancel", {}, None)
