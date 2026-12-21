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
