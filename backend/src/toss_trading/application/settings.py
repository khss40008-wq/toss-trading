"""Application and opt-in Toss market preview configuration."""

import os
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from toss_trading.adapters.toss.read_client import Credentials


@dataclass(frozen=True)
class Settings:
    database_url: URL
    allowed_origin: str
    secure_cookies: bool = True
    toss_paper_credentials: Credentials | None = field(default=None, repr=False)
    toss_manual_live: bool = False

    def __post_init__(self) -> None:
        if self.toss_manual_live and self.toss_paper_credentials is None:
            raise ValueError("Toss credentials are required for manual live orders")
        if self.database_url.drivername != "postgresql+psycopg" or not self.database_url.database:
            raise ValueError("PostgreSQL psycopg database is required")
        try:
            origin = urlsplit(self.allowed_origin)
            _ = origin.port
        except ValueError:
            raise ValueError("APP_ALLOWED_ORIGIN must be a single origin") from None
        if (origin.scheme not in {"http", "https"} or not origin.hostname
                or origin.username or origin.password or origin.path or origin.query
                or origin.fragment or self.allowed_origin.endswith("/")):
            raise ValueError("APP_ALLOWED_ORIGIN must be a single origin")
        if not self.secure_cookies and (origin.scheme != "http" or origin.hostname not in {"localhost", "127.0.0.1", "::1"}):
            raise ValueError("insecure cookies require a loopback origin")
        if self.secure_cookies and origin.scheme != "https":
            raise ValueError("secure cookies require HTTPS origin")


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    values = os.environ if environ is None else environ
    raw_database_url = values.get("APP_DATABASE_URL", "")
    raw_origin = values.get("APP_ALLOWED_ORIGIN", "")
    database_parts = tuple(values.get(key, "") for key in (
        "APP_DB_HOST", "APP_DB_NAME", "APP_DB_USER", "APP_DB_PASSWORD",
    ))
    if (not raw_database_url and not all(database_parts)) or not raw_origin:
        raise ValueError("database configuration and APP_ALLOWED_ORIGIN are required")
    try:
        if raw_database_url:
            database_url = make_url(raw_database_url)
        else:
            host, database, username, password = database_parts
            database_url = URL.create("postgresql+psycopg", host=host, database=database,
                                      username=username, password=password)
    except (ArgumentError, ValueError, TypeError):
        raise ValueError("invalid application configuration") from None
    raw_secure = values.get("APP_SECURE_COOKIES", "true").lower()
    if raw_secure not in {"true", "false"}:
        raise ValueError("APP_SECURE_COOKIES must be true or false")
    secure = raw_secure == "true"
    toss_paper = values.get("APP_TOSS_PAPER_PREVIEW", "false").lower()
    if toss_paper not in {"true", "false"}:
        raise ValueError("APP_TOSS_PAPER_PREVIEW must be true or false")
    credentials = Credentials.from_environment(values) if toss_paper == "true" else None
    manual = values.get("APP_TOSS_LIVE_MANUAL", "false").lower()
    if manual not in {"true", "false"}:
        raise ValueError("APP_TOSS_LIVE_MANUAL must be true or false")
    return Settings(database_url=database_url, allowed_origin=raw_origin, secure_cookies=secure,
                    toss_paper_credentials=credentials, toss_manual_live=manual == "true")
