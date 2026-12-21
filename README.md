# SeatFlow

An event-ticket booking backend built with Python and FastAPI. Currently it
provides a health endpoint, local PostgreSQL configuration, and Alembic migration
infrastructure. Accounts and booking are not implemented yet. All current
functionality runs locally without paid services.

## Setup

Use Python 3.13. From the project directory, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000/docs> for the interactive API documentation.
`GET http://127.0.0.1:8000/health` returns HTTP 200 with `{"status":"ok"}`.
This checks that the app responds; it does not check a database or other services.
Stop the server with Ctrl+C.

On macOS or Linux, use `python3` to create the environment and
`.venv/bin/python` to run pip, Uvicorn, and pytest.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The health test sends an HTTP request through FastAPI's test client and checks
the response status, content type, and JSON body. It needs no running server or
database.

## PostgreSQL and migrations

Install Docker with Compose and start its engine. Copy `.env.example` to `.env`.
Set `POSTGRES_PASSWORD` to a local password and set `DATABASE_URL` to
`postgresql+psycopg://seatflow:YOUR_PASSWORD@localhost:5433/seatflow`.
URL-encode special characters in the URL password (for example, `@` becomes `%40`).
Keep `.env` private. Match its username, password, and database to the Compose
settings; environment variables override `.env` for the Python application.

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
$env:RUN_DB_TESTS = "1"
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:RUN_DB_TESTS
```

The database listens only on localhost port 5433. Its named volume persists
across `docker compose down`. Changing credentials in `.env` does not change
credentials in an already initialized volume. Do not remove a volume containing
data you want to keep. Missing Compose passwords and invalid application URLs
produce configuration errors. If connection fails, check Docker is running,
the port is free, and the URL matches the database credentials.

Migration `0001` is an empty baseline: Alembic creates its own version table,
but there are no domain tables yet. On a disposable development database, verify
reversibility with `python -m alembic downgrade base` followed by
`python -m alembic upgrade head` using the virtual environment's Python.
Future schema changes will use reviewed migrations rather than `create_all()`.

The database test is skipped unless `RUN_DB_TESTS=1`; when enabled it requires
real PostgreSQL and the applied baseline. Other tests need no database.
`/health` remains application liveness only.
