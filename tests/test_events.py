from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import Event

EVENT = {"title": "College workshop", "venue": "Main hall", "starts_at": "2030-06-01T14:00:00+05:30"}


@pytest.fixture
def organizers(client):
    accounts = []
    for username in ("event_owner", "other_organizer"):
        payload = {"username": username, "password": "event-test-password-123!"}
        registered = client.post("/auth/register", json=payload)
        assert registered.status_code == 201
        login = client.post("/auth/token", data=payload)
        assert login.status_code == 200
        accounts.append((registered.json()["id"], {"Authorization": "Bearer " + login.json()["access_token"]}))
    return accounts


def test_create_public_detail_and_owner_update(client, organizers, db_session):
    owner_id, headers = organizers[0]
    response = client.post("/events", json={**EVENT, "title": " College workshop "}, headers=headers)
    assert response.status_code == 201
    event = response.json()
    assert set(event) == {"id", "organizer_id", "title", "venue", "starts_at"}
    assert event["organizer_id"] == owner_id
    assert event["title"] == EVENT["title"]
    assert datetime.fromisoformat(event["starts_at"]) == datetime.fromisoformat(EVENT["starts_at"])
    assert client.get("/events/" + event["id"]).json() == event
    updated = client.put("/events/" + event["id"], json={**EVENT, "venue": "New hall"}, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["organizer_id"] == owner_id
    db_session.expire_all()
    assert db_session.get(Event, UUID(event["id"])).venue == "New hall"


def test_other_organizer_cannot_update_or_transfer_event(client, organizers, db_session):
    owner_id, owner_headers = organizers[0]
    other_id, other_headers = organizers[1]
    event = client.post("/events", json=EVENT, headers=owner_headers).json()
    path = "/events/" + event["id"]
    assert client.put(path, json={**EVENT, "title": "Taken over"}, headers=other_headers).status_code == 403
    assert client.put(path, json={**EVENT, "organizer_id": other_id}, headers=owner_headers).status_code == 422
    db_session.expire_all()
    stored = db_session.get(Event, UUID(event["id"]))
    assert stored.organizer_id == UUID(owner_id)
    assert stored.title == EVENT["title"]


def test_creation_cannot_choose_another_owner(client, organizers, db_session):
    before = db_session.scalar(select(func.count()).select_from(Event))
    response = client.post("/events", json={**EVENT, "organizer_id": organizers[1][0]}, headers=organizers[0][1])
    assert response.status_code == 422
    assert db_session.scalar(select(func.count()).select_from(Event)) == before


def test_mutations_require_authentication(client, organizers):
    event = client.post("/events", json=EVENT, headers=organizers[0][1]).json()
    assert client.post("/events", json=EVENT).status_code == 401
    assert client.put("/events/" + event["id"], json=EVENT).status_code == 401
    assert client.get("/events/" + event["id"]).status_code == 200


@pytest.mark.parametrize("changes", [
    {"title": " "}, {"title": "x" * 201}, {"venue": "\t"}, {"venue": "x" * 201},
    {"starts_at": "not-a-date"}, {"starts_at": "2030-06-01T14:00:00"},
])
def test_invalid_create_and_update_leave_database_unchanged(client, organizers, changes, db_session):
    headers = organizers[0][1]
    event = client.post("/events", json=EVENT, headers=headers).json()
    before = db_session.scalar(select(func.count()).select_from(Event))
    invalid = {**EVENT, **changes}
    assert client.post("/events", json=invalid, headers=headers).status_code == 422
    assert client.put("/events/" + event["id"], json=invalid, headers=headers).status_code == 422
    assert db_session.scalar(select(func.count()).select_from(Event)) == before
    assert client.get("/events/" + event["id"]).json() == event


def test_public_listing_has_stable_order_and_bounded_pagination(client, organizers, db_session):
    for title in ("Event A", "Event B"):
        assert client.post("/events", json={**EVENT, "title": title}, headers=organizers[0][1]).status_code == 201
    expected = list(db_session.scalars(select(Event.id).order_by(Event.starts_at, Event.id).limit(2)))
    first = client.get("/events", params={"limit": 1}).json()
    second = client.get("/events", params={"limit": 1, "offset": 1}).json()
    assert [UUID(first[0]["id"]), UUID(second[0]["id"])] == expected
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        assert client.get("/events", params=params).status_code == 422


def test_missing_and_malformed_event_ids(client, organizers):
    path = "/events/" + str(uuid4())
    assert client.get(path).status_code == 404
    assert client.put(path, json=EVENT, headers=organizers[0][1]).status_code == 404
    assert client.get("/events/not-a-uuid").status_code == 422


@pytest.mark.parametrize("changes", [{"organizer_id": uuid4()}, {"title": " "}, {"venue": " "}])
def test_database_enforces_owner_reference_and_nonblank_fields(db_session, organizers, changes):
    values = {**EVENT, "starts_at": datetime.fromisoformat(EVENT["starts_at"]), "organizer_id": UUID(organizers[0][0]), **changes}
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(Event(**values))
            db_session.flush()
