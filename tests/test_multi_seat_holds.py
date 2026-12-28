from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import EventSeat, Hold, HoldSeat


@pytest.fixture
def inventory(client, organizers):
    event = client.post("/events", json={"title": "Group booking", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z"}, headers=organizers[0][1]).json()
    seats = [client.post(f"/events/{event['id']}/seats", json={"label": f"A{i}", "price_minor": i * 100}, headers=organizers[0][1]).json() for i in range(1, 4)]
    return event, seats, f"/events/{event['id']}/holds"


def test_multi_seat_hold_has_one_owner_deadline_and_price_snapshots(client, organizers, inventory, db_session):
    event, seats, path = inventory
    ids = [seat["id"] for seat in seats]
    response = client.post(path, json={"seat_ids": ids[::-1]}, headers=organizers[1][1])
    assert response.status_code == 201
    hold = response.json()
    assert hold["customer_id"] == organizers[1][0] and hold["event_id"] == event["id"]
    assert hold["seats"] == sorted([{"seat_id": seat["id"], "price_minor": seat["price_minor"], "currency": "INR"} for seat in seats], key=lambda item: UUID(item["seat_id"]))
    assert client.get(f"/holds/{hold['id']}", headers=organizers[1][1]).json() == hold
    assert client.get(f"/holds/{hold['id']}", headers=organizers[0][1]).status_code == 404
    allocations = db_session.scalars(select(EventSeat.current_hold_id).where(EventSeat.event_id == UUID(event["id"]))).all()
    assert allocations == [UUID(hold["id"])] * 3
    assert all(not seat["available"] for seat in client.get(f"/events/{event['id']}/seats").json())


def test_conflict_rolls_back_entire_request_including_expiry_state(client, organizers, inventory, db_session):
    event, seats, path = inventory
    first = client.post(path, json={"seat_ids": [seats[0]["id"]]}, headers=organizers[0][1]).json()
    db_session.execute(update(Hold).where(Hold.id == UUID(first["id"])).values(
        created_at=func.clock_timestamp() - text("interval '10 minutes'"),
        expires_at=func.clock_timestamp() - text("interval '5 minutes'")))
    db_session.commit()
    busy = client.post(path, json={"seat_ids": [seats[2]["id"]]}, headers=organizers[0][1]).json()
    before = db_session.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == UUID(event["id"])))
    response = client.post(path, json={"seat_ids": [seat["id"] for seat in seats]}, headers=organizers[1][1])
    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == UUID(event["id"]))) == before
    assert db_session.get(Hold, UUID(first["id"])).state == "ACTIVE"
    assert [db_session.get(EventSeat, UUID(seat["id"])).current_hold_id for seat in seats] == [UUID(first["id"]), None, UUID(busy["id"])]
    # The otherwise-free seat can still be held in a subsequent request.
    assert client.post(path, json={"seat_ids": [seats[1]["id"]]}, headers=organizers[1][1]).status_code == 201


def test_missing_or_other_event_seat_leaves_no_partial_hold(client, organizers, inventory, db_session):
    event, seats, path = inventory
    other_event = client.post("/events", json={"title": "Other", "venue": "Hall", "starts_at": "2030-06-02T10:00:00Z"}, headers=organizers[0][1]).json()
    other_seat = client.post(f"/events/{other_event['id']}/seats", json={"label": "A1", "price_minor": 100}, headers=organizers[0][1]).json()
    for invalid in (str(uuid4()), other_seat["id"]):
        assert client.post(path, json={"seat_ids": [seats[0]["id"], invalid]}, headers=organizers[0][1]).status_code == 404
    assert db_session.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == UUID(event["id"]))) == 0
    assert all(seat["available"] for seat in client.get(f"/events/{event['id']}/seats").json())


def test_multi_seat_validation_and_authentication(client, organizers, inventory, db_session):
    event, seats, path = inventory
    valid = {"seat_ids": [seats[0]["id"]]}
    assert client.post(path, json=valid).status_code == 401
    for body in ({}, {"seat_ids": []}, {"seat_ids": [seats[0]["id"]] * 2},
                 {"seat_ids": [str(uuid4()) for _ in range(21)]}, {"seat_ids": ["bad-id"]},
                 {**valid, "customer_id": organizers[1][0]}, {**valid, "expires_at": "2099-01-01T00:00:00Z"}):
        assert client.post(path, json=body, headers=organizers[0][1]).status_code == 422
    assert db_session.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == UUID(event["id"]))) == 0


def test_database_error_after_history_insert_rolls_back_every_seat(client, organizers, inventory, db_session, monkeypatch):
    event, seats, path = inventory
    original_flush = db_session.flush

    def fail_on_allocation(*args, **kwargs):
        if any(isinstance(row, EventSeat) and row.current_hold_id is not None for row in db_session.dirty):
            raise IntegrityError("injected allocation failure", {}, RuntimeError("test-only failure"))
        return original_flush(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "flush", fail_on_allocation)
        with pytest.raises(IntegrityError, match="injected allocation failure"):
            client.post(path, json={"seat_ids": [seat["id"] for seat in seats]}, headers=organizers[0][1])
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == UUID(event["id"]))) == 0
    assert db_session.scalar(select(func.count()).select_from(HoldSeat).where(HoldSeat.event_id == UUID(event["id"]))) == 0
    assert all(db_session.get(EventSeat, UUID(seat["id"])).current_hold_id is None for seat in seats)


def test_maximum_twenty_seats_are_accepted(client, organizers, inventory, db_session):
    event, seats, path = inventory
    extra = [EventSeat(event_id=UUID(event["id"]), label=f"C{i}", price_minor=100) for i in range(17)]
    db_session.add_all(extra)
    db_session.commit()
    ids = [seat["id"] for seat in seats] + [str(seat.id) for seat in extra]
    response = client.post(path, json={"seat_ids": ids}, headers=organizers[0][1])
    assert response.status_code == 201
    assert len(response.json()["seats"]) == 20


def test_expired_multi_hold_can_be_reacquired_in_subsets(client, organizers, inventory, db_session):
    event, seats, path = inventory
    first = client.post(path, json={"seat_ids": [seat["id"] for seat in seats[:2]]}, headers=organizers[0][1]).json()
    db_session.execute(update(Hold).where(Hold.id == UUID(first["id"])).values(
        created_at=func.clock_timestamp() - text("interval '10 minutes'"),
        expires_at=func.clock_timestamp() - text("interval '5 minutes'")))
    db_session.commit()
    for group in (seats[:1], seats[1:]):
        assert client.post(path, json={"seat_ids": [seat["id"] for seat in group]}, headers=organizers[1][1]).status_code == 201
    assert db_session.get(Hold, UUID(first["id"])).state == "EXPIRED"
    assert db_session.scalar(select(func.count()).select_from(HoldSeat).where(HoldSeat.hold_id == UUID(first["id"]))) == 2
    assert all(not item["available"] for item in client.get(f"/events/{event['id']}/seats").json())
