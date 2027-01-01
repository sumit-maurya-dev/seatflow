from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import Booking, EventSeat, Hold, HoldSeat, User
from app.schemas import HoldInput, HoldResponse, MultiSeatHoldInput
from app.security import get_current_user

router = APIRouter(tags=["holds"])
DatabaseSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]


def database_now(session: Session):
    return session.scalar(select(func.clock_timestamp()))


def mark_expired(session: Session, holds: list[Hold]):
    """Caller has locked the seats and verified expiry under the hold locks."""
    if not holds:
        return
    for hold in holds:
        hold.state = "EXPIRED"
    session.execute(update(Booking).where(Booking.hold_id.in_([h.id for h in holds]),
                                          Booking.state == "PENDING").values(state="EXPIRED"))


def allocate_seats(session: Session, customer_id: UUID, event_id: UUID, seat_ids: list[UUID]) -> Hold:
    """Caller commits or rolls back; retain ordered row locks until then."""
    if not 1 <= len(seat_ids) <= 20 or len(set(seat_ids)) != len(seat_ids):
        raise HTTPException(status_code=422, detail="Request 1–20 unique seat IDs")
    seats = session.scalars(
        select(EventSeat).where(EventSeat.id.in_(seat_ids), EventSeat.event_id == event_id)
        .order_by(EventSeat.id).with_for_update().execution_options(populate_existing=True)
    ).all()
    if len(seats) != len(seat_ids):
        raise HTTPException(status_code=404, detail="Seat not found for this event")
    previous_ids = {seat.current_hold_id for seat in seats if seat.current_hold_id is not None}
    previous = []
    if previous_ids:
        previous = session.scalars(
            select(Hold).where(Hold.id.in_(previous_ids)).order_by(Hold.id)
            .with_for_update().execution_options(populate_existing=True)
        ).all()
    # Lock shared expired hold rows consistently too, including disjoint seat sets.
    now = database_now(session)
    for old in previous:
        if old.state != "EXPIRED" and not (old.state == "ACTIVE" and old.expires_at <= now):
            raise HTTPException(status_code=409, detail="One or more seats are already held")
    mark_expired(session, previous)
    hold = Hold(customer_id=customer_id, event_id=event_id, state="ACTIVE",
                created_at=now, expires_at=now + timedelta(minutes=5))
    session.add(hold)
    session.flush()
    session.add_all([HoldSeat(hold_id=hold.id, seat_id=seat.id, event_id=event_id,
                             price_minor=seat.price_minor, currency=seat.currency) for seat in seats])
    session.flush()
    for seat in seats:
        seat.current_hold_id = hold.id
    session.flush()
    return hold


def commit_hold(session: Session, customer_id: UUID, event_id: UUID, seat_ids: list[UUID]) -> Hold:
    try:
        hold = allocate_seats(session, customer_id, event_id, seat_ids)
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(hold)
    return hold


@router.post("/events/{event_id}/seats/{seat_id}/holds", response_model=HoldResponse, status_code=201)
def create_hold(event_id: UUID, seat_id: UUID, data: HoldInput, session: DatabaseSession, user: CurrentUser):
    return commit_hold(session, user.id, event_id, [seat_id])


@router.post("/events/{event_id}/holds", response_model=HoldResponse, status_code=201)
def create_multi_seat_hold(event_id: UUID, data: MultiSeatHoldInput, session: DatabaseSession, user: CurrentUser):
    return commit_hold(session, user.id, event_id, data.seat_ids)


@router.get("/holds/{hold_id}", response_model=HoldResponse)
def hold_detail(hold_id: UUID, session: DatabaseSession, user: CurrentUser):
    hold = session.scalar(select(Hold).where(Hold.id == hold_id, Hold.customer_id == user.id))
    if hold is None:
        raise HTTPException(status_code=404, detail="Hold not found")
    return hold


def lock_allocation(session: Session, hold_id: UUID):
    """Use the same seat-then-hold lock order for checkout, callbacks and cancellation."""
    history = session.scalars(select(HoldSeat.seat_id).where(HoldSeat.hold_id == hold_id)).all()
    seats = session.scalars(select(EventSeat).where(EventSeat.id.in_(history)).order_by(EventSeat.id)
                            .with_for_update().execution_options(populate_existing=True)).all()
    hold = session.scalar(select(Hold).where(Hold.id == hold_id).with_for_update()
                          .execution_options(populate_existing=True))
    owns_all = bool(seats) and len(seats) == len(history) and all(s.current_hold_id == hold_id for s in seats)
    return hold, seats, owns_all


def release_seats(seats: list[EventSeat], hold_id: UUID):
    for seat in seats:
        if seat.current_hold_id == hold_id:
            seat.current_hold_id = None


def require_checkout_eligible(session: Session, customer_id: UUID, hold_id: UUID) -> Hold:
    if session.scalar(select(Hold.id).where(Hold.id == hold_id, Hold.customer_id == customer_id)) is None:
        raise HTTPException(status_code=404, detail="Hold not found")
    hold, _, owns_all = lock_allocation(session, hold_id)
    if hold.state != "ACTIVE" or hold.expires_at <= database_now(session) or not owns_all:
        raise HTTPException(status_code=409, detail="Hold is expired or no longer owns every seat")
    return hold


@router.post("/holds/{hold_id}/checkout-eligibility", response_model=HoldResponse)
def checkout_eligibility(hold_id: UUID, data: HoldInput, session: DatabaseSession, user: CurrentUser):
    try:
        return HoldResponse.model_validate(require_checkout_eligible(session, user.id, hold_id))
    finally:
        session.rollback()
