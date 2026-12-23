from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
import pytest

from app.config import jwt_secret
from app.models import User
from app.security import create_access_token

PASSWORD = "login-test-password-123!"


@pytest.fixture
def account(client):
    response = client.post("/auth/register", json={"username": "login_user", "password": PASSWORD})
    assert response.status_code == 201
    return response.json()


def test_login_and_authenticated_identity(client, account):
    response = client.post("/auth/token", data={"username": " LOGIN_USER ", "password": PASSWORD})
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    token = response.json()["access_token"]
    identity = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert identity.status_code == 200
    assert identity.json() == account
    claims = jwt.decode(token, jwt_secret(), algorithms=["HS256"], audience="seatflow-api", issuer="seatflow")
    assert claims["exp"] - claims["iat"] == 900


@pytest.mark.parametrize("username,password", [("login_user", "wrong-password"), ("unknown_user", PASSWORD)])
def test_invalid_login_has_same_public_error(client, account, username, password):
    response = client.post("/auth/token", data={"username": username, "password": password})
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid credentials"}
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("header", [None, "Basic invalid", "Bearer invalid"])
def test_protected_endpoint_rejects_missing_or_invalid_credentials(client, header):
    response = client.get("/auth/me", headers={"Authorization": header} if header else {})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("case", ["expired", "missing_exp", "wrong_audience", "wrong_issuer", "bad_subject"])
def test_invalid_token_claims_are_rejected(client, account, case):
    now = datetime.now(timezone.utc)
    claims = {"sub": account["id"], "iat": now - timedelta(minutes=20),
              "exp": now + timedelta(minutes=15), "aud": "seatflow-api", "iss": "seatflow"}
    if case == "expired":
        claims["exp"] = now - timedelta(seconds=1)
    elif case == "missing_exp":
        del claims["exp"]
    elif case == "wrong_audience":
        claims["aud"] = "another-api"
    elif case == "wrong_issuer":
        claims["iss"] = "another-app"
    else:
        claims["sub"] = "not-a-user-id"
    token = jwt.encode(claims, jwt_secret(), algorithm="HS256")
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_token_for_missing_user_is_rejected(client):
    token = create_access_token(uuid4())
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_token_stops_working_when_user_is_deleted(client, account, db_session):
    token = create_access_token(UUID(account["id"]))
    db_session.delete(db_session.get(User, UUID(account["id"])))
    db_session.commit()
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_token_from_different_signing_key_is_rejected(client, account):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": account["id"], "iat": now, "exp": now + timedelta(minutes=15),
         "iss": "seatflow", "aud": "seatflow-api"},
        "different-test-only-signing-key-1234567890", algorithm="HS256",
    )
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_current_user_returns_the_token_owner(client, account):
    second = client.post("/auth/register", json={"username": "second_user", "password": PASSWORD})
    assert second.status_code == 201
    for username, expected in [("login_user", account), ("second_user", second.json())]:
        token = client.post("/auth/token", data={"username": username, "password": PASSWORD}).json()["access_token"]
        identity = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert identity.json() == expected
