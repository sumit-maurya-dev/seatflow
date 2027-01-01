from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.exc import IntegrityError

from app import checkout, holds
from app.models import Booking, CheckoutRequest, EventSeat, Hold, PaymentAttempt, PaymentCallback


def keyed(headers, key="checkout-1"):
    return {**headers, "Idempotency-Key": key}


@pytest.mark.parametrize("scenario,outcome,booking_state,hold_state", [
    ("success", "SUCCEEDED", "CONFIRMED", "CONSUMED"),
    ("failure", "FAILED", "FAILED", "RELEASED"),
    ("delay", "DELAYED", "PENDING", "ACTIVE"),
])
def test_checkout_uses_hold_prices_and_applies_terminal_results(
    client, organizers, held_seats, db_session, scenario, outcome, booking_state, hold_state,
):
    hold_id = UUID(held_seats["id"])
    # Even a later inventory price change must not change the agreed price.
    db_session.execute(update(EventSeat).where(EventSeat.current_hold_id == hold_id).values(price_minor=1))
    db_session.commit()
    path = f"/holds/{hold_id}/checkout"
    headers = keyed(organizers[1][1])
    response = client.post(path, json={"scenario": scenario}, headers=headers)
    assert response.status_code == 201
    data = response.json()
    booking = db_session.get(Booking, UUID(data["booking_id"]))
    payment = db_session.get(PaymentAttempt, UUID(data["simulation"]["attempt_id"]))
    assert booking.hold_id == hold_id and payment.booking_id == booking.id
    assert data["hold_id"] == held_seats["id"]
    assert data["booking_state"] == booking.state == booking_state
    assert data["payment_state"] == payment.state == ("PENDING" if scenario == "delay" else outcome)
    assert payment.refund_status == "NONE"
    assert data["simulation"]["outcome"] == outcome
    assert data["simulation"]["amount_minor"] == booking.total_minor == 2_147_483_772
    assert data["simulation"]["currency"] == booking.currency == "INR"
    assert data["expires_at"] == held_seats["expires_at"]
    retry = client.post(path, json={"scenario": scenario}, headers=headers)
    assert retry.status_code == 201 and retry.json() == data
    assert client.get(f"/holds/{hold_id}", headers=headers).json() == {**held_seats, "state": hold_state}
    pointer = None if scenario == "failure" else hold_id
    assert all(db_session.get(EventSeat, UUID(s["seat_id"])).current_hold_id == pointer for s in held_seats["seats"])
    callbacks = db_session.scalars(select(PaymentCallback).where(PaymentCallback.attempt_id == payment.id)).all()
    if scenario == "delay":
        assert not callbacks
    else:
        assert [str(row.event_id) for row in callbacks] == [data["simulation"]["event_id"]]
        assert callbacks[0].disposition == "APPLIED"


def test_checkout_requires_owner_and_only_accepts_scenario(client, organizers, held_seats, db_session, monkeypatch):
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Invalid checkout reached simulator"))
    path = f"/holds/{held_seats['id']}/checkout"
    valid = {"scenario": "success"}
    customer = keyed(organizers[1][1])
    assert client.post(path, json=valid, headers=keyed({})).status_code == 401
    assert client.post(path, json=valid, headers=keyed(organizers[0][1])).status_code == 404
    assert client.post(f"/holds/{uuid4()}/checkout", json=valid, headers=customer).status_code == 404
    for header in ({}, {"Idempotency-Key": ""}, {"Idempotency-Key": "two words"}, {"Idempotency-Key": "x" * 129}):
        assert client.post(path, json=valid, headers={**organizers[1][1], **header}).status_code == 422
    duplicate = [*customer.items(), ("Idempotency-Key", "another-key")]
    assert client.post(path, json=valid, headers=duplicate).status_code == 422
    for body in ({}, {"scenario": "unknown"}, {**valid, "amount_minor": 0},
                 {**valid, "customer_id": organizers[0][0]}, {**valid, "payment_state": "SUCCEEDED"}):
        assert client.post(path, json=body, headers=customer).status_code == 422
    assert db_session.scalar(select(Booking.id).where(Booking.hold_id == UUID(held_seats["id"]))) is None


@pytest.mark.parametrize("problem", ["expired", "lost_seat"])
def test_checkout_rechecks_live_allocation(client, organizers, held_seats, db_session, monkeypatch, problem):
    hold_id = UUID(held_seats["id"])
    customer = keyed(organizers[1][1])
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
    assert db_session.get(CheckoutRequest, (UUID(organizers[1][0]), "checkout-1")) is None


def test_replay_after_expiry_and_conflicts_do_not_resimulate(client, organizers, held_seats, db_session, monkeypatch):
    path = f"/holds/{held_seats['id']}/checkout"
    customer = keyed(organizers[1][1])
    first = client.post(path, json={"scenario": "delay"}, headers=customer)
    assert first.status_code == 201
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Second payment attempted"))
    assert client.post(path, json={"scenario": "success"}, headers=customer).status_code == 409
    assert client.post(path, json={"scenario": "delay"}, headers=keyed(customer, "new-key")).status_code == 409
    assert db_session.get(CheckoutRequest, (UUID(organizers[1][0]), "new-key")) is None
    deadline = datetime.fromisoformat(held_seats["expires_at"])
    monkeypatch.setattr(holds, "database_now", lambda session: deadline)
    allocation = client.post(f"/events/{held_seats['event_id']}/holds", headers=organizers[0][1],
                             json={"seat_ids": [s["seat_id"] for s in held_seats["seats"]]})
    assert allocation.status_code == 201
    retry = client.post(path, json={"scenario": "delay"}, headers=customer)
    assert retry.status_code == 201 and retry.json() == first.json()
    for seat in held_seats["seats"]:
        assert db_session.get(EventSeat, UUID(seat["seat_id"])).current_hold_id == UUID(allocation.json()["id"])
    booking_id = UUID(first.json()["booking_id"])
    assert db_session.scalars(select(Booking.id).where(Booking.hold_id == UUID(held_seats["id"]))).all() == [booking_id]
    attempts = db_session.scalars(select(PaymentAttempt.id).where(PaymentAttempt.booking_id == booking_id)).all()
    assert attempts == [UUID(first.json()["simulation"]["attempt_id"])]


def test_key_belongs_to_customer_and_includes_hold_id(client, organizers, held_seats):
    event_path = f"/events/{held_seats['event_id']}"
    owner, customer = keyed(organizers[0][1]), keyed(organizers[1][1])
    body = {"scenario": "success"}
    path = f"/holds/{held_seats['id']}/checkout"
    first = client.post(path, json=body, headers=customer)
    assert first.status_code == 201
    assert client.post(path, json=body, headers=owner).status_code == 404

    def another_checkout_path(label, headers):
        seat = client.post(f"{event_path}/seats", headers=owner, json={"label": label, "price_minor": 100}).json()
        hold = client.post(f"{event_path}/seats/{seat['id']}/holds", headers=headers, json={}).json()
        return f"/holds/{hold['id']}/checkout"

    other_path = another_checkout_path("B1", customer)
    assert client.post(other_path, json=body, headers=customer).status_code == 409
    assert client.post(other_path, json=body, headers=keyed(customer, "checkout-2")).status_code == 201
    owner_path = another_checkout_path("B2", owner)
    result = client.post(owner_path, json=body, headers=owner)
    assert result.status_code == 201
    assert result.json()["booking_id"] != first.json()["booking_id"]
    assert client.post(owner_path, json=body, headers=owner).json() == result.json()
    assert client.post(path, json=body, headers=customer).json() == first.json()


def test_payment_insert_failure_rolls_back_booking(client, organizers, held_seats, db_session, monkeypatch):
    def invalid_attempt(mapper, connection, attempt):
        attempt.state = "INVALID"

    hold_id = UUID(held_seats["id"])
    path = f"/holds/{hold_id}/checkout"
    customer = keyed(organizers[1][1])
    event.listen(PaymentAttempt, "before_insert", invalid_attempt)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Uncommitted payment attempted"))
            with pytest.raises(IntegrityError, match="payment_attempts_state_valid"):
                client.post(path, json={"scenario": "success"}, headers=customer)
    finally:
        event.remove(PaymentAttempt, "before_insert", invalid_attempt)
    assert db_session.scalar(select(Booking.id).where(Booking.hold_id == hold_id)) is None
    assert db_session.get(Hold, hold_id).state == "ACTIVE"
    assert db_session.get(CheckoutRequest, (UUID(organizers[1][0]), "checkout-1")) is None
    assert client.post(path, json={"scenario": "success"}, headers=customer).status_code == 201


def test_lost_simulator_response_leaves_pending_attempt(client, organizers, held_seats, db_session, monkeypatch):
    def lose_response(*args):
        raise TimeoutError("Lost simulator response")

    hold_id = UUID(held_seats["id"])
    monkeypatch.setattr(checkout, "simulate_payment", lose_response)
    path = f"/holds/{hold_id}/checkout"
    customer = keyed(organizers[1][1])
    response = client.post(path, json={"scenario": "success"}, headers=customer)
    assert response.status_code == 201
    assert response.json()["simulation"]["outcome"] == "DELAYED"
    db_session.rollback()
    booking = db_session.scalars(select(Booking).where(Booking.hold_id == hold_id)).one()
    attempt = db_session.scalars(select(PaymentAttempt).where(PaymentAttempt.booking_id == booking.id)).one()
    assert response.json()["simulation"]["attempt_id"] == str(attempt.id)
    assert booking.state == attempt.state == "PENDING"
    monkeypatch.setattr(checkout, "simulate_payment", lambda *args: pytest.fail("Repeated timed-out payment"))
    assert client.post(path, json={"scenario": "success"}, headers=customer).json() == response.json()


def test_interruption_after_commit_never_starts_a_second_payment(client, organizers, held_seats, db_session, monkeypatch):
    def interrupt(*args):
        raise RuntimeError("Interrupted before saving response")

    path = f"/holds/{held_seats['id']}/checkout"
    headers = keyed(organizers[1][1])
    body = {"scenario": "success"}
    monkeypatch.setattr(checkout, "simulate_payment", interrupt)
    with pytest.raises(RuntimeError, match="Interrupted before saving response"):
        client.post(path, json=body, headers=headers)
    db_session.rollback()
    booking = db_session.scalars(select(Booking).where(Booking.hold_id == UUID(held_seats["id"]))).one()
    attempt = db_session.scalars(select(PaymentAttempt).where(PaymentAttempt.booking_id == booking.id)).one()
    retry = client.post(path, json=body, headers=headers)
    assert retry.status_code == 202 and retry.headers["Retry-After"] == "1"
    assert retry.json()["booking_id"] == str(booking.id)
    assert retry.json()["attempt_id"] == str(attempt.id)
    assert client.post(path, json={"scenario": "failure"}, headers=headers).status_code == 409
