from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from toss_trading.adapters.persistence.models import strategy_definition
from toss_trading.adapters.toss.probe import DomesticQuote
from toss_trading.adapters.toss.read_client import Credentials
from toss_trading.admin import bootstrap_admin
from toss_trading.api import main
from toss_trading.api.routes import toss_accounts
from toss_trading.application.settings import Settings
from toss_trading.application.toss_paper import MarketSample, PreviewResult
from toss_trading.domain.paper.quote_execution import QuoteDecision
from toss_trading.domain.risk.dry_run import TradingWindow


def test_toss_order_history_requires_operator_session_and_selected_account(migrated_schema, monkeypatch):
    engine, _ = migrated_schema
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    account_calls = []

    class FakeToss:
        def __init__(self, _credentials):
            pass

        def accounts(self):
            return [{"accountType": "BROKERAGE", "accountSeq": value} for value in (31, 79)]

        def open_orders(self, account):
            account_calls.append(("OPEN", account))
            return {"orders": [], "hasNext": False, "nextCursor": None}

        def orders(self, account, *, group, first_day, last_day):
            account_calls.append((group, account))
            assert (last_day - first_day).days == 6
            return {"orders": [], "hasNext": False, "nextCursor": None}

    view_type = toss_accounts.AccountView
    monkeypatch.setattr(toss_accounts, "AccountView", lambda feed: view_type(feed, clock=count(0, 2).__next__))
    monkeypatch.setattr(main, "TossReadClient", FakeToss)
    settings = Settings(engine.url, origin, False, Credentials("fake-id", "fake-secret"))
    path = "/api/v1/toss-accounts/orders"
    with TestClient(main.create_app(settings)) as client:
        assert client.post(path, json={}).status_code == 401
        pre = client.get("/api/v1/session/csrf").json()["csrf_token"]
        login = client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": pre},
                            json={"username": "admin", "password": password})
        headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf_token"]}
        assert client.post(path, json={}).status_code == 403
        assert client.post(path, headers={**headers, "Origin": "https://invalid.example"}, json={}).status_code == 403
        assert client.post(path, headers=headers, json={"account_seq": 79}).status_code == 422
        assert client.post(path, headers=headers, json={"key": "0" * 64}).status_code == 423
        choices = client.post(path, headers=headers, json={}).json()
        assert len(choices["accounts"]) == 2 and choices["orders"] is None
        assert not account_calls
        chosen = client.post(path, headers=headers, json={"key": choices["accounts"][1]["key"]})
        assert chosen.status_code == 200
        assert chosen.headers["Cache-Control"] == "no-store"
        assert account_calls == [("OPEN", 79), ("CLOSED", 79)]


def test_toss_paper_requires_admin_and_csrf_and_returns_only_preview(migrated_schema, monkeypatch):
    engine, _ = migrated_schema
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    quote = DomesticQuote("005930", datetime.now(timezone.utc) - timedelta(seconds=1), Decimal(69000))
    calls = []

    class Preview:
        def __init__(self, client):
            pass

        def check(self, *args):
            calls.append(args)
            return PreviewResult(quote, QuoteDecision("PREVIEW_STARTED"), quote.observed_at)

    monkeypatch.setattr(main, "TossPaperPreview", Preview)
    settings = Settings(engine.url, origin, False, Credentials("fake-id", "fake-secret"))
    with TestClient(main.create_app(settings)) as client:
        url = "/api/v1/toss-paper"
        accounts_url = "/api/v1/toss-accounts"
        body = {"symbol": "005930", "side": "BUY", "limit_price": "70000"}
        assert client.get(url).status_code == 401
        assert client.get(accounts_url).status_code == 401
        assert client.post(f"{accounts_url}/overview", json={}).status_code == 401
        assert client.post(f"{url}/preview", json=body).status_code == 401
        pre = client.get("/api/v1/session/csrf").json()["csrf_token"]
        login = client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": pre},
                            json={"username": "admin", "password": password})
        status = client.get(url)
        assert status.json() == {"enabled": True}
        assert status.headers["Cache-Control"] == "no-store"
        assert client.get(accounts_url).json() == {"enabled": True}
        assert client.post(f"{accounts_url}/overview", json={}).status_code == 403
        assert client.post(f"{url}/preview", json=body).status_code == 403
        headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf_token"]}
        assert client.post(f"{url}/preview", headers=headers, json={**body, "account_seq": 1}).status_code == 422
        assert not calls
        result = client.post(f"{url}/preview", headers=headers, json=body)
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "no-store"
        data = result.json()
        assert data == {"mode": "PAPER_PREVIEW", "source": "TOSS", "symbol": "005930",
                        "last_price": "69000", "observed_at": quote.observed_at.isoformat(),
                        "started_at": quote.observed_at.isoformat(), "decision": "PREVIEW_STARTED",
                        "simulated_price": None, "preview_token": data["preview_token"]}
        started = data["started_at"]
        follow_up = {**body, "started_at": started, "preview_token": data["preview_token"]}
        assert client.post(f"{url}/preview", headers=headers, json={**body, "started_at": started}).status_code == 423
        assert client.post(f"{url}/preview", headers=headers, json={**follow_up, "limit_price": "80000"}).status_code == 423
        assert calls == [("005930", "BUY", Decimal(70000), None)]
        assert client.post(f"{url}/preview", headers=headers, json=follow_up).status_code == 200
        assert calls[-1] == ("005930", "BUY", Decimal(70000), quote.observed_at)


@pytest.mark.parametrize("migrated_schema", [False], indirect=True)
def test_toss_order_api_uses_server_quotes_and_persists_idempotency(migrated_schema, monkeypatch):
    engine, _ = migrated_schema
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    strategy_id = uuid4()
    with engine.begin() as conn:
        conn.execute(strategy_definition.insert().values(
            id=strategy_id, slug="paper-api-test", display_name="Paper API", kind="REFERENCE", status="ACTIVE"))
    quotes = []

    class Preview:
        def __init__(self, client):
            pass

        def observe(self, symbol):
            now = datetime.now(timezone.utc)
            quotes.append(symbol)
            return MarketSample(DomesticQuote(symbol, now, Decimal(69000)),
                                TradingWindow(now - timedelta(hours=1), now + timedelta(hours=1), True), now)

    monkeypatch.setattr(main, "TossPaperPreview", Preview)
    settings = Settings(engine.url, origin, False, Credentials("fake-id", "fake-secret"))
    with TestClient(main.create_app(settings)) as client:
        token = client.get("/api/v1/session/csrf").json()["csrf_token"]
        login = client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": token},
                            json={"username": "admin", "password": password})
        headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf_token"]}

        def post(path, key, data=None):
            return client.post(f"/api/v1{path}", headers={**headers, "Idempotency-Key": key}, json=data)

        account = post("/paper/accounts", "account", {
            "strategy_id": str(strategy_id), "initial_cash": "200000", "mode": "TOSS_PAPER"})
        assert account.status_code == 201
        account_id = account.json()["id"]
        assert client.get("/api/v1/paper/accounts").json()["items"] == []
        assert post("/risk/policies", "policy", {
            "account_id": account_id, "allowed_symbols": ["005930"], "max_order_amount": "100000",
            "max_position_amount": "180000", "max_positions": 2, "stale_data_limit": 30,
        }).status_code == 201

        url = f"/toss-paper/accounts/{account_id}/orders"
        terms = {"symbol": "005930", "side": "BUY", "limit_price": "70000", "quantity": 1}
        assert post(url, "order", {**terms, "last_price": "1"}).status_code == 422
        response = post(url, "order", terms)
        assert response.status_code == 201
        assert post(url, "order", terms).json() == response.json()
        assert post(url, "order", {**terms, "quantity": 2}).status_code == 409
        assert quotes == ["005930"]
        order_id = response.json()["id"]
        checked = f"/toss-paper/orders/{order_id}/check"
        assert post(checked, "check").json()["status"] == "FILLED"
        assert post(checked, "other-check").json()["status"] == "FILLED"
        assert quotes == ["005930", "005930"]
        cash = client.get(f"/api/v1/paper/accounts/{account_id}").json()
        assert cash["cash"] == "129965" and cash["reserved_cash"] == "0"
        listed = client.get(f"/api/v1/paper/orders?mode=TOSS_PAPER&account_id={account_id}").json()
        assert listed["items"][0]["symbol"] == "005930"
