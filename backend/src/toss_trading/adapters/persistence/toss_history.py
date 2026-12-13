"""Store raw, unadjusted broker captures outside the synthetic data schema."""

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import toss_daily_snapshot
from toss_trading.adapters.toss.daily_history import (
    DailyFeed, TossDailyHistory, collect_daily_history, parse_daily_bar,
)
from toss_trading.adapters.toss.read_client import _check_symbol
from toss_trading.domain.decimal_utils import canonical_decimal


@dataclass(frozen=True)
class StoragePolicy:
    rights_version: str
    allow_storage: bool
    expires_at: datetime

    def require_storage(self, now: datetime) -> None:
        if (self.allow_storage is not True or not self.rights_version.strip()
                or len(self.rights_version) > 128 or self.expires_at.utcoffset() is None
                or now.utcoffset() is None or self.expires_at <= now):
            raise PermissionError("Toss data storage rights are unavailable")


def _digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _capture_hash(content_hash: str, collected_at: datetime,
                  rights_version: str, retention_until: datetime) -> str:
    return _digest([content_hash, collected_at.astimezone(timezone.utc).isoformat(),
                    rights_version, retention_until.astimezone(timezone.utc).isoformat()])


def _encode(history: TossDailyHistory) -> list[dict]:
    return [
        {"timestamp": item.source_timestamp.isoformat(), "currency": "KRW",
         "openPrice": canonical_decimal(item.open), "highPrice": canonical_decimal(item.high),
         "lowPrice": canonical_decimal(item.low), "closePrice": canonical_decimal(item.close),
         "volume": canonical_decimal(item.volume)}
        for item in history.candles
    ]


def _decode(symbol: str, collected_at: datetime, source: list[dict]) -> TossDailyHistory:
    _check_symbol(symbol)
    candles = tuple(parse_daily_bar(value) for value in source)
    cutoff = collected_at.astimezone(timezone(timedelta(hours=9))).date()
    if (not candles or candles[-1].session_date >= cutoff
            or any(first.session_date >= second.session_date for first, second in zip(candles, candles[1:]))):
        raise ValueError("invalid Toss history snapshot")
    return TossDailyHistory(symbol, collected_at, candles)


def store_daily_snapshot(engine: Engine, history: TossDailyHistory, policy: StoragePolicy, *,
                         now: datetime | None = None) -> UUID:
    now = now if now is not None else datetime.now(timezone.utc)
    policy.require_storage(now)
    collected_at = history.collected_at
    if collected_at.utcoffset() is None or collected_at > now:
        raise ValueError("invalid collection time")
    candles = _encode(history)
    if _decode(history.symbol, collected_at, candles) != history:
        raise ValueError("history representation does not match source")
    content_hash = _digest({"symbol": history.symbol, "adjusted": False, "candles": candles})
    capture_hash = _capture_hash(content_hash, collected_at, policy.rights_version, policy.expires_at)
    with engine.begin() as conn:
        inserted = conn.scalar(insert(toss_daily_snapshot).values(
            id=uuid4(), capture_hash=capture_hash, content_hash=content_hash, symbol=history.symbol,
            collected_at=collected_at, rights_version=policy.rights_version,
            retention_until=policy.expires_at, candles_json=candles,
        ).on_conflict_do_nothing(index_elements=[toss_daily_snapshot.c.capture_hash])
            .returning(toss_daily_snapshot.c.id))
        if inserted is not None:
            return inserted
        return conn.execute(select(toss_daily_snapshot.c.id).where(
            toss_daily_snapshot.c.capture_hash == capture_hash)).scalar_one()


def load_daily_snapshot(engine: Engine, snapshot_id: UUID, policy: StoragePolicy, *,
                        now: datetime | None = None) -> TossDailyHistory:
    now = now if now is not None else datetime.now(timezone.utc)
    policy.require_storage(now)
    with engine.connect() as conn:
        row = conn.execute(select(toss_daily_snapshot).where(
            toss_daily_snapshot.c.id == snapshot_id)).one_or_none()
    if row is None:
        raise LookupError("Toss history snapshot not found")
    if row.rights_version != policy.rights_version or row.retention_until <= now:
        raise PermissionError("Toss history snapshot rights are unavailable")
    if (_digest({"symbol": row.symbol, "adjusted": False, "candles": row.candles_json}) != row.content_hash
            or _capture_hash(row.content_hash, row.collected_at, row.rights_version,
                             row.retention_until) != row.capture_hash
            or row.collected_at > now):
        raise ValueError("Toss history snapshot integrity check failed")
    return _decode(row.symbol, row.collected_at, row.candles_json)


def collect_and_store_daily(engine: Engine, feed: DailyFeed, symbol: str, *,
                            sessions: tuple[date, ...], policy: StoragePolicy,
                            max_pages: int = 20) -> UUID:
    started = datetime.now(timezone.utc)
    policy.require_storage(started)
    history = collect_daily_history(feed, symbol, sessions=sessions, collected_at=started,
                                    max_pages=max_pages)
    completed = datetime.now(timezone.utc)
    return store_daily_snapshot(engine, replace(history, collected_at=completed), policy, now=completed)


def purge_expired_snapshots(engine: Engine, *, now: datetime | None = None) -> int:
    cutoff = now if now is not None else datetime.now(timezone.utc)
    if cutoff.utcoffset() is None:
        raise ValueError("invalid retention cutoff")
    with engine.begin() as conn:
        return conn.execute(delete(toss_daily_snapshot).where(
            toss_daily_snapshot.c.retention_until <= cutoff)).rowcount
