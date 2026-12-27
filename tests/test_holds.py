from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import EventSeat, Hold, HoldSeat


@pytest.fixture
def held_seat(client, organizers):
    event = client.post("/events", json={"title": "Hold test", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z"}, headers=organizers[0][1]).json()
    seat = client.post(f"/events/{event['id']}/seats", json={"label": "A1", "price_minor": 12500}, headers=organizers[0][1]).json()
    return event, seat, f"/events/{event['id']}/seats/{seat['id']}/holds"


def test_hold_uses_authenticated_customer_and_database_time(client, organizers, held_seat, db_session):
    event, seat, path = held_seat
    before = db_session.scalar(select(func.clock_timestamp()))
    response = client.post(path, json={}, headers=organizers[1][1])
    after = db_session.scalar(select(func.clock_timestamp()))
    assert response.status_code == 201
    hold = response.json()
    assert hold["customer_id"] == organizers[1][0]
    assert hold["event_id"] == event["id"] and hold["state"] == "ACTIVE"
    assert before <= datetime.fromisoformat(hold["created_at"]) <= after
    assert datetime.fromisoformat(hold["expires_at"]) - datetime.fromisoformat(hold["created_at"]) == timedelta(minutes=5)
    assert hold["seats"] == [{"seat_id": seat["id"], "price_minor": 12500, "currency": "INR"}]
    assert client.get(f"/holds/{hold['id']}", headers=organizers[1][1]).json() == hold
    assert client.get(f"/holds/{hold['id']}", headers=organizers[0][1]).status_code == 404
    assert client.get(f"/holds/{hold['id']}").status_code == 401
    availability = client.get(f"/events/{event['id']}/seats").json()
    assert availability == [{**seat, "available": False}]
    assert "customer_id" not in availability[0] and "current_hold_id" not in availability[0]


def test_conflicts_leave_one_allocation_and_history_row(client, organizers, held_seat, db_session):
    _, seat, path = held_seat
    first = client.post(path, json={}, headers=organizers[0][1]).json()
    for _, headers in organizers:
        assert client.post(path, json={}, headers=headers).status_code == 409
    assert db_session.scalar(select(func.count()).select_from(HoldSeat).where(HoldSeat.seat_id == UUID(seat["id"]))) == 1
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id == UUID(first["id"])


def test_expired_hold_is_available_and_replaced_without_cleanup(client, organizers, held_seat, db_session):
    event, seat, path = held_seat
    first = client.post(path, json={}, headers=organizers[0][1]).json()
    db_session.execute(update(Hold).where(Hold.id == UUID(first["id"])).values(
        created_at=func.clock_timestamp() - text("interval '10 minutes'"),
        expires_at=func.clock_timestamp() - text("interval '5 minutes'")))
    db_session.commit()
    assert client.get(f"/events/{event['id']}/seats").json()[0]["available"] is True
    second = client.post(path, json={}, headers=organizers[1][1])
    assert second.status_code == 201
    assert second.json()["id"] != first["id"]
    db_session.expire_all()
    assert db_session.get(Hold, UUID(first["id"])).state == "EXPIRED"
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id == UUID(second.json()["id"])
    assert client.get(f"/events/{event['id']}/seats").json()[0]["available"] is False


def test_hold_input_and_resource_validation(client, organizers, held_seat, db_session):
    event, seat, path = held_seat
    headers = organizers[0][1]
    assert client.post(path, json={}).status_code == 401
    for data in ({"customer_id": organizers[1][0]}, {"expires_at": "2099-01-01T00:00:00Z"}, {"seat_ids": [seat["id"]]}):
        assert client.post(path, json=data, headers=headers).status_code == 422
    assert client.post(f"/events/{uuid4()}/seats/{seat['id']}/holds", json={}, headers=headers).status_code == 404
    assert client.post(f"/events/{event['id']}/seats/{uuid4()}/holds", json={}, headers=headers).status_code == 404
    assert client.post(f"/events/{event['id']}/seats/not-a-uuid/holds", json={}, headers=headers).status_code == 422
    assert client.get(f"/holds/{uuid4()}", headers=headers).status_code == 404
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id is None


def test_database_rejects_allocation_without_matching_history(client, organizers, held_seat, db_session):
    event, seat, path = held_seat
    hold = client.post(path, json={}, headers=organizers[0][1]).json()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(update(EventSeat).where(EventSeat.id == UUID(seat["id"])).values(current_hold_id=uuid4()))
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id == UUID(hold["id"])
    other_seat = client.post(f"/events/{event['id']}/seats", json={"label": "A2", "price_minor": 100}, headers=organizers[0][1]).json()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(update(EventSeat).where(EventSeat.id == UUID(other_seat["id"])).values(current_hold_id=UUID(hold["id"])))


@pytest.mark.parametrize("change", ["state", "expiry"])
def test_database_rejects_invalid_hold_state_or_deadline(client, organizers, held_seat, db_session, change):
    hold = client.post(held_seat[2], json={}, headers=organizers[0][1]).json()
    values = {"state": "UNKNOWN"} if change == "state" else {"expires_at": Hold.created_at}
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(update(Hold).where(Hold.id == UUID(hold["id"])).values(**values))
