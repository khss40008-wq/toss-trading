from datetime import date
from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from toss_trading.adapters.synthetic.provider import SyntheticMarketDataProvider
from toss_trading.admin import bootstrap_admin
from toss_trading.api.main import create_app
from toss_trading.api.routes import operations
from toss_trading.adapters.persistence.models import dataset_version
from toss_trading.application.backtest_jobs import run_pending_backtest
from toss_trading.application.market_data import store_synthetic_dataset
from toss_trading.application.settings import Settings
from toss_trading.worker.scheduler import PaperWorker, schedule_due_ticks


def test_market_reads_require_admin_and_paginate_synthetic_candles(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=3, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, dataset)
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    with TestClient(create_app(Settings(engine.url, origin, False))) as client:
        instruments_url = "/api/v1/market/instruments"
        assert client.get(instruments_url).status_code == 401
        token = client.get("/api/v1/session/csrf").json()["csrf_token"]
        assert client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": token},
                           json={"username": "admin", "password": password}).status_code == 200
        items = client.get(instruments_url).json()["items"]
        assert items[0]["data_mode"] == "synthetic"
        listed_dataset = next(item for item in client.get("/api/v1/datasets").json()["items"]
                              if item["id"] == str(dataset_id))
        assert listed_dataset["symbols"] == ["SYN001"]
        params = {"dataset_version_id": str(dataset_id), "instrument_id": items[0]["id"], "limit": 1}
        url = "/api/v1/market/candles"
        first = client.get(url, params=params)
        assert first.status_code == 200
        body = first.json()
        assert body["items"][0]["close"] == str(dataset.candles[0].close)
        second = client.get(url, params={**params, "cursor": body["next_cursor"]}).json()
        assert second["items"][0]["close"] == str(dataset.candles[1].close)
        assert client.get(url, params={**params, "limit": 0}).status_code == 422
        assert client.get(f"/api/v1/datasets/{dataset_id}").json()["content_hash"] == dataset.content_hash
        with engine.begin() as conn:
            conn.execute(dataset_version.update().where(dataset_version.c.id == dataset_id)
                         .values(rights_snapshot={"mode": "synthetic", "rights_status": "UNCONFIRMED",
                                                  "display_allowed": True}))
        assert client.get(f"/api/v1/datasets/{dataset_id}").status_code == 404
        assert client.get(url, params=params).json()["items"] == []


def test_strategy_create_checks_csrf_and_idempotency(migrated_schema):
    engine, _ = migrated_schema
    dataset = SyntheticMarketDataProvider().generate(
        seed=17, start=date(2026, 1, 5), sessions=10, symbols=("SYN001",))
    dataset_id = store_synthetic_dataset(engine, dataset)
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    with TestClient(create_app(Settings(engine.url, origin, False))) as client:
        path = "/api/v1/strategies"
        body = {"slug": "reference", "display_name": "Reference"}
        assert client.post(path, json=body).status_code == 401
        token = client.get("/api/v1/session/csrf").json()["csrf_token"]
        session = client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": token},
                              json={"username": "admin", "password": password})
        headers = {"Origin": origin, "X-CSRF-Token": session.json()["csrf_token"],
                   "Idempotency-Key": "create-reference"}
        assert client.post(path, json=body, headers={"Origin": origin}).status_code == 403
        created = client.post(path, json=body, headers=headers)
        assert created.status_code == 201
        assert client.post(path, json=body, headers=headers).json() == created.json()
        assert client.post(path, json={**body, "display_name": "Changed"}, headers=headers).status_code == 409
        path += f"/{created.json()['id']}/versions"
        assert client.post(path, json={"short_window": 4, "long_window": 3}, headers=headers).status_code == 422
        version = client.post(path, json={"short_window": 2, "long_window": 4}, headers=headers)
        assert version.status_code == 201
        assert client.get(path).json()["items"][0]["id"] == version.json()["id"]
        symbol = client.get("/api/v1/market/instruments").json()["items"][0]
        body = {"strategy_version_id": version.json()["id"], "dataset_version_id": str(dataset_id),
                "instrument_id": symbol["id"], "seed": 17, "initial_cash": "10000",
                "fee_bps": "2", "sell_tax_bps": "0", "slippage_bps": "0"}
        queued = client.post("/api/v1/backtests", json=body, headers=headers)
        assert queued.status_code == 202
        job_id = queued.json()["id"]
        assert run_pending_backtest(engine)
        assert not run_pending_backtest(engine)
        result = client.get(f"/api/v1/backtests/{job_id}").json()
        assert result["status"] == "COMPLETED"
        assert isinstance(result["summary"]["metrics"]["total_return"], str)
        comparison = client.post("/api/v1/backtests/compare", json={"left_id": job_id, "right_id": job_id})
        assert comparison.json()["return_difference"] == "0"
        worker = PaperWorker(engine, "contract-worker")
        worker.start()
        account = client.post("/api/v1/paper/accounts", headers=headers,
                              json={"strategy_id": created.json()["id"], "initial_cash": "10000"})
        assert account.status_code == 201
        account_id = account.json()["id"]
        run_payload = {"account_id": account_id, "strategy_version_id": version.json()["id"],
                       "dataset_version_id": str(dataset_id), "instrument_id": symbol["id"],
                       "policy_id": str(uuid4())}
        assert client.post("/api/v1/paper/runs", json=run_payload, headers=headers).status_code == 423
        policy = client.post("/api/v1/risk/policies", headers=headers, json={
            "account_id": account_id, "allowed_symbols": ["SYN001"], "max_order_amount": "50000",
            "max_position_amount": "50000", "max_positions": 1, "stale_data_limit": 300,
        })
        assert policy.status_code == 201
        run_payload["policy_id"] = policy.json()["id"]
        original = client.post("/api/v1/paper/runs", json=run_payload, headers=headers)
        assert original.status_code == 201
        paper_orders = []
        for _ in range(10):
            schedule_due_ticks(engine)
            assert worker.run_once() == "COMPLETED"
            paper_orders = client.get("/api/v1/paper/orders").json()["items"]
            if paper_orders:
                break
        assert paper_orders[0]["status"] == "OPEN"
        restarted = PaperWorker(engine, "contract-recovery")
        assert restarted.start().paused_runs == 1
        retry_headers = {**headers, "Idempotency-Key": "recovery-start"}
        assert client.post("/api/v1/paper/runs", json=run_payload,
                           headers=retry_headers).status_code == 423
        assert client.post(f"/api/v1/paper/orders/{paper_orders[0]['id']}/cancel",
                           headers=headers).status_code == 200
        restarted_run = client.post("/api/v1/paper/runs", json=run_payload, headers=retry_headers)
        assert restarted_run.status_code == 201
        assert restarted_run.json()["id"] != original.json()["id"]
        listed = client.get("/api/v1/paper/runs").json()["items"]
        assert len({item["last_evaluated_at"] for item in listed}) == 2
        assert client.post("/api/v1/paper/stop-all", headers=headers).json()["confirmed"] is True
        assert all(item["state"] == "STOPPED" for item in client.get("/api/v1/paper/runs").json()["items"])
        schedule_due_ticks(engine)
        assert worker.run_once() is None


def test_stop_all_never_confirms_failed_database_write(migrated_schema, monkeypatch):
    engine, _ = migrated_schema
    origin = "http://localhost"
    password = token_urlsafe(28)
    bootstrap_admin(engine, "admin", password)
    with TestClient(create_app(Settings(engine.url, origin, False))) as client:
        token = client.get("/api/v1/session/csrf").json()["csrf_token"]
        session = client.post("/api/v1/session", headers={"Origin": origin, "X-CSRF-Token": token},
                              json={"username": "admin", "password": password})
        headers = {"Origin": origin, "X-CSRF-Token": session.json()["csrf_token"],
                   "Idempotency-Key": "test-stop"}
        route = "/api/v1/paper/stop-all"
        with monkeypatch.context() as overrides:
            def fail(*_args, **_kwargs):
                raise SQLAlchemyError("internal test failure")
            overrides.setattr(operations, "emergency_stop_all", fail)
            denied = client.post(route, headers=headers)
        assert denied.status_code == 503
        assert denied.json()["code"] == "UNAVAILABLE"
        assert "confirmed" not in denied.json()
        assert client.post(route, headers=headers).json()["confirmed"] is True
