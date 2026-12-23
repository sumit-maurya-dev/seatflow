import pytest

from app.config import database_url, jwt_secret


@pytest.mark.parametrize("value", ["", "invalid", "sqlite:///local.db", "postgresql+psycopg://"])
def test_invalid_database_url_has_clear_error(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        database_url()


def test_postgresql_url_preserves_encoded_password(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://seatflow:p%40ss@localhost:5433/seatflow")
    url = database_url()
    assert url.password == "p@ss"
    assert url.database == "seatflow"


@pytest.mark.parametrize("key", ["", "too-short"])
def test_missing_or_short_signing_key_has_clear_error(monkeypatch, key):
    monkeypatch.setenv("JWT_SECRET_KEY", key)
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        jwt_secret()
