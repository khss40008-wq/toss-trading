from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from toss_trading.adapters.toss import read_client
from toss_trading.adapters.toss.read_client import BrokerError, Credentials, TossReadClient


def token(value="first"):
    return 200, {"token_type": "Bearer", "access_token": value, "expires_in": 60}


class Transport:
    def __init__(self, *replies):
        self.replies = deque(replies)
        self.calls = []

    def __call__(self, method, target, headers, body):
        self.calls.append((method, target, headers, body))
        return self.replies.popleft()


def client(transport, clock=lambda: 0):
    return TossReadClient(Credentials("fake-client", "fake-secret"), transport=transport, clock=clock)


def test_official_form_bearer_envelope_and_account_scope():
    transport = Transport(token(), (200, {"result": []}), (200, {"result": {"items": []}}))
    adapter = client(transport)
    assert adapter.accounts() == []
    assert adapter.holdings(7) == {"items": []}
    method, path, headers, body = transport.calls[0]
    assert (method, path, headers["Content-Type"]) == ("POST", "/oauth2/token", "application/x-www-form-urlencoded")
    assert parse_qs(body.decode()) == {
        "grant_type": ["client_credentials"], "client_id": ["fake-client"], "client_secret": ["fake-secret"],
    }
    assert transport.calls[1][:2] == ("GET", "/api/v1/accounts")
    assert transport.calls[2][2]["Authorization"] == "Bearer first"
    assert transport.calls[2][2]["X-Tossinvest-Account"] == "7"
    assert "fake-secret" not in repr(Credentials("fake-client", "fake-secret"))


def test_only_safe_get_retries_once_after_401():
    transport = Transport(token(), (401, {}), token("second"), (401, {}))
    with pytest.raises(BrokerError) as exc:
        client(transport).accounts()
    assert exc.value.status == 401
    assert [item[0] for item in transport.calls] == ["POST", "GET", "POST", "GET"]
    assert transport.calls[-1][2]["Authorization"] == "Bearer second"


def test_domestic_sellable_quantity_is_account_scoped_and_integer():
    transport = Transport(token(), (200, {"result": {"sellableQuantity": "12.0"}}),
                          (200, {"result": {"sellableQuantity": "1.5"}}))
    adapter = client(transport)
    assert adapter.domestic_sellable_quantity(7, "005930") == 12
    method, path, headers, body = transport.calls[-1]
    assert (method, path, body) == ("GET", "/api/v1/sellable-quantity?symbol=005930", None)
    assert headers["X-Tossinvest-Account"] == "7"
    with pytest.raises(BrokerError, match="TOSS_INVALID_SELLABLE_QUANTITY"):
        adapter.domestic_sellable_quantity(7, "005930")


def test_concurrent_reads_share_token_and_expiry_uses_monotonic_clock():
    now = [0.0]
    replies = [(200, {"result": []})] * 8
    transport = Transport(token(), *replies, token("renewed"), (200, {"result": []}))
    adapter = client(transport, lambda: now[0])
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda _: adapter.domestic_prices(("005930",)), range(8))) == [[]] * 8
    assert sum(method == "POST" for method, *_ in transport.calls) == 1
    now[0] = 60
    adapter.accounts()
    assert transport.calls[-1][2]["Authorization"] == "Bearer renewed"


def test_daily_candle_cursor_is_url_encoded_and_invalid_input_never_sent():
    transport = Transport(token(), (200, {"result": {"candles": [], "nextBefore": None}}))
    adapter = client(transport)
    with pytest.raises(ValueError):
        adapter.daily_candles("005930&x=y")
    with pytest.raises(ValueError):
        adapter.holdings(True)
    with pytest.raises(ValueError):
        adapter.holdings(None)
    assert not transport.calls
    cursor = "2026-03-25T09:00:00+09:00"
    adapter.daily_candles("005930", before=cursor)
    target = transport.calls[-1][1]
    assert "%2B" in target
    assert parse_qs(urlsplit(target).query)["before"] == [cursor]


@pytest.mark.parametrize("status", [302, 403, 429, 503])
def test_non_401_does_not_retry_or_expose_broker_body(status):
    transport = Transport(token(), (status, {"message": "account-private-value"}))
    with pytest.raises(BrokerError) as exc:
        client(transport).accounts()
    assert exc.value.status == status
    assert "account-private-value" not in str(exc.value)
    assert len(transport.calls) == 2


def test_failed_token_issue_is_shared_across_waiting_threads():
    transport = Transport((503, {}))
    adapter = client(transport)

    def denied(_):
        with pytest.raises(BrokerError):
            adapter.accounts()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(denied, range(8)))
    assert len(transport.calls) == 1


def test_default_transport_refuses_order_paths_and_never_follows_redirect(monkeypatch):
    opened = []

    class Connection:
        def __init__(self, host, *, timeout):
            opened.append((host, timeout))

        def request(self, method, target, *, body, headers):
            assert (method, target) == ("GET", "/api/v1/accounts")

        def getresponse(self):
            class Redirect:
                status = 302
            return Redirect()

        def close(self):
            pass

    monkeypatch.setattr(read_client.http.client, "HTTPSConnection", Connection)
    for method, target in [("POST", "/api/v1/orders"), ("GET", "https://other.test/api/v1/accounts")]:
        with pytest.raises(BrokerError, match="TOSS_ROUTE_BLOCKED"):
            read_client._https(method, target, {}, None)
    assert not opened
    assert read_client._https("GET", "/api/v1/accounts", {}, None)[0] == 302
    assert opened == [("openapi.tossinvest.com", 8)]


def test_rate_limit_prevents_followup_until_retry_after():
    now = [0.0]
    transport = Transport(token(), (200, {"result": []}))

    def wire(method, target, headers, body):
        if method == "GET" and now[0] < 10:
            raise BrokerError("TOSS_RATE_LIMITED", 429, 10)
        return transport(method, target, headers, body)

    adapter = client(wire, lambda: now[0])
    with pytest.raises(BrokerError) as first:
        adapter.accounts()
    assert first.value.retry_after == 10
    now[0] = 9
    with pytest.raises(BrokerError) as blocked:
        adapter.accounts()
    assert blocked.value.retry_after is None
    now[0] = 10
    assert adapter.accounts() == []


def test_order_and_fill_history_uses_get_only_and_validates_account():
    transport = Transport(token(), (200, {"result": {"orders": []}}),
                          (200, {"result": {"filledQuantity": "2"}}))
    adapter = client(transport)
    with pytest.raises(ValueError):
        adapter.order_detail(1, "opaque/cancel")
    with pytest.raises(ValueError):
        adapter.order_detail(None, "opaque-id")
    assert not transport.calls
    day = date(2026, 3, 25)
    adapter.orders(9, group="CLOSED", first_day=day, last_day=day, cursor="a+b")
    detail = adapter.order_detail(9, "opaque-id")
    assert detail["filledQuantity"] == "2"
    assert transport.calls[-1][:2] == ("GET", "/api/v1/orders/opaque-id")
    assert transport.calls[-1][2]["X-Tossinvest-Account"] == "9"
    assert parse_qs(urlsplit(transport.calls[-2][1]).query)["cursor"] == ["a+b"]
def test_order_history_serializes_concurrent_reads_at_one_per_second():
    now = 0.0
    calls = []

    def wait(delay):
        nonlocal now
        now += delay

    def transport(method, path, headers, body):
        if method == "POST":
            return 200, {"access_token": "fixture", "token_type": "Bearer", "expires_in": 300}
        assert method == "GET"
        if calls:
            assert now - calls[-1] >= 1
        calls.append(now)
        return 200, {"result": {"orders": [], "hasNext": False, "nextCursor": None}}

    day = date(2026, 12, 14)
    client = TossReadClient(Credentials("fake", "fake"), transport=transport, clock=lambda: now, wait=wait)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.open_orders, 1),
                   pool.submit(client.orders, 1, group="CLOSED", first_day=day, last_day=day)]
        for future in futures:
            assert future.result()["orders"] == []
    assert len(calls) == 2
