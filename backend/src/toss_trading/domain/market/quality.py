"""Fail-closed dataset validation before strategy or Paper use."""

import hashlib
import json
from datetime import timezone
from decimal import Decimal

from toss_trading.domain.decimal_utils import canonical_decimal
from toss_trading.domain.market.models import MarketDataset


class DataQualityError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _utc(value) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def dataset_hash(dataset: MarketDataset) -> str:
    """Canonical bytes independent of locale, newline style and OS timezone."""
    payload = {
        "source_kind": dataset.source_kind,
        "source_name": dataset.source_name,
        "rights_status": dataset.rights_status,
        "rights_version": dataset.rights_version,
        "display_allowed": dataset.display_allowed,
        "market": dataset.market,
        "currency": dataset.currency,
        "calendar_version": dataset.calendar_version,
        "generator_version": dataset.generator_version,
        "seed": dataset.seed,
        "corporate_actions_confirmed": dataset.corporate_actions_confirmed,
        "symbols": list(dataset.symbols),
        "sessions": [
            {"date": item.session_date.isoformat(), "opens_at": _utc(item.opens_at),
             "closes_at": _utc(item.closes_at), "status": item.status}
            for item in dataset.sessions
        ],
        "candles": [
            {"symbol": bar.symbol, "date": bar.session_date.isoformat(),
             "bar_start_at": _utc(bar.bar_start_at), "bar_end_at": _utc(bar.bar_end_at),
             "available_at": _utc(bar.available_at), "open": canonical_decimal(bar.open),
             "high": canonical_decimal(bar.high), "low": canonical_decimal(bar.low),
             "close": canonical_decimal(bar.close), "volume": canonical_decimal(bar.volume),
             "quality_status": bar.quality_status}
            for bar in dataset.candles
        ],
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def validate_dataset(dataset: MarketDataset) -> None:
    if (dataset.source_kind != "SYNTHETIC" or dataset.rights_status != "SYNTHETIC_ONLY"
            or not dataset.display_allowed or not dataset.rights_version):
        raise DataQualityError("RIGHTS_UNCONFIRMED")
    if not dataset.corporate_actions_confirmed:
        raise DataQualityError("CORPORATE_ACTION_UNCONFIRMED")
    if dataset.market != "KRX" or dataset.currency != "KRW" or not dataset.calendar_version:
        raise DataQualityError("INVALID_PROVENANCE")
    if not dataset.symbols or len(set(dataset.symbols)) != len(dataset.symbols):
        raise DataQualityError("INVALID_PROVENANCE")
    sessions = {}
    previous_session = None
    for item in dataset.sessions:
        if item.session_date in sessions or (previous_session is not None and item.session_date <= previous_session):
            raise DataQualityError("OUT_OF_ORDER")
        if (item.status != "OPEN" or item.session_date.weekday() >= 5
                or item.opens_at.tzinfo is None or item.closes_at.tzinfo is None
                or item.opens_at >= item.closes_at):
            raise DataQualityError("INVALID_SESSION")
        sessions[item.session_date] = item
        previous_session = item.session_date
    if not sessions:
        raise DataQualityError("MISSING_BAR")
    seen = set()
    last_date_by_symbol = {}
    for bar in dataset.candles:
        key = (bar.symbol, bar.session_date)
        if key in seen:
            raise DataQualityError("DUPLICATE_BAR")
        seen.add(key)
        prior = last_date_by_symbol.get(bar.symbol)
        if prior is not None and bar.session_date <= prior:
            raise DataQualityError("OUT_OF_ORDER")
        last_date_by_symbol[bar.symbol] = bar.session_date
        session = sessions.get(bar.session_date)
        if bar.symbol not in dataset.symbols or session is None:
            raise DataQualityError("INVALID_PROVENANCE")
        if (bar.quality_status != "OK" or not all(isinstance(value, Decimal) and value.is_finite()
                                                   for value in (bar.open, bar.high, bar.low, bar.close, bar.volume))
                or min(bar.open, bar.high, bar.low, bar.close) <= 0 or bar.volume < 0
                or bar.high < max(bar.open, bar.close) or bar.low > min(bar.open, bar.close)):
            raise DataQualityError("INVALID_BAR")
        if (bar.bar_start_at.tzinfo is None or bar.bar_end_at.tzinfo is None
                or bar.available_at.tzinfo is None or bar.bar_start_at != session.opens_at
                or bar.bar_end_at != session.closes_at or bar.available_at <= bar.bar_end_at):
            raise DataQualityError("FUTURE_LEAK")
    expected = {(symbol, day) for symbol in dataset.symbols for day in sessions}
    if seen != expected:
        raise DataQualityError("MISSING_BAR")
    if dataset_hash(dataset) != dataset.content_hash:
        raise DataQualityError("HASH_MISMATCH")
