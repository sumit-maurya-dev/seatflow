from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import database_url


class Base(DeclarativeBase):
    pass


def get_engine():
    return create_engine(database_url(), pool_pre_ping=True, connect_args={"connect_timeout": 5})
