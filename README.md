# SeatFlow

An event-ticket booking backend built with Python, FastAPI, and PostgreSQL.
Customers can hold fixed-price seats, confirm a booking through a local payment
simulator, view their booking history and cancel a booking. No money moves.
All current functionality runs locally without paid services.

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
Past dates are allowed. Each event describes one occurrence.
Responses include the event ID and organizer ID; usernames and
password hashes are not exposed. Clients cannot set or transfer ownership.

Missing authentication returns 401, another organizer's edit returns 403,
missing events return 404, and invalid IDs/input return 422. Unknown body fields
are rejected. List limits are 1–100, with nonnegative offsets. PostgreSQL enforces
the organizer reference and nonblank title/venue. Event deletion and organizer
role administration are outside the current API.

## Event seats and prices

Apply migration `0004` with `alembic upgrade head`. The event organizer can add
one seat at a time through `POST /events/{event_id}/seats`, with a Bearer token:

```json
{"label":"A1","price_minor":12500,"currency":"INR"}
```

`price_minor` is an integer number of paise: `12500` means INR 125.00.
The accepted range is 0–2,147,483,647; zero represents a free seat. Floats,
numeric strings, booleans, negative values, and null are rejected. INR is the
only currency; omitting `currency` defaults to INR. Prices are fixed at creation:
there are no seat update or delete endpoints.

Labels are trimmed and uppercased, with 1–20 ASCII letters, digits, underscores,
or hyphens; the first character must be a letter or digit. Labels are unique
within an event, so `a1` and `A1` conflict there but can exist at different events.
PostgreSQL enforces this uniqueness, label format, nonnegative integer price,
INR currency, required fields, and the event foreign key. Events with seats
cannot be deleted through direct SQL without first handling their seats.

Success returns 201 with the seat ID, event ID, normalized label, price, and
currency. Missing authentication returns 401, another organizer receives 403,
missing events return 404, duplicate labels return 409, and invalid input returns
422. Clients cannot choose the event through the body. A duplicate insert rolls
back without changing the original seat or price.

## Read-only seat availability

`GET /events/{event_id}/seats?limit=20&offset=0` is public and returns seat
details plus `available`, derived from current holds and database time. A live
hold makes its seat unavailable; an unallocated or expired seat is available. An existing
event without seats returns `[]`; a missing event returns 404. Invalid event
IDs and pagination return 422. Limits are 1–100 with nonnegative offsets, sorted
lexically by label then seat ID (for example A1, A10, A2). Responses use
`Cache-Control: no-store`.

Reading availability does not reserve a seat or promise a later allocation.
See [the booking state contract](docs/booking-states.md) for the current schema,
planned hold/booking/payment transitions, expiry and late-payment policy, and
the tests required before those guarantees can be claimed. Schema head is `0009`.

## Single-seat holds

Apply `alembic upgrade head`, then send an authenticated
`POST /events/{event_id}/seats/{seat_id}/holds` with JSON `{}`. Any signed-in
customer may hold a seat, including at another organizer's event. Ownership
comes from authentication. The server fixes the duration at five minutes from
PostgreSQL time sampled after locking the seat row. Clients cannot supply
customer IDs, expiry, or seat lists.

Success returns 201 with hold ID, customer/event IDs, stored state, created/expiry
timestamps, and a one-element `seats` array containing the seat ID and its fixed
price/currency snapshot. `GET /holds/{hold_id}` requires the owning customer;
other customers and missing holds receive 404. Missing authentication returns
401, invalid IDs/input 422, missing seat/event combinations 404, and an already
live allocation 409. Repeating creation is not idempotent and cannot extend a hold.

SELECT FOR UPDATE serializes competing requests for the same seat. Hold history,
price snapshots, and the current allocation pointer commit or roll back together.
At or after expiry, another request may mark an ACTIVE hold EXPIRED and replace
its allocation under the same lock. A CONSUMED hold protects confirmed seats
beyond the original deadline until cancellation. Reads do not clean up state, so an elapsed hold
can still report stored state ACTIVE while its deadline makes it ineffective.
Availability remains advisory and cannot guarantee a later hold.

The PostgreSQL concurrency tests create a disposable database, requiring the
test database user to have CREATEDB permission (the local Compose user does).
They use independent committed connections and observe actual lock blocking;
ordinary rollback/savepoint fixtures alone would not test competing transactions.

## Atomic multi-seat holds

`POST /events/{event_id}/holds` accepts `{"seat_ids":["<seat UUID>","<another seat UUID>"]}`
with a Bearer token. Request 1–20 distinct seats from that event. Duplicate IDs,
empty/oversized lists, invalid UUIDs, and extra identity/expiry fields return 422.
Missing authentication returns 401. If any seat is absent or belongs to another
event, the whole request returns 404; if any seat has a live hold, it returns 409.

Success returns 201 with one customer-owned hold, one database-clock five-minute
deadline, and fixed-price snapshots for every requested seat. The `seats` array
is ordered by seat UUID. The single-seat endpoint uses the same transaction code.
All seat references, history rows, and expired-hold state changes commit together
or all roll back, including when a database write fails. No partial allocation is
retained on failure, and a repeated request cannot extend an existing live hold.

Locks use ascending seat UUID order regardless of request order, followed by
ascending prior hold UUID order. All seats are checked before any write. The
PostgreSQL tests observe real overlapping lock waits, verify both commit/rollback
outcomes, and demonstrate that reversed input still acquires the lower UUID first.
Multi-seat requests use the existing `0005` schema; no migration was required.

## Expiry and explicit cleanup

`POST /holds/{hold_id}/checkout-eligibility` with JSON `{}` and the owner's
Bearer token checks ACTIVE state, expiry, and ownership of every historical
seat under ordered seat/hold locks. It returns the hold on success, 409 when
expired or allocation is lost, and 404 for missing/other customers' holds.
Expiry is inclusive: at `expires_at` eligibility fails even without cleanup.
This check releases its locks before replying. A new checkout repeats the check
in its own transaction, even if the earlier request succeeded.

Run cleanup explicitly from the project directory:

```powershell
.\.venv\Scripts\python.exe -m app.cleanup --limit 100
```

One invocation processes at most 100 candidate holds in one transaction. Repeat
to drain more work. It samples PostgreSQL time after acquiring sorted seat then
hold locks, expires elapsed ACTIVE holds and their pending bookings, and
clears only seat references still pointing to those expired holds. Historical
rows are retained. Previously
expired holds with remaining references are also cleaned; newer allocations are
preserved. Repeated runs are safe. There is no public cleanup endpoint or scheduler;
the command uses local database credentials. No schema change is required.

Tests control the internal database-clock sampling function (never an API input)
for just-before/equal/after expiry. PostgreSQL race tests observe real lock waits
between cleanup and eligibility checks, and cleanup versus reallocation.

## Checkout and simulated payments

Apply migrations through `0009` with `alembic upgrade head`. As the customer who owns
the hold, send a Bearer token and one `Idempotency-Key` header. Generate a new
key for each checkout and keep it for retries. A UUID works well.

```http
POST /holds/{hold_id}/checkout
Authorization: Bearer <access token>
Idempotency-Key: demo-order-42
Content-Type: application/json

{"scenario":"success"}
```

| Scenario | `simulation.outcome` | Local simulator behavior |
| --- | --- | --- |
| `success` | `SUCCEEDED` | Confirms only if the hold is live and owns every seat |
| `failure` | `FAILED` | Fails a live booking and releases its seats |
| `delay` | `DELAYED` | Waits 250 ms and leaves the attempt pending for a callback |

HTTP 201 means SeatFlow created a booking and payment attempt. Check
`booking_state` for confirmation. The response includes both states, booking ID,
hold ID, original expiry and a `simulation` object with the attempt ID, amount
in paise, currency and outcome. Immediate results include an event UUID.
A simulator timeout maps to `DELAYED`.

New checkouts recheck every seat and sum the hold's price snapshots. SeatFlow
commits the pending records before calling the simulator. Other transactions
can reclaim expired seats during the wait. Immediate results use the same
callback handler as delayed payments and recheck expiry under fresh locks.

Missing authentication returns 401. A new checkout returns 404 for a missing
hold or another customer's hold and 409 for an expired hold or lost seats.
Invalid scenarios and extra fields such as a price or customer ID return 422.

### Retrying a checkout

Keys are case-sensitive and scoped to the signed-in customer and checkout
operation. Use 1–128 ASCII letters, digits, periods, underscores, colons or
hyphens. A missing, repeated or invalid header returns 422.

| Request | Result |
| --- | --- |
| Same customer, key, hold and scenario | Original 201 response, including the same booking ID, attempt ID and simulator result |
| Same customer and key with a different hold or scenario | 409 conflict |
| New key on an already checked-out hold | 409 conflict |
| Different customers using the same key | Each can check out their own hold independently |
| First checkout rolls back before creating the booking | The key is available again |

A replay returns the original response even after expiry. It never renews
the hold, reclaims seats or calls the simulator again. If the original
simulation is still outstanding, a matching retry waits briefly. After one
second it can return 202 with `booking_id`, `attempt_id` and `Retry-After: 1`.
Retry with the same key and body. An interruption before the response is
saved can leave that checkout at 202 indefinitely. No automatic recovery
or key expiry is configured. Bookings created before migration `0007` have
no key to replay.

## Delivering a simulated payment callback

Immediate success and failure run locally during checkout. To resolve a delay
or demonstrate a repeated delivery, enable `POST /payments/callbacks` by setting
`SIMULATOR_CALLBACK_KEY` in private `.env` and restarting the app. Generate an
independent key using `python -c "import secrets; print(secrets.token_hex(32))"`.
Keep this key private. Customer login tokens do not authorize callbacks.
The HTTP endpoint returns 503 when the configured key is absent or shorter
than 32 characters, and 401 for missing or wrong credentials.

For a delayed checkout, copy the attempt ID, amount and currency from
`simulation`. Make a fresh event UUID with `python -c "import uuid; print(uuid.uuid4())"`.
Use the same UUID and body when redelivering the event. For an immediate
result, the entire `simulation` object is already a valid callback body.

```http
POST /payments/callbacks
X-Simulator-Key: <private simulator key>
Content-Type: application/json

{
  "event_id": "6d305275-2567-42e5-b0ea-8463e448b52b",
  "attempt_id": "<attempt UUID>",
  "amount_minor": 12500,
  "currency": "INR",
  "outcome": "SUCCEEDED"
}
```

Only `SUCCEEDED` and `FAILED` are terminal outcomes. A valid delivery returns
200 with both states, `refund_status` and the event disposition.

| Disposition | Meaning |
| --- | --- |
| `APPLIED` | The first terminal result settled this payment attempt |
| `DUPLICATE` | SeatFlow already processed this event ID and result |
| `REDUNDANT` | A new event ID repeated the settled outcome |
| `CONFLICT` | A new event ID contradicted it and was recorded for review |

An unknown attempt returns 404. Changing a known event's outcome or attempt,
or sending a different amount, returns 409. Invalid fields return 422.
Success at or after expiry leaves the booking EXPIRED and marks the payment
SUCCEEDED with refund status REQUIRED. This flag is for simulated review only.
The callback cannot reclaim seats from another customer. Retrying checkout
still returns the original receipt, even after a callback changes the booking.

Migration `0008` preserves existing pending records and checkout receipts.
It does not automatically apply older simulation results. Downgrading to
`0007` fails if existing states cannot be represented by the older schema.
Use a disposable database for migration round trips.

## Customer booking history and cancellation

Use the customer's Bearer token for these requests. Copy `booking_id` from
the checkout response or the history list.

| Method | Path | Result |
| --- | --- | --- |
| GET | `/bookings?limit=20&offset=0` | Your bookings, newest first |
| GET | `/bookings/{booking_id}` | One booking with current payment and refund status |
| POST | `/bookings/{booking_id}/cancel` | Cancel the booking with an empty body or `{}` |

History includes current event details, original seat prices and total in paise,
the hold deadline, and creation and cancellation times. A checkout retry still
returns the original receipt. Use booking detail to see subsequent callbacks
and cancellations. History shows elapsed pending bookings as EXPIRED even
before cleanup runs. Reads do not change stored state.

Pagination counts whole bookings, with limits from 1 to 100 and a nonnegative
offset. An empty page returns `[]`. Results use descending creation time and
booking UUID to break ties. Missing authentication returns 401. Missing and
other customers' bookings both return 404, including for the event organizer.
Malformed IDs, invalid pagination and extra cancellation fields return 422.

| Booking before cancellation | Outcome |
| --- | --- |
| PENDING, before the hold deadline | 200, CANCELLED. The hold is released and the payment can still settle |
| CONFIRMED | 200, CANCELLED. The payment stays SUCCEEDED with refund status REQUIRED |
| CANCELLED | 200 with the original cancellation time and current payment status |
| FAILED or EXPIRED, including the exact deadline for pending bookings | 409 with no cancellation |

Cancellation releases only seats still allocated to that booking. Repeating it
cannot affect a new customer. A successful payment arriving after cancellation
requires refund review and leaves the booking CANCELLED. Refunds are simulated
flags only. Migration `0009` preserves previous bookings. A downgrade to `0008`
is rejected if cancelled bookings exist.
