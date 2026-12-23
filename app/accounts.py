from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import User
from app.schemas import Registration, TokenResponse, UserResponse
from app.security import create_access_token, dummy_hash, get_current_user, password_hash, unauthorized

router = APIRouter(prefix="/auth", tags=["accounts"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.post("/register", response_model=UserResponse, status_code=201)
def register(data: Registration, session: DatabaseSession):
    user = User(username=data.username, password_hash=password_hash.hash(data.password.get_secret_value()))
    session.add(user)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if getattr(error.orig, "sqlstate", None) == "23505" and error.orig.diag.constraint_name == "users_username_key":
            raise HTTPException(status_code=409, detail="Username already registered") from None
        raise
    session.refresh(user)
    return user


@router.post("/token", response_model=TokenResponse)
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], session: DatabaseSession):
    if len(form.username) > 50 or len(form.password) > 128:
        raise unauthorized()
    user = session.scalar(select(User).where(User.username == form.username.strip().lower()))
    valid = password_hash.verify(form.password, user.password_hash if user else dummy_hash)
    if not valid or user is None:
        raise unauthorized()
    return TokenResponse(access_token=create_access_token(user.id))


@router.get("/me", response_model=UserResponse)
def me(user: Annotated[User, Depends(get_current_user)]):
    return user
