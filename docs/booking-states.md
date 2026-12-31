# Booking state contract

SeatFlow supports atomic holds, availability, explicit cleanup, and pending
checkout with a local payment simulator. The transition tables also describe
planned callback processing, confirmation, and cancellation.

## Current schema and availability

`users` own `events`; `event_seats.event_id` references one event. A seat has a
stable UUID, a normalized label unique within that event, and a fixed integer
price in paise with currency INR. The event and user foreign keys restrict
deletion. Migration `0005` adds holds, hold_seats, and event_seats.current_hold_id.
Composite foreign keys bind a hold and its historical seat to the same event;
the current-hold reference must match a historical row for that exact seat.

`GET /events/{event_id}/seats` is public. It returns seat IDs, event IDs, labels,
prices, currency, and `available`. Availability is derived from the current hold
and PostgreSQL statement time. An unallocated seat, an EXPIRED hold, or an ACTIVE
hold whose expiry has passed is available. Live holds are unavailable. This read
does not expire or clean up rows. An existing event with no seats returns `[]`;
an unknown event returns 404. Results use lexical label order then seat ID
(A1, A10, A2), limit 1-100 (default 20), and nonnegative offset. Responses use
`Cache-Control: no-store`. Reading never acquires ownership or changes inventory.

An availability response is an advisory snapshot.
Another customer may acquire the seat before a subsequent hold request. The hold
transaction, rather than an earlier read or a client-supplied available flag,
must decide whether allocation succeeds. Pagination is not a reservation or an
atomic snapshot across multiple HTTP requests.

## Current checkout transaction

`POST /holds/{hold_id}/checkout` authenticates the customer. Each new checkout
rechecks eligibility under ordered seat and hold locks. Migration `0006` allows
one booking per hold and one payment attempt per booking. The booking uses its
hold for the customer, event, deadline, and retained per-seat price history.
It stores the sum in a 64-bit integer because a group can exceed the maximum
32-bit price of one seat. All prices are in INR paise.

### Checkout retries

Migration `0007` adds `checkout_requests`. Its primary key pairs the authenticated
customer ID with the case-sensitive `Idempotency-Key` header. The table is
specific to checkout. The parsed hold UUID and validated scenario describe
the full request, so JSON whitespace and field order have no effect.

1. Insert the key with PostgreSQL `ON CONFLICT DO NOTHING` before taking seat
   locks. A competing insert waits for the first transaction. If the first
   transaction rolls back, the waiting request can claim the key.
2. The winner validates ownership and expiry, then commits the key, PENDING
   booking and PENDING payment attempt together. A deferred foreign key checks
   that the booking for this hold exists at commit. Failed checks and failed
   inserts release the key and skip simulation. A new key cannot bypass the
   one-booking-per-hold constraint.
3. Only the winner calls the simulator, with no open transaction. A short
   second transaction saves the original 201 response as JSONB before sending
   it. A simulator timeout produces a saved DELAYED outcome. Both lifecycle
   states stay PENDING for every scenario. Applying a result is planned for Day 13.
4. A duplicate compares the hold ID and scenario. Any change returns 409.
   A match replays the saved response without checking live eligibility again.
   This is a historical receipt. Cleanup and reacquisition can still expire the
   hold, and replay cannot disturb a new allocation.

While the response is missing, a matching retry checks again every 50 ms for
up to one second, releasing the database connection between reads. It then
returns 202 with the original booking and attempt IDs and `Retry-After: 1`.
A crash after the booking commits but before the response is saved can leave
the result unavailable indefinitely. Retries never repeat the payment call.
There is no automatic reconciliation or record expiry.

## States and transitions

The database currently accepts ACTIVE and EXPIRED holds and only PENDING
bookings and payment attempts. Other transitions below describe planned
behavior and require further migrations and tests.

| Record | From | To | Condition and effect |
| --- | --- | --- | --- |
| Hold | absent | ACTIVE | All requested seats allocated atomically to one customer and one event; database assigns expiry |
| Hold | ACTIVE | CONSUMED | Valid payment confirmation before expiry; associated booking becomes CONFIRMED in the same transaction |
| Hold | ACTIVE | EXPIRED | Database time is at or beyond expiry; release only allocations still belonging to this hold |
| Hold | ACTIVE | RELEASED | Explicit abandonment/cancellation or terminal checkout failure; release only this hold's allocations |
| Booking | absent | PENDING | Owner starts checkout for a valid ACTIVE hold, preserving its seat snapshots and recording the total, currency and payment attempt |
| Booking | PENDING | CONFIRMED | Recorded successful payment, unexpired hold, and every allocation still owned by that hold |
| Booking | PENDING | FAILED | Terminal payment failure; release the associated ACTIVE hold |
| Booking | PENDING | EXPIRED | Hold/checkout deadline reached; no confirmation permitted |
| Booking | PENDING | CANCELLED | Customer cancels before confirmation; release its hold |
| Booking | CONFIRMED | CANCELLED | Owner cancels; release its allocations and record simulated refund requirement atomically |
| Payment attempt | absent | PENDING | Persist before calling simulator outside database locks |
| Payment attempt | PENDING | SUCCEEDED | Accept authoritative success; confirm booking only if its independent guards still pass |
| Payment attempt | PENDING | FAILED | Accept authoritative failure; booking cannot confirm from this attempt |

Hold CONSUMED, EXPIRED, and RELEASED are terminal. A CONSUMED hold is historical
proof of confirmation, not an expiring reservation. Booking FAILED, EXPIRED,
and CANCELLED are terminal. CONFIRMED permits only cancellation. Cancellation
does not turn a successful payment into a failed payment.

Payment SUCCEEDED and FAILED are terminal outcomes for an attempt. The first
accepted authoritative terminal simulator outcome wins. Duplicate outcomes are
no-ops; contradictory later outcomes are recorded for review without reversing
the booking or reclaiming seats. A simulator timeout or lost response leaves the
attempt PENDING until an authoritative outcome is reconciled. A booking may
already be expired or cancelled while its payment attempt is still pending.

## Expiry, late success, and simulated refunds

- A hold is live only while database time is strictly less than `expires_at`.
  The expiry boundary is inclusive: at equality checkout/confirmation fails.
- Evaluate database time after acquiring the relevant locks. Cleanup is not
  required for an expired hold to be invalid. Cleanup and checkout must use the
  same guarded transitions so neither can release another customer's allocation.
- Checkout cannot extend a hold. Its deadline must not exceed the hold deadline.
  Recheck expiry and allocation when applying the payment result, even if the
  checkout request was valid before the simulator call.
- A late authoritative success is recorded as payment SUCCEEDED, but an expired,
  failed, or cancelled booking stays terminal. Never reclaim released seats.
  Record a separate simulated refund requirement for that successful payment.
- A successful payment followed by cancellation also requires a simulated full
  refund. The planned refund status is NONE -> REQUIRED -> REFUNDED, separate
  from the payment outcome. Repeated cancellation/callback/refund processing
  cannot create another logical refund. This simulator never transfers money.

## Schema responsibilities

| Record or field | Responsibility |
| --- | --- |
| Hold (implemented) | Customer, event, state, database-clock expiry and creation time |
| HoldSeat (implemented) | Historical requested seats and fixed price/currency snapshots; one row per requested seat |
| EventSeat current allocation reference (implemented) | One authoritative current hold reference per seat, changed under a seat-row lock |
| Booking (implemented) | One hold, PENDING state, total, currency and creation time. Its HoldSeat rows supply the fixed seat prices |
| PaymentAttempt (implemented) | Attempt ID, booking and PENDING state. Terminal results and refund status are planned |
| CheckoutRequest (implemented) | Customer and key, original hold and scenario, saved checkout response |
| Processed callback | Unique simulator event ID; deduplicated in the same transaction as state changes |
| OutboxEvent | Committed booking transition and eventual confirmation work persisted together |

The current allocation reference identifies the hold that owns the
seat. For ACTIVE holds it blocks others until expiry; for CONSUMED holds it
continues to protect confirmed seats until cancellation releases them. Historical
HoldSeat rows alone must not decide current ownership. A stale
cleanup/cancellation must compare the current reference before clearing it.
Use event-scoped foreign keys/validation so a hold cannot reference another
event's seats. A booking cannot span events or currencies. Allocation fields
must be excluded from public creation/update input.

## Invariants and required evidence

| Rule | Required verification milestone |
| --- | --- |
| Competing customers cannot own conflicting active allocations | Day 8 PostgreSQL transactions that genuinely compete for one seat |
| Multi-seat holds are all-or-nothing, with consistent lock ordering | Day 9 overlapping PostgreSQL transactions; rollback leaves no partial allocation |
| Expired holds never confirm, even if cleanup has not run | Day 10 expiry boundary and cleanup/checkout races; repeat at confirmation in Day 13 |
| Simulator delay cannot prevent seat reuse | Day 11 independent PostgreSQL session reads committed pending records and reallocates both seats at expiry while simulation waits |
| A late payment cannot reclaim a reallocated seat | Day 13 delayed success after expiry and a competing successful allocation |
| Retries share one checkout outcome and changed requests conflict | Day 12 PostgreSQL tests observe competing key inserts, replay, conflicting holds and rollback. API tests cover customer isolation and an interrupted response |
| Duplicate/out-of-order callbacks cannot regress states or duplicate effects | Day 13 callback tests with recorded event IDs and explicit transition guards |
| Customers see/cancel only their own bookings; organizers edit only their events | Day 14 customer isolation; event ownership tests already implemented |
| Repeated cancellation/refund processing is safe and seats release conditionally | Day 14 terminal-state and ownership checks |
| Background delivery failure never erases a valid booking | Days 15-16 transactional outbox, retry/deduplication, crash/restart tests |

Use short PostgreSQL transactions and a consistent seat-lock order. Never hold
transactions/locks open while waiting for the payment simulator. PostgreSQL is
authoritative; a cache is not an allocation guarantee. Worker delivery will be
at least once with deduplication, not a claim of universal exactly-once delivery.
The Day 8 PostgreSQL tests observe the second transaction blocked on the first
seat lock using pg_blocking_pids. Committing the first transaction makes the
second conflict; rolling back lets the second win without orphaned history.
Day 9 tests add overlapping multi-seat requests and verify no partial allocations
after conflicts or rollback. A lock-chain test blocks the higher UUID and shows
that reversed input has already locked the lower UUID. Day 10 tests cover the
expiry guard and explicit cleanup under competing locks. Day 11 tests repeat
the guard during checkout and check rollback on a payment insert failure.
Confirmation races and recovery remain deferred.

## Current allocation transaction

The API locks all requested seat rows with SELECT FOR UPDATE in ascending UUID
order, then locks their prior hold rows in ascending hold UUID order. Shared
expired holds need this second order even for disjoint requested seat sets.
All allocation-changing paths must follow seat-lock then hold-lock order. It
checks the entire set using fresh values and samples PostgreSQL clock_timestamp
after the locks. A live hold returns 409 even for a repeat by the same customer.
Only after every seat passes validation does it mark old expired holds EXPIRED.
It writes one new ACTIVE hold, all historical seat/price snapshots, and every
current-hold reference in one transaction. Its fixed five-minute
deadline is calculated from the sampled database time, not the client clock.
All changes commit together or roll back. No external service calls run under this lock.

GET /holds/{id} returns only the authenticated customer's hold, otherwise 404.
It reports stored lifecycle state plus expiry; an elapsed hold may remain stored
as ACTIVE until reacquired or explicitly cleaned. Such a hold
is already ineffective by time and does not block reacquisition. Historical
rows retain their customer and prices after the current allocation changes.

Explicit cleanup (`python -m app.cleanup --limit 100`) selects a bounded candidate
batch, locks all historical seat rows globally by UUID, then candidate holds by
UUID, and resamples database time. It clears only pointers still belonging to
expired candidates. Candidate selection can be stale; lock-time rechecks and
pointer comparisons preserve intervening allocations. Batch changes commit
together; failure rolls them back. No scheduler is configured.

POST /events/{event_id}/holds accepts 1–20 unique seat IDs from one event.
The single-seat endpoint calls the same allocator with a one-item list. Missing
or foreign-event seats fail the entire request. Hold history, allocation pointers,
and expiry-state changes roll back together on any conflict or database failure.
The HoldSeat schema introduced in `0005` supports multiple rows.
