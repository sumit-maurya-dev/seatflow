import os

from dotenv import load_dotenv
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


def database_url() -> URL:
    load_dotenv()
    value = os.getenv("DATABASE_URL", "")
    try:
        url = make_url(value)
    except ArgumentError:
        raise ValueError("Set DATABASE_URL to a PostgreSQL psycopg connection URL in .env") from None
    if url.drivername != "postgresql+psycopg" or not url.host or not url.database or not url.username:
        raise ValueError("DATABASE_URL must use postgresql+psycopg://user:password@host:port/database")
    return url


def jwt_secret() -> str:
    load_dotenv()
    key = os.getenv("JWT_SECRET_KEY", "")
    if len(key) < 32:
        raise ValueError("Set JWT_SECRET_KEY to a random secret of at least 32 characters in .env")
    return key
