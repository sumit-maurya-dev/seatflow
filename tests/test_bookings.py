from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, update
from sqlalchemy.exc import IntegrityError

from app import holds
from app.models import Booking, EventSeat, Hold, PaymentAttempt


def checkout(client, hold, customer, scenario):
    response = client.post(f"/holds/{hold['id']}/checkout", json={"scenario": scenario},
                           headers={**customer, "Idempotency-Key": hold["id"]})
    assert response.status_code == 201
    return response.json()


def reserve_again(client, hold, customer):
    response = client.post(f"/events/{hold['event_id']}/holds", headers=customer,
                           json={"seat_ids": [s["seat_id"] for s in hold["seats"]]})
    assert response.status_code == 201
    return response.json()


def test_history_and_cancellation_are_private_even_from_organizer(client, organizers, held_seats):
    organizer, customer = organizers[0][1], organizers[1][1]
    receipt = checkout(client, held_seats, customer, "success")
    path = f"/bookings/{receipt['booking_id']}"
    assert client.get("/bookings").status_code == 401
    assert client.get(path).status_code == 401
    assert client.post(f"{path}/cancel").status_code == 401
    assert client.get("/bookings", headers=organizer).json() == []
    for inaccessible in (path, f"/bookings/{uuid4()}"):
        assert client.get(inaccessible, headers=organizer).status_code == 404
        assert client.post(f"{inaccessible}/cancel", headers=organizer).status_code == 404
    for body in ({"customer_id": organizers[0][0]}, {"refund_status": "NONE"}):
        assert client.post(f"{path}/cancel", headers=customer, json=body).status_code == 422
    detail = client.get(path, headers=customer)
    assert detail.status_code == 200 and detail.headers["Cache-Control"] == "no-store"
    assert detail.json()["booking_state"] == "CONFIRMED"
    assert detail.json()["cancelled_at"] is None
    assert client.get("/bookings", headers=customer).json() == [detail.json()]


def test_history_pages_whole_bookings_with_original_seats_and_prices(client, organizers, held_seats, db_session):
    customer = organizers[1][1]
    first = checkout(client, held_seats, customer, "failure")
    db_session.execute(update(EventSeat).where(EventSeat.event_id == UUID(held_seats["event_id"])).values(price_minor=1))
    db_session.commit()
    second = checkout(client, reserve_again(client, held_seats, customer), customer, "success")
    history = client.get("/bookings", headers=customer)
    assert history.headers["Cache-Control"] == "no-store"
    newest, oldest = history.json()
    assert [newest["booking_id"], oldest["booking_id"]] == [second["booking_id"], first["booking_id"]]
    assert newest["total_minor"] == 2 and oldest["total_minor"] == 2_147_483_772
    assert oldest["booking_state"] == "FAILED" and oldest["payment_state"] == "FAILED"
    assert oldest["event_id"] == held_seats["event_id"] and oldest["event_title"] == "Checkout"
    assert sorted((s["label"], s["price_minor"]) for s in oldest["seats"]) == [("A0", 2_147_483_647), ("A1", 125)]
    for offset, expected in enumerate(([newest], [oldest], [])):
        assert client.get(f"/bookings?limit=1&offset={offset}", headers=customer).json() == expected
    for query in ("limit=0", "limit=101", "offset=-1"):
        assert client.get(f"/bookings?{query}", headers=customer).status_code == 422
    assert client.post(f"/bookings/{first['booking_id']}/cancel", headers=customer).status_code == 409
    assert client.get("/bookings", headers=customer).json() == history.json()


@pytest.mark.parametrize("scenario", ["success", "delay"])
def test_cancel_once_then_retry_after_reallocation(client, organizers, held_seats, db_session, monkeypatch, scenario):
    customer, other = organizers[1][1], organizers[0][1]
    receipt = checkout(client, held_seats, customer, scenario)
    path = f"/bookings/{receipt['booking_id']}"
    if scenario == "success":
        # The old hold deadline has no effect on a confirmed booking.
        after_deadline = datetime.fromisoformat(held_seats["expires_at"]) + timedelta(seconds=1)
        monkeypatch.setattr(holds, "database_now", lambda session: after_deadline)
    result = client.post(f"{path}/cancel", headers=customer, json={})
    assert result.status_code == 200
    cancelled = result.json()
    assert cancelled["booking_state"] == "CANCELLED"
    assert datetime.fromisoformat(cancelled["cancelled_at"]) >= datetime.fromisoformat(cancelled["created_at"])
    paid = scenario == "success"
    assert cancelled["payment_state"] == ("SUCCEEDED" if paid else "PENDING")
    assert cancelled["refund_status"] == ("REQUIRED" if paid else "NONE")
    assert db_session.get(Hold, UUID(held_seats["id"])).state == ("CONSUMED" if paid else "RELEASED")
    assert all(s["available"] for s in client.get(f"/events/{held_seats['event_id']}/seats").json())
    replacement = reserve_again(client, held_seats, other)
    assert client.post(f"{path}/cancel", headers=customer).json() == cancelled
    assert client.get(path, headers=customer).json() == cancelled
    assert checkout(client, held_seats, customer, scenario) == receipt
    for seat in held_seats["seats"]:
        assert db_session.get(EventSeat, UUID(seat["seat_id"])).current_hold_id == UUID(replacement["id"])


@pytest.mark.parametrize("outcome", ["SUCCEEDED", "FAILED"])
def test_callback_after_cancellation_preserves_new_owner(
    client, organizers, held_seats, db_session, monkeypatch, outcome,
):
    customer, other = organizers[1][1], organizers[0][1]
    receipt = checkout(client, held_seats, customer, "delay")
    path = f"/bookings/{receipt['booking_id']}"
    original = client.post(f"{path}/cancel", headers=customer).json()
    replacement = reserve_again(client, held_seats, other)
    key = uuid4().hex
    monkeypatch.setenv("SIMULATOR_CALLBACK_KEY", key)
    payload = {**receipt["simulation"], "event_id": str(uuid4()), "outcome": outcome}
    for disposition in ("APPLIED", "DUPLICATE"):
        callback = client.post("/payments/callbacks", headers={"X-Simulator-Key": key}, json=payload)
        assert callback.json()["disposition"] == disposition
        assert callback.json()["booking_state"] == "CANCELLED"
    expected = {**original, "payment_state": outcome, "refund_status": "REQUIRED" if outcome == "SUCCEEDED" else "NONE"}
    assert client.get("/bookings", headers=customer).json() == [expected]
    assert client.post(f"{path}/cancel", headers=customer).json() == expected
    for seat in held_seats["seats"]:
        assert db_session.get(EventSeat, UUID(seat["seat_id"])).current_hold_id == UUID(replacement["id"])


def test_elapsed_pending_booking_cannot_be_cancelled_even_before_cleanup(
    client, organizers, held_seats, db_session, monkeypatch,
):
    customer = organizers[1][1]
    receipt = checkout(client, held_seats, customer, "delay")
    path = f"/bookings/{receipt['booking_id']}"
    deadline = datetime.fromisoformat(held_seats["expires_at"])
    monkeypatch.setattr(holds, "database_now", lambda session: deadline)
    assert client.post(f"{path}/cancel", headers=customer).status_code == 409
    hold = db_session.get(Hold, UUID(held_seats["id"]))
    hold.created_at -= timedelta(hours=1)
    hold.expires_at -= timedelta(hours=1)
    db_session.commit()
    assert client.get(path, headers=customer).json()["booking_state"] == "EXPIRED"
    assert db_session.get(Booking, UUID(receipt["booking_id"])).state == "PENDING"
    reserve_again(client, held_seats, organizers[0][1])
    assert client.post(f"{path}/cancel", headers=customer).status_code == 409
    assert db_session.get(Booking, UUID(receipt["booking_id"])).state == "EXPIRED"


def test_failed_refund_write_rolls_back_cancellation_and_seat_release(client, organizers, held_seats, db_session):
    def invalid_refund(mapper, connection, attempt):
        attempt.refund_status = "INVALID"

    customer = organizers[1][1]
    receipt = checkout(client, held_seats, customer, "success")
    path = f"/bookings/{receipt['booking_id']}"
    before = client.get(path, headers=customer).json()
    event.listen(PaymentAttempt, "before_update", invalid_refund)
    try:
        with pytest.raises(IntegrityError, match="payment_attempts_refund_valid"):
            client.post(f"{path}/cancel", headers=customer)
    finally:
        event.remove(PaymentAttempt, "before_update", invalid_refund)
    assert client.get(path, headers=customer).json() == before
    for seat in held_seats["seats"]:
        assert db_session.get(EventSeat, UUID(seat["seat_id"])).current_hold_id == UUID(held_seats["id"])
    assert client.post(f"{path}/cancel", headers=customer).json()["refund_status"] == "REQUIRED"


def test_database_requires_cancellation_state_and_time_together(client, organizers, held_seats, db_session):
    receipt = checkout(client, held_seats, organizers[1][1], "success")
    booking_id = UUID(receipt["booking_id"])
    for values in ({"state": "CANCELLED"}, {"cancelled_at": Booking.created_at}):
        with pytest.raises(IntegrityError, match="bookings_cancellation_valid"), db_session.begin_nested():
            db_session.execute(update(Booking).where(Booking.id == booking_id).values(**values))
