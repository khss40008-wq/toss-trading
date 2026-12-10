"""Fail-closed local application settings."""

import pytest
from sqlalchemy.engine import URL

from toss_trading.application.settings import Settings, load_settings


def test_missing_required_configuration_rejected():
    with pytest.raises(ValueError):
        load_settings({})


def test_nonlocal_insecure_cookie_configuration_rejected():
    values = {
        "APP_DATABASE_URL": "postgresql+psycopg://test:test@localhost/test",
        "APP_ALLOWED_ORIGIN": "https://example.test",
        "APP_SECURE_COOKIES": "false",
    }
    with pytest.raises(ValueError):
        load_settings(values)


def test_local_mock_settings_have_no_admin_password_or_live_mode():
    settings = load_settings({
        "APP_DATABASE_URL": "postgresql+psycopg://test:test@localhost/test",
        "APP_ALLOWED_ORIGIN": "http://localhost:5173",
        "APP_SECURE_COOKIES": "false",
    })
    assert settings.secure_cookies is False
    assert "password" not in vars(settings)
    assert "live" not in vars(settings)


def test_malformed_database_setting_does_not_expose_its_value():
    marker = "fake-sensitive-configuration"
    with pytest.raises(ValueError) as error:
        load_settings({"APP_DATABASE_URL": marker, "APP_ALLOWED_ORIGIN": "https://localhost"})
    assert marker not in str(error.value)


def test_direct_settings_construction_cannot_bypass_cookie_policy():
    url = URL.create("postgresql+psycopg", username="test", password="test",
                     host="localhost", database="test")
    with pytest.raises(ValueError):
        Settings(database_url=url, allowed_origin="http://remote.example", secure_cookies=False)
