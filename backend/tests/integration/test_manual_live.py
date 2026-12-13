from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from secrets import token_urlsafe
from unittest.mock import Mock

from fastapi.testclient import TestClient

from toss_trading.adapters.toss.live_orders import TossLiveOrders
from toss_trading.adapters.toss.probe import DomesticQuote
from toss_trading.adapters.toss.read_client import Credentials
from toss_trading.admin import bootstrap_admin
from toss_trading.api import main
from toss_trading.application.manual_live import ManualLive
from toss_trading.application.settings import Settings
from toss_trading.application.toss_paper import MarketSample
from toss_trading.domain.risk.dry_run import TradingWindow

ORIGIN = "http://localhost"
NOW = datetime(2026, 3, 25, 1, tzinfo=timezone.utc)
TERMS = {"symbol": "005930", "side": "BUY", "quantity": 1, "limit_price": "70000",
         "order_cap": "75000", "domestic_cap": "1000000", "loss_cap": "75000", "fee_buffer": "500"}


def _request_fixture(migrated_schema, monkeypatch, *, enabled):
    engine, _ = migrated_schema
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    reader = Mock()
    reader.accounts.return_value = [{"accountType": "BROKERAGE", "accountSeq": 31, "accountNo": "1234567890"}]
    reader.holdings.return_value = {"items": [], "marketValue": {"amount": {"krw": "0"}}}
    reader.buying_power_krw.return_value = {"currency": "KRW", "cashBuyingPower": "1000000"}
    reader.open_orders.return_value = reader.orders.return_value = {"orders": [], "hasNext": False, "nextCursor": None}
    reader._access_token.return_value.value = "fake-token"
    market = Mock()
    market.observe.return_value = MarketSample(DomesticQuote("005930", NOW, Decimal(70000)),
                                               TradingWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1), True), NOW)

    def wire(method, path, headers, body):
        assert (method, path) == ("POST", "/api/v1/orders")
        assert headers["X-Tossinvest-Account"] == "31"
        assert json.loads(body)["symbol"] == "005930"
        return 200, {"result": {"clientOrderId": json.loads(body)["clientOrderId"], "orderId": "receipt"}}

    transport = Mock(side_effect=wire)

    def setup(engine, client, market_arg, *, live_enabled):
        return ManualLive(engine, reader, market, live_enabled=live_enabled, clock=lambda: NOW,
                          create_gateway=lambda *args, **kw: TossLiveOrders(*args, transport=transport, **kw))

    monkeypatch.setattr(main, "ManualLive", setup)
    settings = Settings(engine.url, ORIGIN, False, Credentials("fake-id", "fake-secret"), enabled)
    return TestClient(main.create_app(settings)), password, reader, transport


def _login(client, password):
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    auth = client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token},
                       json={"username": "admin", "password": password})
    assert auth.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": auth.json()["csrf_token"], "Idempotency-Key": "test-1"}


def _confirmation(preview):
    return {key: preview[key] for key in ("issued_at", "ticket", "terms")} | {"confirmation": "실주문 전송"}


def test_read_only_mode_does_not_issue_a_live_ticket_or_read_account(migrated_schema, monkeypatch):
    client, password, reader, transport = _request_fixture(migrated_schema, monkeypatch, enabled=False)
    with client:
        assert client.post("/api/v1/toss-manual/preview", json=TERMS).status_code == 401
        headers = _login(client, password)
        assert client.get("/api/v1/toss-manual").json() == {"enabled": False, "ready": False}
        assert client.post("/api/v1/toss-manual/preview", json=TERMS, headers=headers).status_code == 423
    reader.accounts.assert_not_called()
    transport.assert_not_called()


def test_only_explicit_unchanged_confirmation_can_send_once(migrated_schema, monkeypatch):
    client, password, _, transport = _request_fixture(migrated_schema, monkeypatch, enabled=True)
    with client:
        headers = _login(client, password)
        preview = client.post("/api/v1/toss-manual/preview", json=TERMS, headers=headers)
        assert preview.status_code == 200 and preview.headers["Cache-Control"] == "no-store"
        assert preview.json()["account_label"] == "••••7890" and "1234567890" not in preview.text
        submit = _confirmation(preview.json())
        route = "/api/v1/toss-manual/submit"
        assert client.post(route, json=submit).status_code == 403
        assert client.post(route, json={**submit, "confirmation": ""}, headers=headers).status_code == 422
        assert client.post(route, json={**submit, "terms": {**TERMS, "side": "SELL"}}, headers=headers).status_code == 423
        transport.assert_not_called()
        assert client.post(route, json=submit, headers=headers).json() == {"status": "ACKNOWLEDGED"}
        assert client.post(route, json=submit, headers=headers).json() == {"status": "ACKNOWLEDGED"}
        transport.assert_called_once()


def test_open_orders_and_emergency_stop_keep_live_transport_closed(migrated_schema, monkeypatch):
    client, password, reader, transport = _request_fixture(migrated_schema, monkeypatch, enabled=True)
    with client:
        headers = _login(client, password)
        preview = client.post("/api/v1/toss-manual/preview", json=TERMS, headers=headers)
        submit = _confirmation(preview.json())
        reader.open_orders.return_value = {"orders": [{"symbol": "000660"}], "hasNext": False, "nextCursor": None}
        assert client.post("/api/v1/toss-manual/submit", json=submit, headers=headers).status_code == 423
        assert client.post("/api/v1/toss-manual/stop", headers=headers).json() == {"stopped": True}
        assert client.get("/api/v1/toss-manual").json() == {"enabled": True, "ready": False}
        assert client.post("/api/v1/toss-manual/submit", json=submit, headers=headers).status_code == 423
        transport.assert_not_called()


def test_first_sell_requires_sellable_shares_and_known_cost_basis(migrated_schema, monkeypatch):
    client, password, reader, transport = _request_fixture(migrated_schema, monkeypatch, enabled=True)
    reader.holdings.return_value = {
        "items": [{"symbol": "005930", "currency": "KRW", "quantity": "2", "averagePurchasePrice": "65000",
                   "marketValue": {"amount": "140000"}}], "marketValue": {"amount": {"krw": "140000"}},
    }
    reader.domestic_sellable_quantity.return_value = 0
    with client:
        headers = _login(client, password)
        preview = client.post("/api/v1/toss-manual/preview", json={**TERMS, "side": "SELL"}, headers=headers)
        submit = _confirmation(preview.json())
        route = "/api/v1/toss-manual/submit"
        assert client.post(route, json=submit, headers=headers).status_code == 423
        transport.assert_not_called()
        reader.domestic_sellable_quantity.return_value = 1
        assert client.post(route, json=submit, headers=headers).json() == {"status": "ACKNOWLEDGED"}
        sent = json.loads(transport.call_args.args[3])
        assert sent["side"] == "SELL" and sent["quantity"] == "1"
