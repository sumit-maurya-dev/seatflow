from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import EventSeat, Hold, HoldSeat, User
from app.schemas import HoldInput, HoldResponse
from app.security import get_current_user

router = APIRouter(tags=["holds"])
DatabaseSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]


def allocate_single_seat(session: Session, customer_id: UUID, event_id: UUID, seat_id: UUID) -> Hold:
    """Caller commits or rolls back; keep the seat lock through that transaction."""
    seat = session.scalar(
        select(EventSeat).where(EventSeat.id == seat_id, EventSeat.event_id == event_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if seat is None:
        raise HTTPException(status_code=404, detail="Seat not found for this event")
    now = session.scalar(select(func.clock_timestamp()))
    if seat.current_hold_id is not None:
        previous = session.get(Hold, seat.current_hold_id, populate_existing=True)
        if previous.state == "ACTIVE" and previous.expires_at <= now:
            previous.state = "EXPIRED"
        elif previous.state != "EXPIRED":
            raise HTTPException(status_code=409, detail="Seat is already held")
    hold = Hold(customer_id=customer_id, event_id=event_id, state="ACTIVE",
                created_at=now, expires_at=now + timedelta(minutes=5))
    session.add(hold)
    session.flush()
    session.add(HoldSeat(hold_id=hold.id, seat_id=seat.id, event_id=event_id,
                         price_minor=seat.price_minor, currency=seat.currency))
    session.flush()
    seat.current_hold_id = hold.id
    session.flush()
    return hold


@router.post("/events/{event_id}/seats/{seat_id}/holds", response_model=HoldResponse, status_code=201)
def create_hold(event_id: UUID, seat_id: UUID, data: HoldInput, session: DatabaseSession, user: CurrentUser):
    try:
        hold = allocate_single_seat(session, user.id, event_id, seat_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(hold)
    return hold


@router.get("/holds/{hold_id}", response_model=HoldResponse)
def hold_detail(hold_id: UUID, session: DatabaseSession, user: CurrentUser):
    hold = session.scalar(select(Hold).where(Hold.id == hold_id, Hold.customer_id == user.id))
    if hold is None:
        raise HTTPException(status_code=404, detail="Hold not found")
    return hold
