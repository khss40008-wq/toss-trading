"""Administrator authentication against an isolated local PostgreSQL schema."""

import logging
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import URL

from toss_trading.admin import BootstrapAlreadyConfigured, bootstrap_admin
from toss_trading import admin as admin_cli
from toss_trading.api import auth as auth_routes
from toss_trading.api.main import create_app
from toss_trading.application.settings import Settings
from toss_trading.adapters.persistence.models import admin_session, admin_user, system_event


ORIGIN = "http://localhost"


@pytest.fixture
def auth_context(migrated_schema):
    engine, _ = migrated_schema
    password = token_urlsafe(28)
    settings = Settings(database_url=engine.url, allowed_origin=ORIGIN, secure_cookies=False)
    with TestClient(create_app(settings)) as client:
        yield client, engine, password


def test_bootstrap_is_one_time_and_stores_only_argon2id(auth_context):
    _, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)
    with pytest.raises(BootstrapAlreadyConfigured):
        bootstrap_admin(engine, "another", token_urlsafe(28))
    with engine.connect() as conn:
        rows = conn.execute(select(admin_user.c.username, admin_user.c.password_hash)).all()
    assert len(rows) == 1
    assert rows[0].username == "admin"
    assert rows[0].password_hash.startswith("$argon2id$")
    assert "$m=19456,t=2,p=1$" in rows[0].password_hash
    assert password not in rows[0].password_hash


def test_prelogin_csrf_origin_and_session_revocation(auth_context):
    client, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)
    assert client.get("/api/v1/session").status_code == 401
    pre = client.get("/api/v1/session/csrf")
    assert pre.status_code == 200
    token = pre.json()["csrf_token"]
    assert client.post("/api/v1/session", json={"username": "admin", "password": password}).status_code == 403
    assert client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": "invalid"}, json={"username": "admin", "password": password}).status_code == 403
    login = client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token}, json={"username": "admin", "password": password})
    assert login.status_code == 200
    assert "session_token" not in login.text
    assert "password" not in login.text
    assert client.get("/api/v1/session").json()["username"] == "admin"
    with engine.connect() as conn:
        stored = conn.execute(select(admin_session.c.token_hash, admin_session.c.revoked_at)).one()
    assert stored.token_hash not in str(client.cookies)
    assert stored.revoked_at is None
    assert client.delete("/api/v1/session", headers={"Origin": ORIGIN}).status_code == 403
    logout = client.delete("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]})
    assert logout.status_code == 204
    assert client.get("/api/v1/session").status_code == 401
    with engine.connect() as conn:
        assert conn.execute(select(admin_session.c.revoked_at)).scalar_one() is not None
        events = conn.execute(select(system_event.c.message_code, system_event.c.context_json)).all()
    assert {event.message_code for event in events} >= {
        "ADMIN_BOOTSTRAPPED", "ADMIN_LOGIN", "ADMIN_LOGOUT",
    }
    assert password not in str(events)


def test_login_is_limited_and_does_not_log_secrets(auth_context, caplog):
    client, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    wrong = token_urlsafe(28)
    with caplog.at_level(logging.DEBUG):
        statuses = [client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token}, json={"username": "admin", "password": wrong}).status_code for _ in range(6)]
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429
    assert password not in caplog.text
    assert wrong not in caplog.text


def test_health_and_cookie_policy(auth_context):
    client, engine, password = auth_context
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200
    bootstrap_admin(engine, "admin", password)
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    login = client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token}, json={"username": "admin", "password": password})
    assert login.status_code == 200
    cookie_headers = login.headers.get_list("set-cookie")
    assert any("httponly" in header.lower() and "samesite=strict" in header.lower() for header in cookie_headers)


def test_no_web_bootstrap_or_broker_paths(auth_context):
    client, _, _ = auth_context
    assert client.post("/api/v1/admin/bootstrap").status_code == 404
    assert client.post("/api/v1/broker/orders").status_code == 404
    assert client.delete("/api/v1/session", headers={"Origin": ORIGIN}).status_code == 401


def test_expired_session_is_rejected(auth_context):
    client, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    assert client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token}, json={"username": "admin", "password": password}).status_code == 200
    with engine.begin() as conn:
        conn.execute(update(admin_session).values(
            created_at=datetime.now(timezone.utc) - timedelta(days=2),
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        ))
    assert client.get("/api/v1/session").status_code == 401
    assert client.get("/api/v1/session/csrf").status_code == 200


def test_unready_database_returns_no_connection_details():
    url = URL.create("postgresql+psycopg", username="test", password=token_urlsafe(16),
                     host="127.0.0.1", port=1, database="unavailable")
    settings = Settings(database_url=url, allowed_origin=ORIGIN, secure_cookies=False)
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/live").status_code == 200
        ready = client.get("/health/ready")
    assert ready.status_code == 503
    assert "127.0.0.1" not in ready.text
    assert "test" not in ready.text


def test_shared_mutation_guard_protects_future_routes(migrated_schema):
    from toss_trading.api.auth import require_admin_mutation

    engine, _ = migrated_schema
    password = token_urlsafe(28)
    app = create_app(Settings(database_url=engine.url, allowed_origin=ORIGIN, secure_cookies=False))

    @app.post("/api/v1/probe", dependencies=[Depends(require_admin_mutation)])
    def probe():
        return {"ok": True}

    with TestClient(app) as client:
        assert client.post("/api/v1/probe", headers={"Origin": ORIGIN}).status_code == 401
        bootstrap_admin(engine, "admin", password)
        token = client.get("/api/v1/session/csrf").json()["csrf_token"]
        login = client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token}, json={"username": "admin", "password": password})
        assert login.status_code == 200
        assert client.post("/api/v1/probe", headers={"Origin": ORIGIN}).status_code == 403
        assert client.post("/api/v1/probe", headers={"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}).status_code == 200


def test_local_cli_bootstrap_prompts_and_is_one_time(migrated_schema, monkeypatch, capsys):
    engine, _ = migrated_schema
    password = token_urlsafe(28)
    settings = Settings(database_url=engine.url, allowed_origin=ORIGIN, secure_cookies=False)
    monkeypatch.setattr(admin_cli, "load_settings", lambda: settings)
    monkeypatch.setattr("builtins.input", lambda _: "admin")
    prompts = iter((password, password, password, password))
    monkeypatch.setattr(admin_cli.getpass, "getpass", lambda _: next(prompts))
    admin_cli.main()
    with pytest.raises(BootstrapAlreadyConfigured):
        admin_cli.main()
    assert password not in capsys.readouterr().out


def test_local_password_reset_keeps_account_and_revokes_old_sessions(auth_context, monkeypatch, capsys):
    client, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)

    def login(value):
        csrf = client.get("/api/v1/session/csrf").json()["csrf_token"]
        return client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
                           json={"username": "admin", "password": value})

    assert login(password).status_code == 200
    with engine.connect() as conn:
        user_id = conn.scalar(select(admin_user.c.id))
    replacement = token_urlsafe(28)
    settings = Settings(database_url=engine.url, allowed_origin=ORIGIN, secure_cookies=False)
    monkeypatch.setattr(admin_cli, "load_settings", lambda: settings)
    monkeypatch.setattr("builtins.input", lambda _: "admin")
    monkeypatch.setattr(admin_cli.getpass, "getpass", lambda _: replacement)

    admin_cli.main(["--reset-password"])

    assert client.get("/api/v1/session").status_code == 401
    assert login(password).status_code == 401
    assert login(replacement).status_code == 200
    with engine.connect() as conn:
        assert conn.execute(select(admin_user.c.id)).scalar_one() == user_id
        event = conn.execute(select(system_event.c.context_json).where(
            system_event.c.message_code == "ADMIN_PASSWORD_RESET")).scalar_one()
        assert event == {}
    assert replacement not in capsys.readouterr().out


def test_login_cannot_issue_session_after_password_changes_mid_request(auth_context, monkeypatch):
    client, engine, password = auth_context
    bootstrap_admin(engine, "admin", password)
    hasher = auth_routes.PASSWORD_HASHER

    class ChangeAfterVerify:
        def verify(self, stored_hash, supplied_password):
            verified = hasher.verify(stored_hash, supplied_password)
            admin_cli.reset_admin_password(engine, "admin", token_urlsafe(28))
            return verified

    monkeypatch.setattr(auth_routes, "PASSWORD_HASHER", ChangeAfterVerify())
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    response = client.post("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token},
                           json={"username": "admin", "password": password})
    assert response.status_code == 401
    with engine.connect() as conn:
        assert conn.scalars(select(admin_session.c.id)).all() == []


def test_invalid_login_body_does_not_echo_submitted_secret(auth_context):
    client, _, _ = auth_context
    token = client.get("/api/v1/session/csrf").json()["csrf_token"]
    marker = token_urlsafe(24)
    response = client.post(
        "/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": token},
        json={"username": "admin", "password": {"value": marker}},
    )
    assert response.status_code == 422
    assert marker not in response.text


def test_https_prelogin_cookie_is_secure(migrated_schema):
    engine, _ = migrated_schema
    settings = Settings(database_url=engine.url, allowed_origin="https://localhost", secure_cookies=True)
    with TestClient(create_app(settings), base_url="https://localhost") as client:
        response = client.get("/api/v1/session/csrf")
    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()
    assert "httponly" in response.headers["set-cookie"].lower()
