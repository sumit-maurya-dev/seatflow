from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from app.config import jwt_secret
from app.database import get_session
from app.models import User

password_hash = PasswordHash.recommended()
dummy_hash = password_hash.hash("unused-dummy-password-for-login")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/token")


def unauthorized():
    return HTTPException(status_code=401, detail="Invalid credentials", headers={"WWW-Authenticate": "Bearer"})


def create_access_token(user_id: UUID) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=15),
         "iss": "seatflow", "aud": "seatflow-api"},
        jwt_secret(), algorithm="HS256",
    )


def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_session)],
) -> User:
    try:
        claims = jwt.decode(
            token, jwt_secret(), algorithms=["HS256"], issuer="seatflow", audience="seatflow-api",
            options={"require": ["sub", "iat", "exp", "iss", "aud"]},
        )
        user_id = UUID(claims["sub"])
    except (InvalidTokenError, ValueError, TypeError):
        raise unauthorized() from None
    user = session.get(User, user_id)
    if user is None:
        raise unauthorized()
    return user
