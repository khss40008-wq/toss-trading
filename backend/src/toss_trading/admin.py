"""One-time local administrator bootstrap; never accepts a password on the CLI."""

import getpass
from datetime import datetime, timezone
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.low_level import Type
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import admin_user
from toss_trading.application.audit import record_admin_event
from toss_trading.application.settings import load_settings

PASSWORD_HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1, type=Type.ID)


class BootstrapAlreadyConfigured(RuntimeError):
    """The single local administrator already exists."""


def bootstrap_admin(engine: Engine, username: str, password: str) -> None:
    if not username or len(username) > 128 or len(password) < 12 or len(password) > 1024:
        raise ValueError("invalid administrator credentials")
    with engine.begin() as conn:
        conn.execute(text("LOCK TABLE admin_user IN EXCLUSIVE MODE"))
        if conn.execute(select(func.count()).select_from(admin_user)).scalar_one():
            raise BootstrapAlreadyConfigured("administrator already configured")
        user_id = uuid4()
        conn.execute(admin_user.insert().values(
            id=user_id, username=username,
            password_hash=PASSWORD_HASHER.hash(password),
            created_at=datetime.now(timezone.utc),
        ))
        record_admin_event(conn, "ADMIN_BOOTSTRAPPED", user_id)


def main() -> None:
    settings = load_settings()
    username = input("Administrator username: ").strip()
    password = getpass.getpass("New administrator password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise ValueError("passwords do not match")
    engine = create_engine(settings.database_url)
    try:
        bootstrap_admin(engine, username, password)
    finally:
        engine.dispose()
    print("Administrator initialized")


if __name__ == "__main__":
    main()
