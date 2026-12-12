from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from toss_trading.adapters.persistence.models import toss_daily_snapshot
from toss_trading.adapters.persistence.toss_history import (
    StoragePolicy, collect_and_store_daily, load_daily_snapshot, purge_expired_snapshots,
    store_daily_snapshot,
)
from toss_trading.adapters.toss.daily_history import TossDailyBar, TossDailyHistory


def test_quote_history_requires_storage_grant_and_expires(migrated_schema):
    engine, _ = migrated_schema
    now = datetime.now(timezone.utc)
    kst = timezone(timedelta(hours=9))
    day = date(2026, 3, 25)
    timestamp = datetime(2026, 3, 25, tzinfo=kst)
    price = Decimal("100.000000000001")
    history = TossDailyHistory("005930", now, (
        TossDailyBar(day, timestamp, price, price, price, price, Decimal("4.25")),
    ))
    denied = StoragePolicy("fixture-rights", allow_storage=False, expires_at=now + timedelta(days=1))
    with pytest.raises(PermissionError):
        store_daily_snapshot(engine, history, denied, now=now)
    with pytest.raises(PermissionError):
        collect_and_store_daily(engine, None, "005930", sessions=(day,), policy=denied)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(toss_daily_snapshot)) == 0
    allowed = StoragePolicy("fixture-rights", allow_storage=True, expires_at=now + timedelta(days=1))
    snapshot_id = store_daily_snapshot(engine, history, allowed, now=now)
    assert store_daily_snapshot(engine, history, allowed, now=now) == snapshot_id
    assert load_daily_snapshot(engine, snapshot_id, allowed, now=now) == history
    forged = uuid4()
    with engine.begin() as conn:
        original = conn.execute(select(toss_daily_snapshot).where(
            toss_daily_snapshot.c.id == snapshot_id)).one()
        conn.execute(toss_daily_snapshot.insert().values(
            **{**original._mapping, "id": forged, "capture_hash": "a" * 64,
               "collected_at": now - timedelta(seconds=5)}))
    with pytest.raises(ValueError, match="integrity"):
        load_daily_snapshot(engine, forged, allowed, now=now)
    with pytest.raises(PermissionError):
        load_daily_snapshot(engine, snapshot_id, allowed, now=allowed.expires_at)
    with pytest.raises(PermissionError):
        load_daily_snapshot(engine, snapshot_id, denied, now=now)
    assert purge_expired_snapshots(engine, now=now) == 0
    assert purge_expired_snapshots(engine, now=allowed.expires_at) == 2
