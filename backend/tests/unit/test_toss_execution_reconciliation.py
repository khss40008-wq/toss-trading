from decimal import Decimal

import pytest

from toss_trading.domain.risk.execution_reconciliation import (
    LedgerExecution, OrderReference, reconcile_execution,
)


ORDER = OrderReference("broker-id", "005930", "BUY", 5, Decimal(70000))
REPORT = {"orderId": "broker-id", "symbol": "005930", "side": "BUY", "orderType": "LIMIT",
          "currency": "KRW", "quantity": "5", "price": "70000", "status": "PARTIAL_FILLED",
          "execution": {"filledQuantity": "3", "filledAmount": "210000", "commission": "105", "tax": "0"}}


def _fill(key, quantity, gross, fee, tax=0):
    return LedgerExecution(key, quantity, Decimal(gross), Decimal(fee), Decimal(tax))


def test_fill_total_must_match_broker_quantity_cash_and_costs():
    fills = (_fill("one", 1, 70000, 35), _fill("two", 2, 140000, 70))
    assert reconcile_execution(ORDER, REPORT, fills).code == "MATCHED"
    assert reconcile_execution(ORDER, REPORT, fills[:1]).code == "FILLED_QUANTITY_MISMATCH"
    assert reconcile_execution(ORDER, REPORT, (fills[0], _fill("two", 2, 139999, 70))).code == "FILLED_AMOUNT_MISMATCH"
    assert reconcile_execution(ORDER, REPORT, (fills[0], _fill("two", 2, 140000, 69))).code == "COST_MISMATCH"
    assert reconcile_execution(ORDER, REPORT, (fills[0], _fill("one", 2, 140000, 70))).code == "LEDGER_INVALID"


@pytest.mark.parametrize("problem", [
    {"orderId": "other"}, {"currency": "USD"}, {"quantity": "7"}, {"price": "80000"},
    {"status": "FILLED"}, {"execution": {"filledQuantity": "6"}},
])
def test_wrong_identity_and_impossible_totals_are_rejected(problem):
    assert reconcile_execution(ORDER, {**REPORT, **problem}, ()).code in {"ORDER_MISMATCH", "BROKER_DATA_INVALID"}


def test_missing_costs_cannot_confirm_a_fill_but_zero_fill_can_match():
    fills = (_fill("one", 3, 210000, 105),)
    no_fee_yet = {**REPORT["execution"], "commission": None}
    assert reconcile_execution(ORDER, {**REPORT, "execution": no_fee_yet}, fills).code == "BROKER_TOTALS_PENDING"
    unfilled = {"filledQuantity": "0", "filledAmount": None, "commission": None, "tax": None}
    assert reconcile_execution(ORDER, {**REPORT, "status": "PENDING", "execution": unfilled}, ()).code == "MATCHED"


def test_identical_wrong_totals_are_rejected_by_original_limit_price():
    fills = (_fill("one", 3, 210003, 105),)
    too_expensive = {**REPORT["execution"], "filledAmount": "210003"}
    assert reconcile_execution(ORDER, {**REPORT, "execution": too_expensive}, fills).code == "LIMIT_PRICE_VIOLATION"
