"""Deterministic daily candles for clearly marked fictional symbols."""

import hashlib
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from toss_trading.domain.market.models import Candle, MarketDataset, MarketSession
from toss_trading.domain.market.quality import dataset_hash, validate_dataset

SEOUL = ZoneInfo("Asia/Seoul")
CENT = Decimal("0.01")


class SyntheticMarketDataProvider:
    def generate(self, *, seed: int, start: date, sessions: int,
                 symbols: tuple[str, ...]) -> MarketDataset:
        if (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**31
                or not 1 <= sessions <= 10_000 or not symbols
                or len(set(symbols)) != len(symbols)
                or any(not symbol.startswith("SYN") or len(symbol) > 32 for symbol in symbols)):
            raise ValueError("invalid synthetic dataset specification")
        days = []
        current = start
        while len(days) < sessions:
            if current.weekday() < 5:
                opens = datetime.combine(current, time(9, 0), tzinfo=SEOUL).astimezone(timezone.utc)
                closes = datetime.combine(current, time(15, 30), tzinfo=SEOUL).astimezone(timezone.utc)
                days.append(MarketSession(current, opens, closes))
            current += timedelta(days=1)
        bars = []
        for session in days:
            for symbol in symbols:
                digest = hashlib.sha256(f"{seed}|{symbol}|{session.session_date.isoformat()}".encode()).digest()
                base = Decimal(5_000 + int.from_bytes(digest[:4], "big") % 50_000) * CENT
                move = Decimal((int.from_bytes(digest[4:6], "big") % 401) - 200) * CENT
                spread = Decimal(1 + int.from_bytes(digest[6:8], "big") % 100) * CENT
                opening = base.quantize(CENT)
                closing = (base + move).quantize(CENT)
                bars.append(Candle(
                    symbol=symbol, session_date=session.session_date,
                    bar_start_at=session.opens_at, bar_end_at=session.closes_at,
                    available_at=session.closes_at + timedelta(minutes=1),
                    open=opening, high=max(opening, closing) + spread,
                    low=min(opening, closing) - spread, close=closing,
                    volume=Decimal(1_000 + int.from_bytes(digest[8:12], "big") % 100_000),
                ))
        dataset = MarketDataset(
            source_kind="SYNTHETIC", source_name="Synthetic daily bars",
            rights_status="SYNTHETIC_ONLY", rights_version="synthetic-v1",
            display_allowed=True, market="KRX", currency="KRW",
            calendar_version="synthetic-weekdays-v1", generator_version="daily-v1",
            seed=seed, corporate_actions_confirmed=True,
            sessions=tuple(days), symbols=symbols, candles=tuple(bars), content_hash="",
        )
        dataset = replace(dataset, content_hash=dataset_hash(dataset))
        validate_dataset(dataset)
        return dataset
