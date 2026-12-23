import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import get_engine, get_session
from app.main import app


@pytest.fixture(autouse=True)
def auth_key(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "test-only-key-not-for-real-use-1234567890")


@pytest.fixture
def db_session():
    if os.getenv("RUN_DB_TESTS") != "1":
        pytest.skip("Set RUN_DB_TESTS=1 with migrated PostgreSQL")
    with get_engine().connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            try:
                yield session
            finally:
                transaction.rollback()


@pytest.fixture
def client(db_session):
    app.dependency_overrides[get_session] = lambda: db_session
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
