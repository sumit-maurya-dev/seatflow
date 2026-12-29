from time import sleep
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import IntegrityError

from app.holds import CurrentUser, DatabaseSession, require_checkout_eligible
from app.models import Booking, PaymentAttempt
from app.schemas import CheckoutInput, CheckoutResponse, PaymentScenario, SimulatedPayment

router = APIRouter(tags=["checkout"])


def simulate_payment(
    attempt_id: UUID, amount_minor: int, currency: str, scenario: PaymentScenario,
) -> SimulatedPayment:
    """Local demo only. A delayed attempt has no terminal result yet."""
    if scenario == "delay":
        sleep(0.25)
    outcomes = {"success": "SUCCEEDED", "failure": "FAILED", "delay": "DELAYED"}
    return SimulatedPayment(attempt_id=attempt_id, amount_minor=amount_minor,
                            currency=currency, outcome=outcomes[scenario])


@router.post("/holds/{hold_id}/checkout", response_model=CheckoutResponse, status_code=201)
def checkout(hold_id: UUID, data: CheckoutInput, session: DatabaseSession, user: CurrentUser):
    try:
        hold = require_checkout_eligible(session, user.id, hold_id)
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
    return CheckoutResponse(booking_id=booking_id, hold_id=hold_id, expires_at=expires_at,
                            booking_state="PENDING", payment_state="PENDING", simulation=simulation)
