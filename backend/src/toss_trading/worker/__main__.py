"""Run the standalone synthetic Paper worker."""

from threading import Event
from uuid import uuid4

from sqlalchemy import create_engine

from toss_trading.application.settings import load_settings
from toss_trading.worker.scheduler import PaperWorker


def main() -> None:
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    try:
        PaperWorker(engine, f"paper-{uuid4()}").serve(Event())
    except KeyboardInterrupt:
        return
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
