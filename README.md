# SeatFlow

An event-ticket booking backend built with Python and FastAPI. Currently it
provides accounts, organizer-owned events, a health endpoint, local PostgreSQL,
and Alembic migrations. Seats and booking are not implemented yet. All current
functionality runs locally without paid services.

## Setup

Use Python 3.13. From the project directory, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# Complete the .env configuration below before starting the server.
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

The database tests are skipped unless `RUN_DB_TESTS=1`; when enabled they require
real PostgreSQL and migrations applied through head. Other tests need no database.
`/health` remains application liveness only.

## Accounts

`POST /auth/register` accepts JSON such as
`{"username":"demo_user","password":"example-password-123!"}` and returns a
public user ID and username. Use a unique password for actual local accounts.
Usernames are trimmed, lowercased, and restricted to 3–50 ASCII letters, digits,
or underscores. Passwords must contain 12–128 characters and are stored as
Argon2 hashes through pwdlib. Passwords and hashes are excluded from responses.
Duplicate normalized usernames return 409; invalid input returns 422 without
echoing submitted values. The database enforces uniqueness.

Apply migration `0002` with `alembic upgrade head` before using registration.
The PostgreSQL account tests wrap each test in a transaction and roll it back,
including commits made by endpoint handlers. They do not retain test accounts.

## Login and authenticated requests

Set `JWT_SECRET_KEY` in private `.env` before starting the API. Generate it with
`python -c "import secrets; print(secrets.token_hex(32))"`. There is no default
key; startup rejects keys shorter than 32 characters. Tests use an isolated test
key supplied by their fixture. Never use that key for real accounts.

`POST /auth/token` accepts form fields `username` and `password` (not JSON).
It returns `access_token` and `token_type: bearer`. Send subsequent requests to
`GET /auth/me` with `Authorization: Bearer <access_token>`. In `/docs`, register
an account, then use **Authorize** with its username and password to try `/auth/me`.

Access tokens expire after 15 minutes. PyJWT verifies the signature, expiry,
issuer, audience, and required claims. The current-user dependency also checks
that the user still exists in PostgreSQL. Incorrect credentials return a generic
401 with a Bearer challenge. Unknown usernames still perform a dummy password
verification. All account endpoints omit password hashes from responses.

This local demo has no refresh tokens, logout/revocation list, password reset,
account verification, or rate limiting. Treat tokens like passwords; use HTTPS
before sending real credentials beyond localhost. Rotating the signing key
invalidates existing access tokens. Registration is public, and duplicate names
are reported explicitly. There is no separate organizer role: any signed-in
account may organize an event and may edit only its own events.

## Events

Apply migrations through `0003` with `alembic upgrade head` before using events.

| Method | Path | Access |
| --- | --- | --- |
| POST | `/events` | Signed-in user becomes the organizer; returns 201 |
| GET | `/events?limit=20&offset=0` | Public list, ordered by start time then ID |
| GET | `/events/{id}` | Public event detail |
| PUT | `/events/{id}` | Organizer only; replaces editable fields |

Creation and update use this JSON body:

```json
{
  "title": "College workshop",
  "venue": "Main hall",
  "starts_at": "2030-06-01T14:00:00+05:30"
}
```

Title and venue are trimmed and must have 1–200 characters. The start time must
include a timezone; PostgreSQL stores the instant as a timezone-aware timestamp.
Past dates are allowed. Each event describes one occurrence. There are no seats
or prices yet. Responses include the event ID and organizer ID; usernames and
password hashes are not exposed. Clients cannot set or transfer ownership.

Missing authentication returns 401, another organizer's edit returns 403,
missing events return 404, and invalid IDs/input return 422. Unknown body fields
are rejected. List limits are 1–100, with nonnegative offsets. PostgreSQL enforces
the organizer reference and nonblank title/venue. Event deletion and organizer
role administration are outside the current API.
