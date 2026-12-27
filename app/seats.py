from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import Event, EventSeat, Hold, User
from app.schemas import SeatAvailabilityResponse, SeatInput, SeatResponse
from app.security import get_current_user

router = APIRouter(prefix="/events", tags=["seats"])


@router.get("/{event_id}/seats", response_model=list[SeatAvailabilityResponse])
def seat_availability(
    event_id: UUID,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if session.get(Event, event_id) is None:
        raise HTTPException(status_code=404, detail="Event not found")
    response.headers["Cache-Control"] = "no-store"
    available = or_(Hold.id.is_(None), Hold.state == "EXPIRED",
                    and_(Hold.state == "ACTIVE", Hold.expires_at <= func.statement_timestamp()))
    rows = session.execute(
        select(EventSeat, available).outerjoin(Hold, Hold.id == EventSeat.current_hold_id)
        .where(EventSeat.event_id == event_id)
        .order_by(EventSeat.label, EventSeat.id).limit(limit).offset(offset)
    ).all()
    return [{**SeatResponse.model_validate(seat).model_dump(), "available": free} for seat, free in rows]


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
