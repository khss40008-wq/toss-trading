"""Isolated PostgreSQL schema for integration tests."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL


def database_url() -> URL:
    env_file = Path(__file__).resolve().parents[3] / "infra" / ".env"
    values = {}
    if env_file.exists():
        values = dict(
            line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#") and "=" in line
        )
    password = os.environ.get("POSTGRES_PASSWORD") or values.get("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError("local PostgreSQL test configuration is required")
    return URL.create(
        "postgresql+psycopg", username="toss_trading_test", password=password,
        host=os.environ.get("B1_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("B1_DB_PORT", "55432")),
        database="toss_trading_test",
    )


@pytest.fixture
def migrated_schema(request):
    schema = "integration_test_" + uuid4().hex
    base_url = database_url()
    admin_engine = create_engine(base_url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = base_url.update_query_dict({"options": f"-csearch_path={schema}"})
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    engine = create_engine(url)
    try:
        command.upgrade(config, "head")
        yield engine, config
        if getattr(request, "param", True):
            command.downgrade(config, "base")
            assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()
