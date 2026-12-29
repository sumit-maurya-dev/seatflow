from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.exc import IntegrityError

from app import checkout, holds
from app.models import Booking, EventSeat, Hold, PaymentAttempt


@pytest.fixture
def held_seats(client, organizers):
    owner, customer = organizers[0][1], organizers[1][1]
    show = client.post("/events", headers=owner, json={
        "title": "Checkout", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z",
    }).json()
    path = f"/events/{show['id']}"
    seats = [client.post(f"{path}/seats", headers=owner, json={
        "label": f"A{i}", "price_minor": price,
    }).json() for i, price in enumerate([2_147_483_647, 125])]
    hold = client.post(f"{path}/holds", headers=customer, json={"seat_ids": [s["id"] for s in seats]})
    assert hold.status_code == 201
    return hold.json()


@pytest.mark.parametrize("scenario,outcome", [
    ("success", "SUCCEEDED"), ("failure", "FAILED"), ("delay", "DELAYED"),
])
def test_checkout_uses_hold_prices_and_stays_pending(client, organizers, held_seats, db_session, scenario, outcome):
    hold_id = UUID(held_seats["id"])
    # Even a later inventory price change must not change the agreed price.
    db_session.execute(update(EventSeat).where(EventSeat.current_hold_id == hold_id).values(price_minor=1))
    db_session.commit()
    response = client.post(f"/holds/{hold_id}/checkout", json={"scenario": scenario}, headers=organizers[1][1])
    assert response.status_code == 201
    data = response.json()
    booking = db_session.get(Booking, UUID(data["booking_id"]))
    payment = db_session.get(PaymentAttempt, UUID(data["simulation"]["attempt_id"]))
    assert booking.hold_id == hold_id and payment.booking_id == booking.id
    assert data["hold_id"] == held_seats["id"]
    assert data["booking_state"] == booking.state == "PENDING"
    assert data["payment_state"] == payment.state == "PENDING"
    assert data["simulation"]["outcome"] == outcome
    assert data["simulation"]["amount_minor"] == booking.total_minor == 2_147_483_772
    assert data["simulation"]["currency"] == booking.currency == "INR"
    assert data["expires_at"] == held_seats["expires_at"]
    assert client.get(f"/holds/{hold_id}", headers=organizers[1][1]).json() == held_seats
    assert all(db_session.get(EventSeat, UUID(s["seat_id"])).current_hold_id == hold_id for s in held_seats["seats"])


def test_checkout_requires_owner_and_only_accepts_scenario(client, organizers, held_seats, db_session, monkeypatch):
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Invalid checkout reached simulator"))
    path = f"/holds/{held_seats['id']}/checkout"
    valid = {"scenario": "success"}
    customer = organizers[1][1]
    assert client.post(path, json=valid).status_code == 401
    assert client.post(path, json=valid, headers=organizers[0][1]).status_code == 404
    assert client.post(f"/holds/{uuid4()}/checkout", json=valid, headers=customer).status_code == 404
    for body in ({}, {"scenario": "unknown"}, {**valid, "amount_minor": 0},
                 {**valid, "customer_id": organizers[0][0]}, {**valid, "payment_state": "SUCCEEDED"}):
        assert client.post(path, json=body, headers=customer).status_code == 422
    assert db_session.scalar(select(Booking.id).where(Booking.hold_id == UUID(held_seats["id"]))) is None


@pytest.mark.parametrize("problem", ["expired", "lost_seat"])
def test_checkout_rechecks_live_allocation(client, organizers, held_seats, db_session, monkeypatch, problem):
    hold_id = UUID(held_seats["id"])
    customer = organizers[1][1]
    path = f"/holds/{hold_id}/checkout"
    assert client.post(f"{path}-eligibility", json={}, headers=customer).status_code == 200
    if problem == "expired":
        deadline = datetime.fromisoformat(held_seats["expires_at"])
        monkeypatch.setattr(holds, "database_now", lambda session: deadline)
    else:
        db_session.get(EventSeat, UUID(held_seats["seats"][0]["seat_id"])).current_hold_id = None
        db_session.commit()
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Ineligible hold reached simulator"))
    assert client.post(path, json={"scenario": "success"}, headers=customer).status_code == 409
    assert db_session.scalar(select(Booking.id).where(Booking.hold_id == hold_id)) is None


def test_second_checkout_conflicts_before_simulation(client, organizers, held_seats, db_session, monkeypatch):
    path = f"/holds/{held_seats['id']}/checkout"
    customer = organizers[1][1]
    first = client.post(path, json={"scenario": "delay"}, headers=customer)
    assert first.status_code == 201
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Second payment attempted"))
    assert client.post(path, json={"scenario": "success"}, headers=customer).status_code == 409
    booking_id = UUID(first.json()["booking_id"])
    assert db_session.scalars(select(Booking.id).where(Booking.hold_id == UUID(held_seats["id"]))).all() == [booking_id]
    attempts = db_session.scalars(select(PaymentAttempt.id).where(PaymentAttempt.booking_id == booking_id)).all()
    assert attempts == [UUID(first.json()["simulation"]["attempt_id"])]


def test_payment_insert_failure_rolls_back_booking(client, organizers, held_seats, db_session, monkeypatch):
    def invalid_attempt(mapper, connection, attempt):
        attempt.state = "INVALID"

    hold_id = UUID(held_seats["id"])
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Uncommitted payment attempted"))
    event.listen(PaymentAttempt, "before_insert", invalid_attempt)
    try:
        with pytest.raises(IntegrityError, match="payment_attempts_state_valid"):
            client.post(f"/holds/{hold_id}/checkout", json={"scenario": "success"}, headers=organizers[1][1])
    finally:
        event.remove(PaymentAttempt, "before_insert", invalid_attempt)
    assert db_session.scalar(select(Booking.id).where(Booking.hold_id == hold_id)) is None
    assert db_session.get(Hold, hold_id).state == "ACTIVE"


def test_lost_simulator_response_leaves_pending_attempt(client, organizers, held_seats, db_session, monkeypatch):
    def lose_response(*args):
        raise TimeoutError("Lost simulator response")

    hold_id = UUID(held_seats["id"])
    monkeypatch.setattr(checkout, "simulate_payment", lose_response)
    response = client.post(f"/holds/{hold_id}/checkout", json={"scenario": "success"}, headers=organizers[1][1])
    assert response.status_code == 201
    assert response.json()["simulation"]["outcome"] == "DELAYED"
    db_session.rollback()
    booking = db_session.scalars(select(Booking).where(Booking.hold_id == hold_id)).one()
    attempt = db_session.scalars(select(PaymentAttempt).where(PaymentAttempt.booking_id == booking.id)).one()
    assert response.json()["simulation"]["attempt_id"] == str(attempt.id)
    assert booking.state == attempt.state == "PENDING"
