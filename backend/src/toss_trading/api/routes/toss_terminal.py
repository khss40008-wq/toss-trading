"""Read-only Toss market display. Quotes and candles never enter the ledger or database."""

import re
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from typing import Annotated, Callable, Iterator

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from toss_trading.adapters.toss.daily_history import HistoryError, parse_daily_bar
from toss_trading.adapters.toss.probe import ProbeBlocked, validate_domestic_quote
from toss_trading.adapters.toss.read_client import BrokerError, TossReadClient
from toss_trading.api.auth import require_admin


DomesticSymbol = Annotated[str, Path(pattern=r"^[A-Z0-9]{6}$")]
_KST = timezone(timedelta(hours=9))


def install_toss_terminal_routes(router: APIRouter, feed: TossReadClient | None, *,
                                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
    terminal = APIRouter(prefix="/toss-terminal", dependencies=[Depends(require_admin)])
    catalogs: dict[str, tuple[float, list[dict[str, str]]]] = {}
    catalog_lock = Lock()
    next_catalog_call = 0.0
    read_slots = BoundedSemaphore(3)

    def provider(response: Response) -> Iterator[TossReadClient]:
        response.headers["Cache-Control"] = "no-store"
        if feed is None:
            raise HTTPException(503, "Toss market data is disabled")
        if not read_slots.acquire(blocking=False):
            raise HTTPException(429, "Toss market reads are busy")
        try:
            yield feed
        finally:
            read_slots.release()

    def unavailable(error: Exception) -> HTTPException:
        if isinstance(error, BrokerError) and error.status == 429:
            return HTTPException(429, "Toss market requests temporarily limited")
        return HTTPException(503, "Toss market data unavailable")

    @terminal.get("")
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": feed is not None}

    @terminal.get("/stocks")
    def stocks(client: Annotated[TossReadClient, Depends(provider)]):
        nonlocal next_catalog_call
        if not catalog_lock.acquire(blocking=False):
            raise HTTPException(429, "Toss stock catalogue is refreshing")
        try:
            entries = []
            symbols = set()
            for market in ("KOSPI", "KOSDAQ", "KR_ETC"):
                expires, rows = catalogs.get(market, (0.0, []))
                if monotonic() >= expires:
                    sleep(max(0.0, next_catalog_call - monotonic()))
                    next_catalog_call = monotonic() + 1.1
                    try:
                        rows = _catalog_rows(client.domestic_stocks(market), market)
                    except (BrokerError, ValueError) as error:
                        raise unavailable(error) from None
                    catalogs[market] = (monotonic() + 86_400, rows)
                for row in rows:
                    if row["symbol"] in symbols:
                        raise HTTPException(503, "Toss stock catalogue contains duplicate symbols")
                    symbols.add(row["symbol"])
                    entries.append(row)
            return sorted(entries, key=lambda item: item["symbol"])
        finally:
            catalog_lock.release()

    @terminal.get("/quote/{symbol}")
    def quote(symbol: DomesticSymbol, client: Annotated[TossReadClient, Depends(provider)]):
        try:
            rows = client.domestic_prices((symbol,))
            checked_at = now()
            latest = validate_domestic_quote(rows, symbol, checked_at)
        except (BrokerError, ProbeBlocked) as error:
            raise unavailable(error) from None
        return {"symbol": latest.symbol, "price": format(latest.price, "f"),
                "observed_at": latest.observed_at.isoformat(), "checked_at": checked_at.isoformat(),
                "stale": checked_at - latest.observed_at > timedelta(seconds=30)}

    @terminal.get("/candles/{symbol}")
    def candles(symbol: DomesticSymbol, client: Annotated[TossReadClient, Depends(provider)]):
        try:
            rows = client.daily_candles(symbol, count=200).get("candles")
            if not isinstance(rows, list) or len(rows) > 200:
                raise HistoryError("CANDLE_INVALID")
            bars = [parse_daily_bar(row) for row in rows]
            dates = {bar.session_date for bar in bars}
            if len(dates) != len(bars) or any(day > now().astimezone(_KST).date() for day in dates):
                raise HistoryError("CANDLE_INVALID")
        except (BrokerError, HistoryError) as error:
            raise unavailable(error) from None
        return [{"as_of": bar.source_timestamp.isoformat(), "open": format(bar.open, "f"),
                 "high": format(bar.high, "f"), "low": format(bar.low, "f"),
                 "close": format(bar.close, "f"), "volume": format(bar.volume, "f")}
                for bar in sorted(bars, key=lambda bar: bar.session_date)]

    router.include_router(terminal)


def _catalog_rows(payload: list, market: str) -> list[dict[str, str]]:
    entries = []
    for row in payload:
        if not isinstance(row, dict):
            raise ValueError
        symbol, name = row.get("symbol"), row.get("name")
        if (not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{6}", symbol)
                or not isinstance(name, str) or not name.strip() or len(name) > 256):
            raise ValueError
        entries.append({"symbol": symbol, "name": name, "market": market})
    return entries
