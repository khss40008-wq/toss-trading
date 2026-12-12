"""Serve the API and worker for Playwright in a disposable local PostgreSQL schema."""

import os
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
import uvicorn

from toss_trading.admin import bootstrap_admin
from toss_trading.api.main import create_app
from toss_trading.application.settings import Settings
from toss_trading.worker.scheduler import PaperWorker


def main() -> None:
    root = Path(__file__).resolve().parents[3]
    test_password = os.environ.get("TOSS_E2E_ADMIN_PASSWORD")
    if not test_password:
        test_password = Path(__file__).with_name(".env.browser").read_text(encoding="utf-8").strip()
    env_file = root / "infra" / ".env"
    values = dict(line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines()
                  if line and not line.startswith("#") and "=" in line)
    url = URL.create("postgresql+psycopg", username="toss_trading_test",
                     password=values["POSTGRES_PASSWORD"], host="127.0.0.1",
                     port=55432, database="toss_trading_test")
    admin_engine = create_engine(url, hide_parameters=True)
    schema = f"browser_test_{uuid4().hex}"
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    test_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(test_url, hide_parameters=True)
    shutdown = Event()
    worker = None
    try:
        config = Config(str(root / "backend" / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", test_url.render_as_string(hide_password=False).replace("%", "%%"))
        command.upgrade(config, "head")
        bootstrap_admin(engine, "browser-qa", test_password)
        settings = Settings(test_url, "http://127.0.0.1:5173", secure_cookies=False)
        worker = Thread(target=PaperWorker(engine, "browser-qa-worker").serve,
                        args=(shutdown,), daemon=True)
        worker.start()
        uvicorn.run(create_app(settings), host="127.0.0.1", port=8000, access_log=False)
    finally:
        shutdown.set()
        if worker is not None:
            worker.join()
        engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


if __name__ == "__main__":
    main()
