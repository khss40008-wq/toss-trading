import json
from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock

import pytest

from toss_trading.adapters.toss.order_adapter import (
    DomesticOrderRef,
    MockOrderScope,
    OrderBlocked,
    OrderRejected,
    OrderUnconfirmed,
    TossOrderAdapter,
)


SCOPE = MockOrderScope(account_seq=12, symbols=frozenset({"005930"}), max_order_value=1_000_000)
ORDER = DomesticOrderRef(account_seq=12, symbol="005930", broker_order_id="opaque-order")


def _adapter(transport, *, enabled=True, scope=SCOPE):
    return TossOrderAdapter(transport=transport, mock_enabled=enabled, scope=scope)


def _create(adapter, **kwargs):
    request = dict(account_seq=12, symbol="005930", side="BUY",
                   quantity=2, price=Decimal("70000"), client_order_id="intent-001")
    return adapter.create_limit(**(request | kwargs))


def test_create_uses_documented_endpoint_and_request_body():
    transport = Mock(return_value=(200, {"result": {"orderId": "new-order", "clientOrderId": "intent-001"}}))
    ack = _create(_adapter(transport))
    method, path, headers, data = transport.call_args.args
    assert (method, path) == ("POST", "/api/v1/orders")
    assert headers == {"Content-Type": "application/json", "Accept": "application/json",
                       "X-Tossinvest-Account": "12"}
    assert json.loads(data) == {"clientOrderId": "intent-001", "symbol": "005930", "side": "BUY",
                               "orderType": "LIMIT", "quantity": "2", "price": "70000"}
    assert ack.broker_order_id == "new-order"
    assert ack.client_order_id == "intent-001"


def test_modify_and_cancel_use_scoped_order_reference_and_opaque_acknowledgement():
    transport = Mock(side_effect=[(200, {"result": {"orderId": "modified-id"}}),
                                  (200, {"result": {"orderId": "cancel-result"}})])
    adapter = _adapter(transport)
    assert adapter.modify_limit(ORDER, quantity=3, price=Decimal("71000")).broker_order_id == "modified-id"
    current = replace(ORDER, broker_order_id="modified-id")
    assert adapter.cancel(current).broker_order_id == "cancel-result"
    first, second = [call.args for call in transport.call_args_list]
    assert first[:2] == ("POST", "/api/v1/orders/opaque-order/modify")
    assert json.loads(first[3]) == {"orderType": "LIMIT", "quantity": "3", "price": "71000"}
    assert second[:2] == ("POST", "/api/v1/orders/modified-id/cancel")
    assert second[3] is None


@pytest.mark.parametrize("settings", [{}, {"mock_enabled": True}, {"scope": SCOPE}])
def test_mock_operations_require_explicit_enablement_and_scope(settings):
    transport = Mock()
    with pytest.raises(OrderBlocked):
        _create(TossOrderAdapter(transport=transport, **settings))
    transport.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"account_seq": 13}, {"account_seq": True}, {"symbol": "000660"},
    {"side": "HOLD"}, {"quantity": True}, {"quantity": 0},
    {"price": Decimal("100.5")}, {"price": Decimal("NaN")},
    {"price": Decimal(999_999)}, {"client_order_id": "contains spaces"},
])
def test_invalid_create_input_never_reaches_transport(invalid):
    transport = Mock()
    with pytest.raises(OrderBlocked):
        _create(_adapter(transport), **invalid)
    transport.assert_not_called()


@pytest.mark.parametrize("order", [replace(ORDER, account_seq=13), replace(ORDER, symbol="000660"),
                                  replace(ORDER, broker_order_id="order/cancel")])
def test_order_mutation_rejects_unscoped_and_unsafe_references(order):
    transport = Mock()
    with pytest.raises(OrderBlocked):
        _adapter(transport).cancel(order)
    transport.assert_not_called()


@pytest.mark.parametrize("reply", [
    (500, {"error": {"message": "sensitive-raw-body"}}),
    (302, None), (200, {"result": {"orderId": "valid", "clientOrderId": "wrong"}}),
    (200, {"result": {"orderId": ""}}), (409, {"error": {"code": "already-processing"}}),
    (422, {"error": {"message": "proxy-generated error with no broker code"}}),
])
def test_uncertain_outcome_latches_adapter_and_never_retries(reply):
    transport = Mock(return_value=reply)
    adapter = _adapter(transport)
    with pytest.raises(OrderUnconfirmed, match="TOSS_ORDER_OUTCOME_UNKNOWN") as error:
        _create(adapter)
    assert "sensitive-raw-body" not in str(error.value)
    with pytest.raises(OrderBlocked):
        adapter.cancel(ORDER)
    transport.assert_called_once()


def test_transport_exception_becomes_unconfirmed_without_exposing_details():
    transport = Mock(side_effect=TimeoutError("private context"))
    adapter = _adapter(transport)
    with pytest.raises(OrderUnconfirmed) as error:
        adapter.modify_limit(ORDER, quantity=2, price=Decimal("70000"))
    assert "private context" not in str(error.value)
    assert error.value.__suppress_context__
    transport.assert_called_once()


def test_interrupted_transport_still_requires_reconciliation():
    transport = Mock(side_effect=KeyboardInterrupt)
    adapter = _adapter(transport)
    with pytest.raises(KeyboardInterrupt):
        _create(adapter)
    with pytest.raises(OrderBlocked, match="RECONCILIATION_REQUIRED"):
        adapter.cancel(ORDER)
    transport.assert_called_once()


def test_documented_rejection_is_not_retried_or_logged_and_duplicate_key_is_blocked():
    transport = Mock(return_value=(422, {"error": {"code": "account-restricted", "message": "private context"}}))
    adapter = _adapter(transport)
    with pytest.raises(OrderRejected) as error:
        _create(adapter)
    assert error.value.status == 422
    assert "private context" not in str(error.value)
    with pytest.raises(OrderBlocked):
        _create(adapter)
    transport.assert_called_once()


@pytest.mark.parametrize("code", ["idempotency-key-conflict", "unexpected-rejection"])
def test_unrecognized_outcome_blocks_other_orders_even_when_http_is_422(code):
    transport = Mock(return_value=(422, {"error": {"code": code}}))
    adapter = _adapter(transport)
    with pytest.raises(OrderUnconfirmed):
        _create(adapter)
    with pytest.raises(OrderBlocked, match="RECONCILIATION_REQUIRED"):
        adapter.cancel(ORDER)
    transport.assert_called_once()
