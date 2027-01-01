import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from queue import Queue
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.config import database_url
from app.holds import allocate_seats
from app.models import Event, EventSeat, Hold, HoldSeat, User
from app.security import dummy_hash


@pytest.fixture(scope="module")
def competing_engine():
    if os.getenv("RUN_DB_TESTS") != "1":
        pytest.skip("Requires real PostgreSQL with database creation permission")
    name = "seatflow_concurrency_" + uuid4().hex
    url = database_url().set(database=name)
    admin = create_engine(database_url().set(database="postgres"), isolation_level="AUTOCOMMIT")
    engine = create_engine(url)
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                       env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)})
        assert engine.dialect.name == "postgresql"
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.mark.parametrize("first_commits", [True, False])
def test_competing_transactions_wait_then_preserve_single_owner(competing_engine, first_commits):
    engine = competing_engine
    with Session(engine) as seed:
        users = [User(username=uuid4().hex, password_hash=dummy_hash) for _ in range(2)]
        seed.add_all(users)
        seed.flush()
        event = Event(organizer_id=users[0].id, title="Race", venue="Hall", starts_at=datetime.now(timezone.utc))
        seed.add(event)
        seed.flush()
        seat = EventSeat(event_id=event.id, label="A1", price_minor=100)
        seed.add(seat)
        seed.flush()
        customer_ids, event_id, seat_id = [user.id for user in users], event.id, seat.id
        seed.commit()
    pids = Queue()

    def second_customer():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            try:
                hold = allocate_seats(session, customer_ids[1], event_id, [seat_id])
                hold_id = hold.id
                session.commit()
                return 201, hold_id
            except HTTPException as error:
                session.rollback()
                return error.status_code, None

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        original = allocate_seats(first, customer_ids[0], event_id, [seat_id])
        original_id = original.id
        future = executor.submit(second_customer)
        try:
            waiter = pids.get(timeout=5)
            assert waiter != blocker
            deadline = time.monotonic() + 5
            with engine.connect() as monitor:
                while time.monotonic() < deadline:
                    if monitor.scalar(text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"), {"blocker": blocker, "waiter": waiter}):
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail("Second PostgreSQL transaction never waited on the first seat lock")
            assert not future.done()
            first.commit() if first_commits else first.rollback()
        finally:
            first.rollback()
        status, second_id = future.result(timeout=10)
    with Session(engine) as check:
        assert status == (409 if first_commits else 201)
        allocated = check.get(EventSeat, seat_id)
        winner = check.get(Hold, allocated.current_hold_id)
        assert winner.id == (original_id if first_commits else second_id)
        assert winner.customer_id == customer_ids[0 if first_commits else 1]
        assert check.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == event_id)) == 1
        assert check.scalar(select(func.count()).select_from(HoldSeat).where(HoldSeat.seat_id == seat_id)) == 1


@pytest.mark.parametrize("cleanup_first", [True, False])
def test_cleanup_and_checkout_guard_compete(competing_engine, race_inventory, monkeypatch, cleanup_first):
    from datetime import timedelta
    from app import cleanup, holds

    engine = competing_engine
    customers, event_id, seats = race_inventory
    with Session(engine) as seed:
        hold = allocate_seats(seed, customers[0], event_id, seats[:1])
        hold_id, deadline = hold.id, hold.expires_at
        seed.commit()
    monkeypatch.setattr(cleanup, "database_now", lambda session: deadline)
    monkeypatch.setattr(holds, "database_now", lambda session: deadline - timedelta(microseconds=1))
    pids = Queue()

    def operation(session, clean):
        if clean:
            return cleanup.expire_holds(session)
        try:
            holds.require_checkout_eligible(session, customers[0], hold_id)
            return 200
        except HTTPException as error:
            return error.status_code

    def contender():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            result = operation(session, not cleanup_first)
            session.commit()
            return result

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        first_result = operation(first, cleanup_first)
        future = executor.submit(contender)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            first.commit()
        finally:
            first.rollback()
        second_result = future.result(timeout=10)
    if cleanup_first:
        assert first_result >= 1 and second_result == 409
    else:
        assert first_result == 200 and second_result >= 1
    with Session(engine) as check:
        assert check.get(Hold, hold_id).state == "EXPIRED"
        assert check.get(EventSeat, seats[0]).current_hold_id is None


def test_cleanup_waits_for_reallocation_and_preserves_new_owner(competing_engine, race_inventory):
    from app.cleanup import expire_holds

    engine = competing_engine
    customers, event_id, seats = race_inventory
    with Session(engine) as seed:
        old = allocate_seats(seed, customers[0], event_id, seats[:1])
        old.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        old.expires_at = datetime(2020, 1, 2, tzinfo=timezone.utc)
        seed.commit()
    pids = Queue()

    def cleaner():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            count = expire_holds(session)
            session.commit()
            return count

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        replacement = allocate_seats(first, customers[1], event_id, seats[:1])
        new_id = replacement.id
        future = executor.submit(cleaner)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            first.commit()
        finally:
            first.rollback()
        future.result(timeout=10)
    with Session(engine) as check:
        assert check.get(EventSeat, seats[0]).current_hold_id == new_id
        assert check.get(Hold, new_id).state == "ACTIVE"


def test_delayed_simulation_releases_locks_and_cannot_block_reallocation(competing_engine, race_inventory, monkeypatch):
    from app import checkout, holds
    from app.models import Booking, PaymentAttempt
    from app.schemas import CheckoutInput

    engine = competing_engine
    customers, event_id, seats = race_inventory
    with Session(engine) as seed:
        hold = allocate_seats(seed, customers[0], event_id, seats[:2])
        hold_id, deadline = hold.id, hold.expires_at
        seed.commit()

    waiting, resume = threading.Event(), threading.Event()

    def start_checkout():
        with Session(engine) as session:
            def pause_simulator(seconds):
                assert not session.in_transaction()
                waiting.set()
                assert resume.wait(timeout=10)

            monkeypatch.setattr(checkout, "sleep", pause_simulator)
            user = session.get(User, customers[0])
            return checkout.checkout(hold_id, CheckoutInput(scenario="delay"), session, user, "delayed-checkout")

    # Reserve a different connection before checkout can return its own to the pool.
    with engine.connect() as connection, ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(start_checkout)
        try:
            assert waiting.wait(timeout=5)
            with Session(connection) as other:
                booking = other.scalars(select(Booking).where(Booking.hold_id == hold_id)).one()
                attempt = other.scalars(select(PaymentAttempt).where(PaymentAttempt.booking_id == booking.id)).one()
                assert booking.state == attempt.state == "PENDING"
                ids = booking.id, attempt.id
                other.execute(text("SET LOCAL lock_timeout = '2s'"))
                monkeypatch.setattr(holds, "database_now", lambda session: deadline)
                new_hold = allocate_seats(other, customers[1], event_id, seats[:2])
                new_id = new_hold.id
                other.commit()
        finally:
            resume.set()
        response = future.result(timeout=5)
    assert (response.booking_id, response.simulation.attempt_id) == ids
    assert response.simulation.outcome == "DELAYED"
    assert response.booking_state == "EXPIRED" and response.payment_state == "PENDING"
    with Session(engine) as check:
        assert check.get(Hold, hold_id).state == "EXPIRED"
        assert all(check.get(EventSeat, seat_id).current_hold_id == new_id for seat_id in seats[:2])


@pytest.mark.parametrize("case", ["matching", "different_hold", "first_rolls_back"])
def test_competing_checkout_keys(competing_engine, race_inventory, monkeypatch, case):
    from app import checkout
    from app.models import Booking, CheckoutRequest, PaymentAttempt
    from app.schemas import CheckoutInput

    engine = competing_engine
    customers, event_id, seats = race_inventory
    with Session(engine) as seed:
        first_id = allocate_seats(seed, customers[0], event_id, seats[:1]).id
        other_id = allocate_seats(seed, customers[0], event_id, seats[1:]).id
        seed.commit()

    pids, calls = Queue(), []
    simulate = checkout.simulate_payment

    def record_payment(attempt_id, *args):
        calls.append(attempt_id)
        return simulate(attempt_id, *args)

    monkeypatch.setattr(checkout, "simulate_payment", record_payment)

    def request(hold_id):
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '15s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            user = session.get(User, customers[0])
            try:
                return checkout.checkout(hold_id, CheckoutInput(scenario="delay"), session, user, "shared")
            except HTTPException as error:
                return error.status_code

    with Session(engine) as gate, ThreadPoolExecutor(max_workers=2) as executor:
        gate_pid = gate.scalar(select(func.pg_backend_pid()))
        seat = gate.get(EventSeat, seats[0], with_for_update=True)
        first = executor.submit(request, first_id)
        try:
            # The first checkout owns the key but cannot validate the gated seat yet.
            first_pid = pids.get(timeout=5)
            wait_for_blocker(engine, gate_pid, first_pid)
            second = executor.submit(request, first_id if case == "matching" else other_id)
            wait_for_blocker(engine, first_pid, pids.get(timeout=5))
            if case == "first_rolls_back":
                seat.current_hold_id = None
            gate.commit()
        finally:
            gate.rollback()
        a, b = first.result(timeout=10), second.result(timeout=10)
    if case == "matching":
        assert a == b
    elif case == "different_hold":
        assert b == 409
    else:
        assert a == 409
    winner = b if case == "first_rolls_back" else a
    assert winner.hold_id == (other_id if case == "first_rolls_back" else first_id)
    assert calls == [winner.simulation.attempt_id]
    with Session(engine) as check:
        record = check.get(CheckoutRequest, (customers[0], "shared"))
        assert record.response == winner.model_dump(mode="json", exclude_none=True)
        bookings = select(Booking.id).where(Booking.hold_id.in_([first_id, other_id]))
        assert check.scalars(bookings).all() == [winner.booking_id]
        assert check.scalars(select(PaymentAttempt.id).where(PaymentAttempt.booking_id == winner.booking_id)).all() == calls


@pytest.fixture
def pending_callback(competing_engine, race_inventory):
    from app.checkout import checkout
    from app.schemas import CallbackInput, CheckoutInput

    customers, event_id, seats = race_inventory
    with Session(competing_engine) as session:
        hold = allocate_seats(session, customers[0], event_id, seats[:2])
        hold_id = hold.id
        session.commit()
        receipt = checkout(hold_id, CheckoutInput(scenario="delay"), session,
                           session.get(User, customers[0]), "pending")
    return receipt, CallbackInput(event_id=uuid4(), attempt_id=receipt.simulation.attempt_id,
                                  amount_minor=200, currency="INR", outcome="SUCCEEDED")


@pytest.mark.parametrize("same_event", [True, False])
def test_competing_callbacks_only_apply_once(competing_engine, pending_callback, same_event):
    from app.models import PaymentCallback
    from app.payments import apply_callback

    engine = competing_engine
    receipt, event = pending_callback
    second = event if same_event else event.model_copy(update={"event_id": uuid4(), "outcome": "FAILED"})
    pids = Queue()

    def deliver_again():
        with Session(engine) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            return apply_callback(session, second)

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        assert apply_callback(first, event).disposition == "APPLIED"
        future = executor.submit(deliver_again)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            first.commit()
        finally:
            first.rollback()
        result = future.result(timeout=10)
    assert result.disposition == ("DUPLICATE" if same_event else "CONFLICT")
    assert result.booking_id == receipt.booking_id and result.booking_state == "CONFIRMED"
    assert result.payment_state == "SUCCEEDED" and result.refund_status == "NONE"
    with Session(engine) as check:
        results = check.scalars(select(PaymentCallback.disposition).where(
            PaymentCallback.attempt_id == event.attempt_id)).all()
        assert sorted(results) == (["APPLIED"] if same_event else ["APPLIED", "CONFLICT"])


@pytest.mark.parametrize("payment_first", [True, False])
def test_confirmation_races_expired_seat_reallocation(
    competing_engine, race_inventory, pending_callback, monkeypatch, payment_first,
):
    from app import holds
    from app.models import Booking, PaymentAttempt
    from app.payments import apply_callback

    engine = competing_engine
    customers, event_id, seats = race_inventory
    receipt, event = pending_callback
    pids = Queue()

    def operation(session, payment):
        if payment:
            return apply_callback(session, event)
        try:
            return allocate_seats(session, customers[1], event_id, seats[:1]).id
        except HTTPException as error:
            assert error.status_code == 409
            return None

    def contender():
        with Session(engine) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            return operation(session, not payment_first)

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        if not payment_first:
            monkeypatch.setattr(holds, "database_now", lambda session: receipt.expires_at)
        initial = operation(first, payment_first)
        if payment_first:
            monkeypatch.setattr(holds, "database_now", lambda session: receipt.expires_at)
        future = executor.submit(contender)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            first.commit()
        finally:
            first.rollback()
        later = future.result(timeout=10)
    payment, replacement = (initial, later) if payment_first else (later, initial)
    assert payment.payment_state == "SUCCEEDED"
    with Session(engine) as check:
        booking = check.get(Booking, receipt.booking_id)
        attempt = check.get(PaymentAttempt, event.attempt_id)
        pointers = [check.get(EventSeat, seat_id).current_hold_id for seat_id in seats[:2]]
        if payment_first:
            assert replacement is None and pointers == [receipt.hold_id, receipt.hold_id]
            assert booking.state == "CONFIRMED" and attempt.refund_status == "NONE"
        else:
            assert replacement is not None and pointers == [replacement, None]
            assert check.get(Hold, replacement).customer_id == customers[1]
            assert booking.state == "EXPIRED" and attempt.refund_status == "REQUIRED"
            assert apply_callback(check, event).disposition == "DUPLICATE"
            check.commit()
            assert check.get(EventSeat, seats[0]).current_hold_id == replacement


@pytest.mark.parametrize("first_action,second_action", [
    ("cancel", "cancel"), ("cancel", "payment"), ("payment", "cancel"),
])
def test_cancellation_serializes_with_retries_and_payment(
    competing_engine, race_inventory, pending_callback, first_action, second_action,
):
    from app.bookings import cancel_booking
    from app.models import Booking, PaymentAttempt
    from app.payments import apply_callback

    engine = competing_engine
    customers, _, seats = race_inventory
    receipt, event = pending_callback
    pids = Queue()

    def perform(session, action):
        if action == "payment":
            return apply_callback(session, event)
        return cancel_booking(session, customers[0], receipt.booking_id)

    def contender():
        with Session(engine) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pids.put(session.scalar(select(func.pg_backend_pid())))
            return perform(session, second_action)

    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        initial = perform(first, first_action)
        future = executor.submit(contender)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            first.commit()
        finally:
            first.rollback()
        later = future.result(timeout=10)

    assert later.booking_state == "CANCELLED"
    if first_action == second_action:
        assert initial == later
    else:
        assert later.payment_state == "SUCCEEDED" and later.refund_status == "REQUIRED"
    with Session(engine) as check:
        booking = check.get(Booking, receipt.booking_id)
        payment = check.get(PaymentAttempt, event.attempt_id)
        cancellation = initial if first_action == "cancel" else later
        assert booking.state == "CANCELLED" and booking.cancelled_at == cancellation.cancelled_at
        assert payment.state == later.payment_state and payment.refund_status == later.refund_status
        assert check.get(Hold, receipt.hold_id).state == ("CONSUMED" if first_action == "payment" else "RELEASED")
        assert all(check.get(EventSeat, seat_id).current_hold_id is None for seat_id in seats[:2])


@pytest.fixture
def race_inventory(competing_engine):
    with Session(competing_engine) as session:
        users = [User(username=uuid4().hex, password_hash=dummy_hash) for _ in range(2)]
        session.add_all(users)
        session.flush()
        event = Event(organizer_id=users[0].id, title="Overlapping requests", venue="Hall", starts_at=datetime.now(timezone.utc))
        session.add(event)
        session.flush()
        seats = [EventSeat(event_id=event.id, label=f"B{i}", price_minor=100) for i in range(3)]
        session.add_all(seats)
        session.flush()
        result = [user.id for user in users], event.id, sorted(seat.id for seat in seats)
        session.commit()
        return result


def wait_for_blocker(engine, blocker, waiter):
    deadline = time.monotonic() + 5
    with engine.connect() as monitor:
        while time.monotonic() < deadline:
            if monitor.scalar(text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"), {"blocker": blocker, "waiter": waiter}):
                return
            time.sleep(0.01)
    pytest.fail("Expected PostgreSQL row-lock contention was not observed")


def competing_hold(engine, customer_id, event_id, seat_ids, pids):
    with Session(engine) as session:
        session.execute(text("SET LOCAL lock_timeout = '10s'"))
        pids.put(session.scalar(select(func.pg_backend_pid())))
        try:
            hold = allocate_seats(session, customer_id, event_id, seat_ids)
            result = 201, hold.id
            session.commit()
            return result
        except HTTPException as error:
            session.rollback()
            return error.status_code, None


@pytest.mark.parametrize("first_commits", [True, False])
def test_overlapping_multi_seat_requests_are_atomic(competing_engine, race_inventory, first_commits):
    engine = competing_engine
    customers, event_id, seats = race_inventory
    pids = Queue()
    with Session(engine) as first, ThreadPoolExecutor(max_workers=1) as executor:
        blocker = first.scalar(select(func.pg_backend_pid()))
        hold = allocate_seats(first, customers[0], event_id, seats[:2][::-1])
        first_id = hold.id
        future = executor.submit(competing_hold, engine, customers[1], event_id, seats[1:][::-1], pids)
        try:
            wait_for_blocker(engine, blocker, pids.get(timeout=5))
            assert not future.done()
            first.commit() if first_commits else first.rollback()
        finally:
            first.rollback()
        status, second_id = future.result(timeout=10)
    with Session(engine) as check:
        assert status == (409 if first_commits else 201)
        pointers = [check.get(EventSeat, seat_id).current_hold_id for seat_id in seats]
        assert pointers == ([first_id, first_id, None] if first_commits else [None, second_id, second_id])
        assert check.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == event_id)) == 1
        assert check.scalar(select(func.count()).select_from(HoldSeat).where(HoldSeat.event_id == event_id)) == 2


def test_reversed_input_still_locks_lowest_uuid_first(competing_engine, race_inventory):
    engine = competing_engine
    customers, event_id, seats = race_inventory
    first_pids, second_pids = Queue(), Queue()
    with Session(engine) as gate, ThreadPoolExecutor(max_workers=2) as executor:
        gate_pid = gate.scalar(select(func.pg_backend_pid()))
        gate.scalar(select(EventSeat).where(EventSeat.id == seats[1]).with_for_update())
        first = executor.submit(competing_hold, engine, customers[0], event_id, [seats[1], seats[0]], first_pids)
        try:
            first_pid = first_pids.get(timeout=5)
            wait_for_blocker(engine, gate_pid, first_pid)
            second = executor.submit(competing_hold, engine, customers[1], event_id, seats[:2], second_pids)
            # While blocked on the higher UUID, the reversed request already owns the lower row lock.
            wait_for_blocker(engine, first_pid, second_pids.get(timeout=5))
            gate.commit()
        finally:
            gate.rollback()
        first_status, first_id = first.result(timeout=10)
        second_status, _ = second.result(timeout=10)
    assert (first_status, second_status) == (201, 409)
    with Session(engine) as check:
        assert [check.get(EventSeat, seat_id).current_hold_id for seat_id in seats] == [first_id, first_id, None]
        assert check.scalar(select(func.count()).select_from(Hold).where(Hold.event_id == event_id)) == 1
