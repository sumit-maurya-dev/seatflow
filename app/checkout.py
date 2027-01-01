from time import monotonic, sleep
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.holds import CurrentUser, DatabaseSession, require_checkout_eligible
from app.models import Booking, CheckoutRequest, PaymentAttempt
from app.payments import apply_callback
from app.schemas import CallbackInput, CheckoutInput, CheckoutResponse, PaymentScenario, SimulatedPayment

router = APIRouter(tags=["checkout"])


def checkout_key(
    request: Request,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")],
) -> str:
    if len(request.headers.getlist("Idempotency-Key")) != 1:
        raise HTTPException(status_code=422, detail="Send exactly one Idempotency-Key header")
    return idempotency_key


def simulate_payment(
    attempt_id: UUID, amount_minor: int, currency: str, scenario: PaymentScenario,
) -> SimulatedPayment:
    """Local demo only. A delayed attempt has no terminal result yet."""
    if scenario == "delay":
        sleep(0.25)
    outcomes = {"success": "SUCCEEDED", "failure": "FAILED", "delay": "DELAYED"}
    return SimulatedPayment(event_id=None if scenario == "delay" else uuid4(),
                            attempt_id=attempt_id, amount_minor=amount_minor,
                            currency=currency, outcome=outcomes[scenario])


def replay_checkout(session: Session, customer_id: UUID, key: str, hold_id: UUID, scenario: PaymentScenario):
    """Wait briefly for the first simulator call, releasing the connection between reads."""
    deadline = monotonic() + 1
    while True:
        try:
            record = session.get(CheckoutRequest, (customer_id, key))
            if record.hold_id != hold_id or record.scenario != scenario:
                raise HTTPException(status_code=409, detail="Idempotency key already used for a different checkout")
            if record.response is not None:
                return CheckoutResponse.model_validate(record.response)
            if monotonic() >= deadline:
                booking_id, attempt_id = session.execute(
                    select(Booking.id, PaymentAttempt.id).join(PaymentAttempt).where(Booking.hold_id == hold_id)
                ).one()
                return JSONResponse(status_code=202, headers={"Retry-After": "1"}, content={
                    "booking_id": str(booking_id), "attempt_id": str(attempt_id),
                    "detail": "Checkout recorded. Retry with the same key for the simulator result.",
                })
        finally:
            session.rollback()
        sleep(0.05)


@router.post("/holds/{hold_id}/checkout", response_model=CheckoutResponse, status_code=201,
             response_model_exclude_none=True,
             responses={202: {"description": "Checkout recorded, simulator result unavailable"}})
def checkout(
    hold_id: UUID, data: CheckoutInput, session: DatabaseSession, user: CurrentUser,
    idempotency_key: Annotated[str, Depends(checkout_key)],
):
    customer_id = user.id
    try:
        # A competing insert waits for the first transaction to commit or roll back.
        claimed = session.scalar(
            insert(CheckoutRequest).values(customer_id=customer_id, key=idempotency_key,
                                           hold_id=hold_id, scenario=data.scenario)
            .on_conflict_do_nothing(index_elements=["customer_id", "key"]).returning(CheckoutRequest.key)
        )
        if claimed is None:
            return replay_checkout(session, customer_id, idempotency_key, hold_id, data.scenario)

        hold = require_checkout_eligible(session, customer_id, hold_id)
        total = sum(seat.price_minor for seat in hold.seats)
        currency = hold.seats[0].currency
        booking = Booking(hold_id=hold.id, state="PENDING", total_minor=total, currency=currency)
        session.add(booking)
        session.flush()
        attempt = PaymentAttempt(booking_id=booking.id, state="PENDING")
        session.add(attempt)
        session.flush()
        # Accessing expired ORM objects after commit would start another transaction.
        booking_id, attempt_id, expires_at = booking.id, attempt.id, hold.expires_at
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if getattr(error.orig, "sqlstate", None) == "23505" and error.orig.diag.constraint_name == "bookings_hold_key":
            raise HTTPException(status_code=409, detail="Checkout already started for this hold") from None
        raise
    except Exception:
        session.rollback()
        raise

    try:
        simulation = simulate_payment(attempt_id, total, currency, data.scenario)
    except TimeoutError:
        # A lost response is not evidence of a declined payment.
        simulation = SimulatedPayment(attempt_id=attempt_id, amount_minor=total,
                                      currency=currency, outcome="DELAYED")
    with session.begin():
        if simulation.outcome == "DELAYED":
            # The hold may have expired or a callback may have arrived during the wait.
            booking_state, payment_state = session.execute(
                select(Booking.state, PaymentAttempt.state).join(PaymentAttempt).where(Booking.id == booking_id)
            ).one()
        else:
            event = CallbackInput.model_validate(simulation.model_dump())
            result = apply_callback(session, event)
            booking_state, payment_state = result.booking_state, result.payment_state
        response = CheckoutResponse(booking_id=booking_id, hold_id=hold_id, expires_at=expires_at,
                                    booking_state=booking_state, payment_state=payment_state, simulation=simulation)
        session.execute(
            update(CheckoutRequest)
            .where(CheckoutRequest.customer_id == customer_id, CheckoutRequest.key == idempotency_key)
            .values(response=response.model_dump(mode="json", exclude_none=True))
        )
    return response
