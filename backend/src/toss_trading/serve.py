"""Local MVP entry point for database migrations and same-origin UI serving."""

import argparse
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.staticfiles import StaticFiles
import uvicorn

from toss_trading.api.main import create_app
from toss_trading.application.settings import load_settings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--migrate", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    if args.migrate:
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", settings.database_url.render_as_string(
            hide_password=False).replace("%", "%%"))
        command.upgrade(config, "head")
        return
    app = create_app(settings)
    directory = Path(os.environ.get("APP_STATIC_DIRECTORY", "web"))
    app.mount("/", StaticFiles(directory=directory, html=True), name="frontend")
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False)


if __name__ == "__main__":
    main()
