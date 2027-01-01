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


@pytest.fixture
def organizers(client):
    accounts = []
    for username in ("event_owner", "other_organizer"):
        payload = {"username": username, "password": "event-test-password-123!"}
        registered = client.post("/auth/register", json=payload)
        assert registered.status_code == 201
        login = client.post("/auth/token", data=payload)
        assert login.status_code == 200
        accounts.append((registered.json()["id"], {"Authorization": "Bearer " + login.json()["access_token"]}))
    return accounts


@pytest.fixture
def held_seats(client, organizers):
    owner, customer = organizers[0][1], organizers[1][1]
    show = client.post("/events", headers=owner, json={
        "title": "Checkout", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z",
    }).json()
    path = f"/events/{show['id']}"
    seats = [client.post(f"{path}/seats", headers=owner, json={
        "label": f"A{i}", "price_minor": price,
    }).json() for i, price in enumerate([2_147_483_647, 125])]
    hold = client.post(f"{path}/holds", headers=customer, json={"seat_ids": [s["id"] for s in seats]})
    assert hold.status_code == 201
    return hold.json()
