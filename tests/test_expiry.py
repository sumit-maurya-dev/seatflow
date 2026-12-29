from datetime import timedelta
from uuid import UUID

import pytest
from app import holds
from app.cleanup import expire_holds
from app.models import EventSeat, Hold


@pytest.fixture
def expiring_hold(client, organizers):
    event = client.post("/events", json={"title": "Expiry", "venue": "Hall", "starts_at": "2030-06-01T10:00:00Z"}, headers=organizers[0][1]).json()
    seat = client.post(f"/events/{event['id']}/seats", json={"label": "A1", "price_minor": 100}, headers=organizers[0][1]).json()
    path = f"/events/{event['id']}/seats/{seat['id']}/holds"
    hold = client.post(path, json={}, headers=organizers[0][1]).json()
    return seat, hold, path


@pytest.mark.parametrize("offset,expected", [(-1, 200), (0, 409), (1, 409)])
def test_eligibility_expiry_boundary_without_cleanup(client, organizers, expiring_hold, db_session, monkeypatch, offset, expected):
    _, data, _ = expiring_hold
    hold = db_session.get(Hold, UUID(data["id"]))
    monkeypatch.setattr(holds, "database_now", lambda session: hold.expires_at + timedelta(microseconds=offset))
    response = client.post(f"/holds/{hold.id}/checkout-eligibility", json={}, headers=organizers[0][1])
    assert response.status_code == expected
    assert db_session.get(Hold, hold.id).state == "ACTIVE"
    assert client.post(f"/holds/{hold.id}/checkout-eligibility", json={}, headers=organizers[1][1]).status_code == 404


def test_cleanup_is_repeat_safe_and_preserves_new_allocation(client, organizers, expiring_hold, db_session, monkeypatch):
    from app import cleanup

    seat, data, path = expiring_hold
    hold = db_session.get(Hold, UUID(data["id"]))
    deadline = hold.expires_at
    monkeypatch.setattr(holds, "database_now", lambda session: deadline)
    replacement = client.post(path, json={}, headers=organizers[1][1])
    assert replacement.status_code == 201
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline)
    assert expire_holds(db_session) == 0
    db_session.commit()
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id == UUID(replacement.json()["id"])
    assert expire_holds(db_session) == 0


def test_cleanup_boundary_and_rollback(client, organizers, expiring_hold, db_session, monkeypatch):
    from app import cleanup

    seat, data, _ = expiring_hold
    hold = db_session.get(Hold, UUID(data["id"]))
    deadline = hold.expires_at
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline - timedelta(microseconds=1))
    assert expire_holds(db_session) == 0
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline)
    with db_session.begin_nested() as transaction:
        assert expire_holds(db_session) == 1
        assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id is None
        transaction.rollback()
    db_session.expire_all()
    assert db_session.get(EventSeat, UUID(seat["id"])).current_hold_id == hold.id
    assert expire_holds(db_session) == 1
    db_session.commit()
    assert expire_holds(db_session) == 0
