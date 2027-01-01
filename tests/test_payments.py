from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from app import cleanup, holds
from app.models import Booking, EventSeat, Hold, PaymentAttempt, PaymentCallback

PATH = "/payments/callbacks"


@pytest.fixture
def simulator(monkeypatch):
    key = uuid4().hex
    monkeypatch.setenv("SIMULATOR_CALLBACK_KEY", key)
    return {"X-Simulator-Key": key}


@pytest.fixture
def pending(client, held_seats, organizers):
    checkout = client.post(f"/holds/{held_seats['id']}/checkout", json={"scenario": "delay"},
                           headers={**organizers[1][1], "Idempotency-Key": "pending"})
    assert checkout.status_code == 201
    return {**checkout.json()["simulation"], "event_id": str(uuid4()), "outcome": "SUCCEEDED"}


def test_callback_requires_simulator_and_matching_payment(client, organizers, simulator, pending, db_session, monkeypatch):
    for headers in ({}, organizers[1][1], {"X-Simulator-Key": "incorrect"}):
        assert client.post(PATH, json=pending, headers=headers).status_code == 401
    for change, status in [({"attempt_id": str(uuid4())}, 404), ({"amount_minor": 1}, 409),
                           ({"amount_minor": True}, 422), ({"currency": "USD"}, 422),
                           ({"outcome": "DELAYED"}, 422), ({"expires_at": "2099-01-01"}, 422)]:
        assert client.post(PATH, json={**pending, **change}, headers=simulator).status_code == status
    monkeypatch.setenv("SIMULATOR_CALLBACK_KEY", "")
    assert client.post(PATH, json=pending, headers=simulator).status_code == 503
    assert db_session.get(PaymentCallback, UUID(pending["event_id"])) is None
    assert db_session.get(PaymentAttempt, UUID(pending["attempt_id"])).state == "PENDING"


@pytest.mark.parametrize("first,second", [("SUCCEEDED", "FAILED"), ("FAILED", "SUCCEEDED")])
def test_first_terminal_result_wins(client, simulator, pending, db_session, first, second):
    original = {**pending, "outcome": first}
    applied = client.post(PATH, json=original, headers=simulator).json()
    assert applied["disposition"] == "APPLIED"
    assert applied["payment_state"] == first
    assert applied["booking_state"] == ("CONFIRMED" if first == "SUCCEEDED" else "FAILED")
    assert applied["refund_status"] == "NONE"
    assert client.post(PATH, json={**original, "outcome": second}, headers=simulator).status_code == 409
    for payload, disposition in [
        (original, "DUPLICATE"),
        ({**original, "event_id": str(uuid4())}, "REDUNDANT"),
        ({**original, "event_id": str(uuid4()), "outcome": second}, "CONFLICT"),
        (original, "DUPLICATE"),
    ]:
        result = client.post(PATH, json=payload, headers=simulator)
        assert result.status_code == 200
        assert result.json() == {**applied, "event_id": payload["event_id"], "disposition": disposition}
    events = db_session.scalars(select(PaymentCallback).where(
        PaymentCallback.attempt_id == UUID(pending["attempt_id"]))).all()
    assert sorted(row.disposition for row in events) == ["APPLIED", "CONFLICT", "REDUNDANT"]
    assert next(row.outcome for row in events if row.disposition == "CONFLICT") == second


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_success_rechecks_deadline_without_cleanup(
    client, organizers, simulator, pending, held_seats, db_session, monkeypatch, offset,
):
    deadline = datetime.fromisoformat(held_seats["expires_at"])
    monkeypatch.setattr(holds, "database_now", lambda session: deadline + timedelta(microseconds=offset))
    result = client.post(PATH, json=pending, headers=simulator).json()
    live = offset < 0
    assert result["booking_state"] == ("CONFIRMED" if live else "EXPIRED")
    assert result["payment_state"] == "SUCCEEDED"
    assert result["refund_status"] == ("NONE" if live else "REQUIRED")
    hold_id = UUID(held_seats["id"])
    assert db_session.get(Hold, hold_id).state == ("CONSUMED" if live else "EXPIRED")
    monkeypatch.setattr(holds, "database_now", lambda session: deadline)
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline)
    cleanup.expire_holds(db_session)
    db_session.commit()
    path = f"/events/{held_seats['event_id']}"
    assert [s["available"] for s in client.get(f"{path}/seats").json()] == [not live] * 2
    for seat in held_seats["seats"]:
        assert db_session.get(EventSeat, UUID(seat["seat_id"])).current_hold_id == (hold_id if live else None)
    other = client.post(f"{path}/holds", json={"seat_ids": [s["seat_id"] for s in held_seats["seats"]]},
                        headers=organizers[0][1])
    assert other.status_code == (409 if live else 201)
    retry = client.post(f"/holds/{hold_id}/checkout", json={"scenario": "delay"},
                        headers={**organizers[1][1], "Idempotency-Key": "pending"})
    assert retry.json()["booking_state"] == "PENDING"
    assert retry.json()["simulation"]["attempt_id"] == pending["attempt_id"]
    assert db_session.get(Booking, UUID(result["booking_id"])).state == result["booking_state"]


def test_lost_seat_prevents_partial_confirmation(client, held_seats, simulator, pending, db_session):
    seats = [UUID(s["seat_id"]) for s in held_seats["seats"]]
    db_session.get(EventSeat, seats[0]).current_hold_id = None
    db_session.commit()
    result = client.post(PATH, json=pending, headers=simulator).json()
    assert (result["booking_state"], result["payment_state"], result["refund_status"]) == (
        "FAILED", "SUCCEEDED", "REQUIRED")
    assert all(db_session.get(EventSeat, seat_id).current_hold_id is None for seat_id in seats)


def test_cleanup_before_success_and_global_event_id_collision(
    client, organizers, held_seats, pending, simulator, db_session, monkeypatch,
):
    deadline = datetime.fromisoformat(held_seats["expires_at"])
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline)
    cleanup.expire_holds(db_session)
    db_session.commit()
    attempt = db_session.get(PaymentAttempt, UUID(pending["attempt_id"]))
    assert attempt.state == "PENDING"
    assert db_session.get(Booking, attempt.booking_id).state == "EXPIRED"

    path = f"/events/{held_seats['event_id']}/holds"
    seats = [s["seat_id"] for s in held_seats["seats"]]
    owner = organizers[0][1]
    other = client.post(path, headers=owner, json={"seat_ids": seats}).json()
    confirmed = client.post(f"/holds/{other['id']}/checkout", json={"scenario": "success"},
                            headers={**owner, "Idempotency-Key": "new-owner"}).json()
    assert confirmed["booking_state"] == "CONFIRMED"
    reused_id = {**pending, "event_id": confirmed["simulation"]["event_id"]}
    assert client.post(PATH, json=reused_id, headers=simulator).status_code == 409
    assert db_session.get(PaymentAttempt, UUID(pending["attempt_id"])).state == "PENDING"

    for expected in ("APPLIED", "DUPLICATE"):
        result = client.post(PATH, json=pending, headers=simulator).json()
        assert result["disposition"] == expected
        assert result["refund_status"] == "REQUIRED" and result["booking_state"] == "EXPIRED"
        assert all(db_session.get(EventSeat, UUID(s)).current_hold_id == UUID(other["id"]) for s in seats)
    assert db_session.get(Booking, UUID(confirmed["booking_id"])).state == "CONFIRMED"


def test_callback_and_all_state_changes_roll_back_together(client, held_seats, pending, simulator, db_session):
    def fail_payment(mapper, connection, attempt):
        attempt.state = "INVALID"

    event.listen(PaymentAttempt, "before_update", fail_payment)
    try:
        with pytest.raises(IntegrityError, match="payment_attempts_state_valid"):
            client.post(PATH, json={**pending, "outcome": "FAILED"}, headers=simulator)
    finally:
        event.remove(PaymentAttempt, "before_update", fail_payment)
    assert db_session.get(PaymentCallback, UUID(pending["event_id"])) is None
    attempt = db_session.get(PaymentAttempt, UUID(pending["attempt_id"]))
    assert attempt.state == db_session.get(Booking, attempt.booking_id).state == "PENDING"
    hold_id = UUID(held_seats["id"])
    assert db_session.get(Hold, hold_id).state == "ACTIVE"
    assert all(db_session.get(EventSeat, UUID(s["seat_id"])).current_hold_id == hold_id for s in held_seats["seats"])
    retry = client.post(PATH, json={**pending, "outcome": "FAILED"}, headers=simulator)
    assert retry.json()["disposition"] == "APPLIED"
    assert retry.json()["booking_state"] == "FAILED"
