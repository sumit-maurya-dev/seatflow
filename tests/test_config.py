import pytest

from app.config import database_url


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
