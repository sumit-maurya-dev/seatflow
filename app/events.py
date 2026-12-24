from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import Event, User
from app.schemas import EventInput, EventResponse
from app.security import get_current_user

router = APIRouter(prefix="/events", tags=["events"])
DatabaseSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("", response_model=EventResponse, status_code=201)
def create_event(data: EventInput, session: DatabaseSession, user: CurrentUser):
    event = Event(**data.model_dump(), organizer_id=user.id)
    session.add(event)
    session.commit()
    session.refresh(event)
    return event


@router.get("", response_model=list[EventResponse])
def list_events(
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return session.scalars(select(Event).order_by(Event.starts_at, Event.id).limit(limit).offset(offset)).all()


@router.get("/{event_id}", response_model=EventResponse)
def event_detail(event_id: UUID, session: DatabaseSession):
    event = session.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


@router.put("/{event_id}", response_model=EventResponse)
def update_event(event_id: UUID, data: EventInput, session: DatabaseSession, user: CurrentUser):
    event = session.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    if event.organizer_id != user.id:
        raise HTTPException(status_code=403, detail="Only the organizer can update this event")
    event.title = data.title
    event.venue = data.venue
    event.starts_at = data.starts_at
    session.commit()
    session.refresh(event)
    return event
