"""Local administrator setup and password recovery using hidden input."""

import argparse
import getpass
import sys
import warnings
from datetime import datetime, timezone
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.low_level import Type
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import admin_session, admin_user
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


def reset_admin_password(engine: Engine, username: str, password: str) -> None:
    if not username or len(username) > 128 or not 12 <= len(password) <= 1024:
        raise ValueError("invalid administrator credentials")
    new_hash = PASSWORD_HASHER.hash(password)
    with engine.begin() as conn:
        user_id = conn.scalar(select(admin_user.c.id).where(
            admin_user.c.username == username, admin_user.c.disabled_at.is_(None)).with_for_update())
        if user_id is None:
            raise ValueError("active administrator not found")
        now = datetime.now(timezone.utc)
        conn.execute(admin_user.update().where(admin_user.c.id == user_id).values(password_hash=new_hash))
        conn.execute(admin_session.update().where(
            admin_session.c.user_id == user_id, admin_session.c.revoked_at.is_(None),
        ).values(revoked_at=now))
        record_admin_event(conn, "ADMIN_PASSWORD_RESET", user_id)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset-password", action="store_true", help="reset the existing local administrator password")
    args = parser.parse_args(argv or [])
    settings = load_settings()
    username = input("Administrator username: ").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("New administrator password: ")
        confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise ValueError("passwords do not match")
    engine = create_engine(settings.database_url)
    try:
        if args.reset_password:
            reset_admin_password(engine, username, password)
        else:
            bootstrap_admin(engine, username, password)
    finally:
        engine.dispose()
    print("Administrator password reset" if args.reset_password else "Administrator initialized")


if __name__ == "__main__":
    main(sys.argv[1:])
