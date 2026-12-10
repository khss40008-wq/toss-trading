"""Immutable daily market snapshots with explicit synthetic provenance."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class MarketSession:
    session_date: date
    opens_at: datetime
    closes_at: datetime
    status: str = "OPEN"


@dataclass(frozen=True)
class Candle:
    symbol: str
    session_date: date
    bar_start_at: datetime
    bar_end_at: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quality_status: str = "OK"


@dataclass(frozen=True)
class MarketDataset:
    source_kind: str
    source_name: str
    rights_status: str
    rights_version: str
    display_allowed: bool
    market: str
    currency: str
    calendar_version: str
    generator_version: str
    seed: int
    corporate_actions_confirmed: bool
    sessions: tuple[MarketSession, ...]
    symbols: tuple[str, ...]
    candles: tuple[Candle, ...]
    content_hash: str
