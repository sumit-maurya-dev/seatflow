from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import User
from app.schemas import Registration, UserResponse
from app.security import password_hash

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
