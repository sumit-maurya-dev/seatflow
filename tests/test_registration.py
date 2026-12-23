from sqlalchemy import func, select

from app.models import User
from app.security import password_hash

PASSWORD = "test-password-123!"


def test_registration_stores_hash_and_returns_public_fields(client, db_session):
    response = client.post("/auth/register", json={"username": " Test_User ", "password": PASSWORD})
    assert response.status_code == 201
    assert set(response.json()) == {"id", "username"}
    assert response.json()["username"] == "test_user"
    user = db_session.scalar(select(User).where(User.username == "test_user"))
    assert user.password_hash != PASSWORD
    assert password_hash.verify(PASSWORD, user.password_hash)


def test_duplicate_username_rolls_back_and_allows_next_request(client, db_session):
    payload = {"username": "duplicate_user", "password": PASSWORD}
    assert client.post("/auth/register", json=payload).status_code == 201
    assert client.post("/auth/register", json={**payload, "username": "DUPLICATE_USER"}).status_code == 409
    assert db_session.scalar(select(func.count()).select_from(User).where(User.username == "duplicate_user")) == 1
    assert client.post("/auth/register", json={**payload, "username": "another_user"}).status_code == 201


def test_invalid_registration_does_not_echo_password_or_insert(client, db_session):
    before = db_session.scalar(select(func.count()).select_from(User))
    for username, password in [("bad name", PASSWORD), ("ab", PASSWORD), ("valid_name", "short"), ("valid_name", "x" * 129)]:
        response = client.post("/auth/register", json={"username": username, "password": password})
        assert response.status_code == 422
        assert all(set(error) == {"loc", "msg", "type"} for error in response.json()["detail"])
    assert db_session.scalar(select(func.count()).select_from(User)) == before
