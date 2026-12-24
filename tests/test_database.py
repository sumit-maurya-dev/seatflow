import os

import pytest
from sqlalchemy import text

from app.database import get_engine


@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="Set RUN_DB_TESTS=1 with migrated PostgreSQL")
def test_postgresql_connection_and_migration():
    engine = get_engine()
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0003"
    finally:
        engine.dispose()
