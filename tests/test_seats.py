from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError

from app.models import Event, EventSeat

SEAT = {"label": "A1", "price_minor": 12500}


@pytest.fixture
def event(client, organizers):
    response = client.post("/events", json={"title": "Seat test", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z"}, headers=organizers[0][1])
    assert response.status_code == 201
    return response.json()


def test_owner_creates_seat_with_exact_integer_price(client, organizers, event, db_session):
    response = client.post(f"/events/{event['id']}/seats", json={**SEAT, "label": " a1 "}, headers=organizers[0][1])
    assert response.status_code == 201
    seat = response.json()
    assert seat == {"id": seat["id"], "event_id": event["id"], "label": "A1", "price_minor": 12500, "currency": "INR"}
    db_session.expire_all()
    stored = db_session.get(EventSeat, UUID(seat["id"]))
    assert stored.price_minor == 12500 and isinstance(stored.price_minor, int)
    assert stored.currency == "INR"


def test_duplicate_is_per_event_and_rolls_back(client, organizers, event, db_session):
    headers = organizers[0][1]
    path = f"/events/{event['id']}/seats"
    assert client.post(path, json=SEAT, headers=headers).status_code == 201
    assert client.post(path, json={**SEAT, "label": "a1", "price_minor": 999}, headers=headers).status_code == 409
    seats = db_session.scalars(select(EventSeat).where(EventSeat.event_id == UUID(event["id"]))).all()
    assert len(seats) == 1 and seats[0].price_minor == 12500
    assert client.post(path, json={**SEAT, "label": "A2"}, headers=headers).status_code == 201
    other_event = client.post("/events", json={key: event[key] for key in ("title", "venue", "starts_at")}, headers=headers).json()
    assert client.post(f"/events/{other_event['id']}/seats", json=SEAT, headers=headers).status_code == 201


def test_seat_creation_requires_event_owner(client, organizers, event, db_session):
    path = f"/events/{event['id']}/seats"
    before = db_session.scalar(select(func.count()).select_from(EventSeat))
    assert client.post(path, json=SEAT).status_code == 401
    assert client.post(path, json=SEAT, headers=organizers[1][1]).status_code == 403
    assert db_session.scalar(select(func.count()).select_from(EventSeat)) == before


@pytest.mark.parametrize("changes", [
    {"price_minor": -1}, {"price_minor": 12.5}, {"price_minor": 12500.0}, {"price_minor": "12500"},
    {"price_minor": True}, {"price_minor": None}, {"price_minor": 2_147_483_648},
    {"label": " "}, {"label": "A 1"}, {"label": "x" * 21}, {"label": "-A1"},
    {"currency": "USD"}, {"event_id": str(uuid4())},
])
def test_invalid_seat_does_not_insert(client, organizers, event, db_session, changes):
    before = db_session.scalar(select(func.count()).select_from(EventSeat))
    response = client.post(f"/events/{event['id']}/seats", json={**SEAT, **changes}, headers=organizers[0][1])
    assert response.status_code == 422
    assert db_session.scalar(select(func.count()).select_from(EventSeat)) == before


@pytest.mark.parametrize("price", [0, 2_147_483_647])
def test_price_boundaries(client, organizers, event, price):
    response = client.post(f"/events/{event['id']}/seats", json={**SEAT, "price_minor": price}, headers=organizers[0][1])
    assert response.status_code == 201
    assert response.json()["price_minor"] == price


def test_missing_or_invalid_event(client, organizers):
    assert client.post(f"/events/{uuid4()}/seats", json=SEAT, headers=organizers[0][1]).status_code == 404
    assert client.post("/events/not-a-uuid/seats", json=SEAT, headers=organizers[0][1]).status_code == 422


@pytest.mark.parametrize("changes", [
    {"price_minor": -1}, {"price_minor": None}, {"currency": "USD"}, {"currency": None},
    {"event_id": uuid4()}, {"label": " "}, {"label": "a1"}, {"label": "A 1"},
])
def test_postgresql_rejects_invalid_seat_rows(db_session, event, changes):
    values = {"id": uuid4(), "event_id": UUID(event["id"]), **SEAT, "currency": "INR", **changes}
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(insert(EventSeat).values(**values))


def test_postgresql_enforces_unique_label_and_restricts_event_deletion(db_session, event):
    event_id = UUID(event["id"])
    db_session.execute(insert(EventSeat).values(event_id=event_id, **SEAT))
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(insert(EventSeat).values(event_id=event_id, **SEAT))
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(delete(Event).where(Event.id == event_id))


def test_availability_is_public_read_only_and_preserves_seat_details(client, organizers, event, db_session):
    path = f"/events/{event['id']}/seats"
    seat = client.post(path, json=SEAT, headers=organizers[0][1]).json()
    before = db_session.scalar(select(func.count()).select_from(EventSeat))
    for _ in range(2):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == [{**seat, "available": True}]
    assert db_session.scalar(select(func.count()).select_from(EventSeat)) == before
    db_session.expire_all()
    stored = db_session.get(EventSeat, UUID(seat["id"]))
    assert stored.price_minor == seat["price_minor"] and stored.label == seat["label"]


def test_availability_scopes_seats_to_event(client, organizers, event):
    headers = organizers[0][1]
    other = client.post("/events", json={"title": "Other event", "venue": "Other hall", "starts_at": "2030-06-02T10:00:00Z"}, headers=headers).json()
    own = client.post(f"/events/{event['id']}/seats", json=SEAT, headers=headers).json()
    assert client.post(f"/events/{other['id']}/seats", json=SEAT, headers=headers).status_code == 201
    assert client.get(f"/events/{event['id']}/seats").json() == [{**own, "available": True}]


def test_availability_empty_missing_and_invalid_event(client, event):
    assert client.get(f"/events/{event['id']}/seats").json() == []
    assert client.get(f"/events/{uuid4()}/seats").status_code == 404
    assert client.get("/events/not-a-uuid/seats").status_code == 422


def test_availability_orders_labels_and_paginates(client, organizers, event):
    path = f"/events/{event['id']}/seats"
    headers = organizers[0][1]
    for label in ("B1", "A2", "A10", "A1"):
        assert client.post(path, json={**SEAT, "label": label}, headers=headers).status_code == 201
    assert [seat["label"] for seat in client.get(path).json()] == ["A1", "A10", "A2", "B1"]
    page = client.get(path, params={"limit": 2, "offset": 1})
    assert [seat["label"] for seat in page.json()] == ["A10", "A2"]
    assert client.get(path, params={"offset": 4}).json() == []


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": "invalid"}])
def test_availability_rejects_invalid_pagination(client, event, params):
    assert client.get(f"/events/{event['id']}/seats", params=params).status_code == 422
