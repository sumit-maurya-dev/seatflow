from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import Event, EventSeat, User
from app.schemas import SeatInput, SeatResponse
from app.security import get_current_user

router = APIRouter(prefix="/events", tags=["seats"])


@router.post("/{event_id}/seats", response_model=SeatResponse, status_code=201)
def create_seat(
    event_id: UUID,
    data: SeatInput,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
):
    event = session.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    if event.organizer_id != user.id:
        raise HTTPException(status_code=403, detail="Only the organizer can add seats to this event")
    seat = EventSeat(event_id=event_id, **data.model_dump())
    session.add(seat)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if getattr(error.orig, "sqlstate", None) == "23505" and error.orig.diag.constraint_name == "event_seats_event_label_key":
            raise HTTPException(status_code=409, detail="Seat label already exists for this event") from None
        raise
    session.refresh(seat)
    return seat
