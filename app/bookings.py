from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app import holds
from app.models import Booking, Event, EventSeat, Hold, HoldSeat, PaymentAttempt
from app.schemas import BookingResponse, BookingSeatResponse, CancellationInput

router = APIRouter(prefix="/bookings", tags=["bookings"])


def customer_bookings(
    session: Session, customer_id: UUID, *, booking_id: UUID | None = None, limit: int = 20, offset: int = 0,
) -> list[BookingResponse]:
    # An elapsed pending hold is ineffective even before cleanup persists EXPIRED.
    elapsed = (Hold.state == "EXPIRED") | (Hold.expires_at <= func.statement_timestamp())
    state = case(((Booking.state == "PENDING") & elapsed, "EXPIRED"), else_=Booking.state)
    query = (
        select(Booking.id.label("booking_id"), Booking.hold_id, Hold.event_id,
               Event.title.label("event_title"), Event.venue, Event.starts_at,
               Booking.created_at, Hold.expires_at.label("hold_expires_at"), Booking.cancelled_at,
               state.label("booking_state"), PaymentAttempt.state.label("payment_state"),
               PaymentAttempt.refund_status, Booking.total_minor, Booking.currency)
        .join_from(Booking, Hold).join_from(Hold, Event).join_from(Booking, PaymentAttempt)
        .where(Hold.customer_id == customer_id)
        .order_by(Booking.created_at.desc(), Booking.id.desc())
    )
    if booking_id is not None:
        query = query.where(Booking.id == booking_id)
    rows = session.execute(query.limit(limit).offset(offset)).mappings().all()
    if not rows:
        return []

    # Page whole bookings first, then fetch all their historical seats in one query.
    seats = {row["hold_id"]: [] for row in rows}
    for item, label in session.execute(
        select(HoldSeat, EventSeat.label).join(EventSeat, EventSeat.id == HoldSeat.seat_id)
        .where(HoldSeat.hold_id.in_(list(seats))).order_by(HoldSeat.seat_id)
    ):
        seats[item.hold_id].append(BookingSeatResponse(seat_id=item.seat_id, label=label,
                                                       price_minor=item.price_minor, currency=item.currency))
    return [BookingResponse(**row, seats=seats[row["hold_id"]]) for row in rows]


def customer_booking(session: Session, customer_id: UUID, booking_id: UUID) -> BookingResponse:
    matches = customer_bookings(session, customer_id, booking_id=booking_id)
    if not matches:
        raise HTTPException(status_code=404, detail="Booking not found")
    return matches[0]


def lock_booking(session: Session, hold_id: UUID):
    """Cancellation and callbacks lock seats, hold, booking and payment in that order."""
    hold, seats, owns_all = holds.lock_allocation(session, hold_id)
    booking = session.scalar(select(Booking).where(Booking.hold_id == hold_id)
                             .with_for_update().execution_options(populate_existing=True))
    attempt = session.scalar(select(PaymentAttempt).where(PaymentAttempt.booking_id == booking.id)
                             .with_for_update().execution_options(populate_existing=True))
    return hold, seats, owns_all, booking, attempt


def cancel_booking(session: Session, customer_id: UUID, booking_id: UUID) -> BookingResponse:
    """Caller commits or rolls back the cancellation and seat release together."""
    hold_id = session.scalar(select(Booking.hold_id).join(Hold)
                             .where(Booking.id == booking_id, Hold.customer_id == customer_id))
    if hold_id is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    hold, seats, _, booking, attempt = lock_booking(session, hold_id)
    if booking.state == "CANCELLED":
        return customer_booking(session, customer_id, booking_id)

    now = holds.database_now(session)
    if booking.state == "PENDING" and hold.state == "ACTIVE" and now < hold.expires_at:
        hold.state = "RELEASED"
    elif booking.state == "CONFIRMED":
        # CONSUMED remains the historical record of a successful confirmation.
        attempt.refund_status = "REQUIRED"
    else:
        raise HTTPException(status_code=409, detail="Booking cannot be cancelled")
    booking.state = "CANCELLED"
    booking.cancelled_at = now
    holds.release_seats(seats, hold_id)
    session.flush()
    return customer_booking(session, customer_id, booking_id)


@router.get("")
def booking_history(
    response: Response, session: holds.DatabaseSession, user: holds.CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[BookingResponse]:
    response.headers["Cache-Control"] = "no-store"
    return customer_bookings(session, user.id, limit=limit, offset=offset)


@router.get("/{booking_id}")
def booking_detail(
    booking_id: UUID, response: Response, session: holds.DatabaseSession, user: holds.CurrentUser,
) -> BookingResponse:
    response.headers["Cache-Control"] = "no-store"
    return customer_booking(session, user.id, booking_id)


@router.post("/{booking_id}/cancel")
def cancel(
    booking_id: UUID, response: Response, session: holds.DatabaseSession, user: holds.CurrentUser,
    data: CancellationInput | None = None,
) -> BookingResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        result = cancel_booking(session, user.id, booking_id)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
