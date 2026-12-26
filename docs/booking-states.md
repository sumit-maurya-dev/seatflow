# Booking state contract

This is the design for the later booking milestones, not an implemented booking
system. Day 7 implements only the public inventory/availability read. There are
no hold, booking, payment, callback, or allocation records or endpoints yet.

## Current schema and availability

`users` own `events`; `event_seats.event_id` references one event. A seat has a
stable UUID, a normalized label unique within that event, and a fixed integer
price in paise with currency INR. The event and user foreign keys restrict
deletion. Migration `0004` is still the schema head; Day 7 needs no migration.

`GET /events/{event_id}/seats` is public. It returns seat IDs, event IDs, labels,
prices, currency, and `available`. Today `available` is always true because no
allocation mechanism exists. An existing event with no seats returns `[]`;
an unknown event returns 404. Results use lexical label order then seat ID
(A1, A10, A2), limit 1-100 (default 20), and nonnegative offset. Responses use
`Cache-Control: no-store`. Reading never acquires ownership or changes inventory.

Even after holds exist, an availability response will be an advisory snapshot.
Another customer may acquire the seat before a subsequent hold request. The hold
transaction, rather than an earlier read or a client-supplied available flag,
must decide whether allocation succeeds. Pagination is not a reservation or an
atomic snapshot across multiple HTTP requests.

## Planned states and transitions

States below are contracts to implement and test in their roadmap milestones.
Each transition is guarded by ownership, current state, and allocation checks.

| Record | From | To | Condition and effect |
| --- | --- | --- | --- |
| Hold | absent | ACTIVE | All requested seats allocated atomically to one customer and one event; database assigns expiry |
| Hold | ACTIVE | CONSUMED | Valid payment confirmation before expiry; associated booking becomes CONFIRMED in the same transaction |
| Hold | ACTIVE | EXPIRED | Database time is at or beyond expiry; release only allocations still belonging to this hold |
| Hold | ACTIVE | RELEASED | Explicit abandonment/cancellation or terminal checkout failure; release only this hold's allocations |
| Booking | absent | PENDING | Owner starts checkout for a valid ACTIVE hold; copy fixed prices/currency and record a payment attempt |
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

## Planned schema responsibilities

These additions are deferred; names and migrations will be reviewed when used.

| Planned record/field | Responsibility |
| --- | --- |
| Hold | Customer, event, state, authoritative expiry and creation time |
| HoldSeat | Historical requested seats and their fixed price snapshots |
| EventSeat current allocation reference | One authoritative current hold reference per seat, changed under a seat-row lock |
| Booking / BookingSeat | One customer/event/hold, explicit state, immutable seat/price/currency snapshots |
| PaymentAttempt | Booking, simulator attempt identity, outcome, separate refund status; delayed result can outlive hold |
| IdempotencyRecord | Unique customer/operation/key, request fingerprint and recorded checkout outcome |
| Processed callback | Unique simulator event ID; deduplicated in the same transaction as state changes |
| OutboxEvent | Committed booking transition and eventual confirmation work persisted together |

The planned allocation reference identifies the hold that currently owns the
seat. For ACTIVE holds it blocks others until expiry; for CONSUMED holds it
continues to protect confirmed seats until cancellation releases them. Historical
HoldSeat or BookingSeat rows alone must not decide current ownership. A stale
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
| A late payment cannot reclaim a reallocated seat | Day 13 delayed success after expiry and a competing successful allocation |
| Same customer/key/request has one checkout outcome; changed payload conflicts | Day 12 repeated and concurrent checkout requests |
| Duplicate/out-of-order callbacks cannot regress states or duplicate effects | Day 13 callback tests with recorded event IDs and explicit transition guards |
| Customers see/cancel only their own bookings; organizers edit only their events | Day 14 customer isolation; event ownership tests already implemented |
| Repeated cancellation/refund processing is safe and seats release conditionally | Day 14 terminal-state and ownership checks |
| Background delivery failure never erases a valid booking | Days 15-16 transactional outbox, retry/deduplication, crash/restart tests |

Use short PostgreSQL transactions and a consistent seat-lock order. Never hold
transactions/locks open while waiting for the payment simulator. PostgreSQL is
authoritative; a cache is not an allocation guarantee. Worker delivery will be
at least once with deduplication, not a claim of universal exactly-once delivery.
None of the future concurrency, expiry, payment, or recovery guarantees has
been demonstrated by the current availability endpoint.
