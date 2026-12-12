from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from toss_trading.domain.risk.policy import (
    MarketEvidence, OrderExposure, RiskPolicy, assess_order,
)


NOW = datetime(2026, 1, 5, 7, 0, tzinfo=timezone.utc)


def _policy():
    return RiskPolicy(1, ("SYN001",), Decimal("1000"),
                      Decimal("2000"), 1, 300, NOW - timedelta(hours=1))


def _market():
    return MarketEvidence("SYN001", "SYNTHETIC", "SYNTHETIC_ONLY",
                          "OK", NOW - timedelta(seconds=30), Decimal("100"))


def _exposure():
    return OrderExposure("READY", "OK", "BUY", "SYN001", Decimal("2"),
                         Decimal("100"), Decimal("1000"), Decimal("0"),
                         Decimal("0"), Decimal("0"), 0)


def test_missing_policy_and_untrusted_or_stale_data_block():
    assert assess_order(None, _market(), _exposure(), NOW).code == "POLICY_MISSING"
    assert assess_order(_policy(), replace(_market(), source_kind="BROKER"),
                        _exposure(), NOW).code == "DATA_RIGHTS_BLOCKED"
    assert assess_order(_policy(), replace(_market(), available_at=NOW - timedelta(seconds=301)),
                        _exposure(), NOW).code == "DATA_STALE"
    assert assess_order(_policy(), replace(_market(), quality_status="GAP"),
                        _exposure(), NOW).code == "DATA_QUALITY_BLOCKED"


def test_cash_position_order_and_symbol_limits_block():
    assert assess_order(_policy(), _market(), replace(_exposure(), available_cash=Decimal("100")),
                        NOW).code == "INSUFFICIENT_CASH"
    assert assess_order(_policy(), _market(), replace(_exposure(), quantity=Decimal("11")),
                        NOW).code == "ORDER_LIMIT"
    assert assess_order(_policy(), _market(), replace(_exposure(), position_value=Decimal("1900")),
                        NOW).code == "POSITION_LIMIT"
    assert assess_order(_policy(), _market(), replace(_exposure(), position_count=1),
                        NOW).code == "POSITION_COUNT_LIMIT"
    assert assess_order(_policy(), replace(_market(), symbol="OTHER"),
                        replace(_exposure(), symbol="OTHER"), NOW).code == "SYMBOL_BLOCKED"


def test_emergency_stop_and_recovery_pause_block():
    assert assess_order(_policy(), _market(), replace(_exposure(), account_status="EMERGENCY_STOP"),
                        NOW).code == "ACCOUNT_STOPPED"
    assert assess_order(_policy(), _market(), replace(_exposure(), recovery_state="PAUSED_RECOVERY"),
                        NOW).code == "RECOVERY_PAUSED"
    assert assess_order(_policy(), _market(), _exposure(), NOW).allowed
