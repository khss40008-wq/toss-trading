from datetime import datetime, timezone

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from toss_trading.api.auth import require_admin
from toss_trading.api.routes.toss_terminal import install_toss_terminal_routes


NOW = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)


class Feed:
    def __init__(self):
        self.calls = []

    def domestic_stocks(self, market):
        self.calls.append(market)
        return [{"symbol": {"KOSPI": "005930", "KOSDAQ": "035900", "KR_ETC": "0800A0"}[market], "name": market}]

    def domestic_prices(self, symbols):
        self.calls.append(symbols)
        return [{"symbol": symbols[0], "currency": "KRW", "lastPrice": "70000",
                 "timestamp": "2026-12-14T09:59:00+09:00"}]

    def daily_candles(self, symbol, *, count):
        self.calls.append((symbol, count))
        return {"candles": [bar(14), bar(11)]}


def bar(day):
    return {"timestamp": f"2026-12-{day}T00:00:00+09:00", "currency": "KRW", "openPrice": "65000",
            "highPrice": "70500", "lowPrice": "64500", "closePrice": "70000", "volume": "8"}


def client(feed):
    app = FastAPI()
    def reject(_):
        raise HTTPException(401)
    app.state.auth_reader = reject
    router = APIRouter()
    install_toss_terminal_routes(router, feed, now=lambda: NOW)
    app.include_router(router)
    return app, TestClient(app)


def test_routes_require_admin_and_disabled_feed_cannot_supply_data():
    app, http = client(None)
    assert http.get("/toss-terminal/quote/005930").status_code == 401
    app.dependency_overrides[require_admin] = lambda: None
    assert http.get("/toss-terminal").json() == {"enabled": False}
    assert http.get("/toss-terminal/quote/005930").status_code == 503


def test_catalogue_and_market_reads_are_allowlisted_and_bounded():
    feed = Feed()
    app, http = client(feed)
    app.dependency_overrides[require_admin] = lambda: None
    for _ in range(2):
        assert http.get("/toss-terminal/stocks").json()[0] == {
            "symbol": "005930", "name": "KOSPI", "market": "KOSPI"}
    assert http.get("/toss-terminal/quote/invalid-symbol").status_code == 422
    quote = http.get("/toss-terminal/quote/005930")
    assert quote.headers["cache-control"] == "no-store"
    assert quote.json() == {"symbol": "005930", "price": "70000", "observed_at": "2026-12-14T09:59:00+09:00",
                            "checked_at": NOW.isoformat(), "stale": True}
    assert [item["as_of"][:10] for item in http.get("/toss-terminal/candles/005930").json()] == [
        "2026-12-11", "2026-12-14"]
    assert feed.calls == ["KOSPI", "KOSDAQ", "KR_ETC", ("005930",), ("005930", 200)]


def test_duplicate_or_future_bars_and_upstream_quote_failure_do_not_return_data():
    feed = Feed()
    app, http = client(feed)
    app.dependency_overrides[require_admin] = lambda: None
    for rows in ([bar(11), bar(11)], [bar(15)]):
        feed.daily_candles = lambda symbol, count, rows=rows: {"candles": rows}
        assert http.get("/toss-terminal/candles/005930").status_code == 503
    feed.domestic_prices = lambda _: []
    assert http.get("/toss-terminal/quote/005930").status_code == 503
