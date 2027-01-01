import os
from secrets import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import holds
from app.models import Booking, PaymentAttempt, PaymentCallback
from app.schemas import CallbackInput, CallbackResponse

router = APIRouter(tags=["payments"])
simulator_key = APIKeyHeader(name="X-Simulator-Key", auto_error=False)


def require_simulator(key: Annotated[str | None, Depends(simulator_key)]):
    expected = os.getenv("SIMULATOR_CALLBACK_KEY", "")
    if len(expected) < 32:
        raise HTTPException(status_code=503, detail="Simulator callbacks are disabled")
    if not key or not compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid simulator key")


def record_event(session: Session, event: CallbackInput, attempt: PaymentAttempt) -> str:
    """The attempt is locked. Only a new event on a pending attempt can change it."""
    disposition = "APPLIED"
    if attempt.state != "PENDING":
        disposition = "REDUNDANT" if attempt.state == event.outcome else "CONFLICT"
    inserted = session.scalar(
        insert(PaymentCallback).values(event_id=event.event_id, attempt_id=attempt.id,
                                       outcome=event.outcome, disposition=disposition)
        .on_conflict_do_nothing(index_elements=["event_id"]).returning(PaymentCallback.event_id)
    )
    if inserted is None:
        prior = session.get(PaymentCallback, event.event_id)
        if prior.attempt_id != attempt.id or prior.outcome != event.outcome:
            raise HTTPException(status_code=409, detail="Callback event ID already used for another result")
        return "DUPLICATE"
    return disposition


def apply_callback(session: Session, event: CallbackInput) -> CallbackResponse:
    """Record delivery and transition together. The caller owns the transaction."""
    hold_id = session.scalar(select(Booking.hold_id).join(PaymentAttempt)
                             .where(PaymentAttempt.id == event.attempt_id))
    if hold_id is None:
        raise HTTPException(status_code=404, detail="Payment attempt not found")

    hold, seats, owns_all = holds.lock_allocation(session, hold_id)
    booking = session.scalar(select(Booking).where(Booking.hold_id == hold_id)
                             .with_for_update().execution_options(populate_existing=True))
    attempt = session.get(PaymentAttempt, event.attempt_id, with_for_update=True, populate_existing=True)
    if event.amount_minor != booking.total_minor or event.currency != booking.currency:
        raise HTTPException(status_code=409, detail="Payment does not match booking total")

    disposition = record_event(session, event, attempt)
    if disposition == "APPLIED":
        now = holds.database_now(session)
        attempt.state = event.outcome
        if booking.state == "PENDING":
            if hold.state == "EXPIRED" or hold.expires_at <= now:
                booking.state = "EXPIRED"
            elif attempt.state == "SUCCEEDED" and hold.state == "ACTIVE" and owns_all:
                booking.state = "CONFIRMED"
                hold.state = "CONSUMED"
            else:
                booking.state = "FAILED"

        if booking.state != "CONFIRMED":
            if attempt.state == "SUCCEEDED":
                attempt.refund_status = "REQUIRED"
            if hold.state == "ACTIVE":
                hold.state = "EXPIRED" if booking.state == "EXPIRED" else "RELEASED"
            if hold.state in ("EXPIRED", "RELEASED"):
                for seat in seats:
                    if seat.current_hold_id == hold.id:
                        seat.current_hold_id = None

    return CallbackResponse(event_id=event.event_id, attempt_id=attempt.id, booking_id=booking.id,
                            disposition=disposition, booking_state=booking.state,
                            payment_state=attempt.state, refund_status=attempt.refund_status)


@router.post("/payments/callbacks", dependencies=[Depends(require_simulator)])
def payment_callback(event: CallbackInput, session: holds.DatabaseSession) -> CallbackResponse:
    try:
        result = apply_callback(session, event)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
