from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint,
    String, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("username", name="users_username_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="events_title_not_blank"),
        CheckConstraint("length(trim(venue)) > 0", name="events_venue_not_blank"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organizer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    venue: Mapped[str] = mapped_column(String(200), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EventSeat(Base):
    __tablename__ = "event_seats"
    __table_args__ = (
        UniqueConstraint("event_id", "label", name="event_seats_event_label_key"),
        CheckConstraint("label ~ '^[A-Z0-9][A-Z0-9_-]{0,19}$'", name="event_seats_label_format"),
        CheckConstraint("price_minor >= 0", name="event_seats_price_nonnegative"),
        CheckConstraint("currency = 'INR'", name="event_seats_currency_inr"),
        UniqueConstraint("id", "event_id", name="event_seats_id_event_key"),
        ForeignKeyConstraint(
            ["current_hold_id", "id"], ["hold_seats.hold_id", "hold_seats.seat_id"],
            name="event_seats_current_hold_fkey", use_alter=True, ondelete="RESTRICT",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    event_id: Mapped[UUID] = mapped_column(ForeignKey("events.id", ondelete="RESTRICT"), nullable=False)
    label: Mapped[str] = mapped_column(String(20), nullable=False)
    price_minor: Mapped[int] = mapped_column(nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR", server_default=text("'INR'"))
    current_hold_id: Mapped[UUID | None] = mapped_column(nullable=True)


class Hold(Base):
    __tablename__ = "holds"
    __table_args__ = (
        UniqueConstraint("id", "event_id", name="holds_id_event_key"),
        CheckConstraint("state IN ('ACTIVE', 'EXPIRED', 'CONSUMED', 'RELEASED')", name="holds_state_valid"),
        CheckConstraint("expires_at > created_at", name="holds_expiry_after_creation"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    event_id: Mapped[UUID] = mapped_column(ForeignKey("events.id", ondelete="RESTRICT"), nullable=False)
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seats: Mapped[list["HoldSeat"]] = relationship(order_by="HoldSeat.seat_id")


class HoldSeat(Base):
    __tablename__ = "hold_seats"
    __table_args__ = (
        ForeignKeyConstraint(["hold_id", "event_id"], ["holds.id", "holds.event_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["seat_id", "event_id"], ["event_seats.id", "event_seats.event_id"], ondelete="RESTRICT"),
        CheckConstraint("price_minor >= 0", name="hold_seats_price_nonnegative"),
        CheckConstraint("currency = 'INR'", name="hold_seats_currency_inr"),
    )

    hold_id: Mapped[UUID] = mapped_column(primary_key=True)
    seat_id: Mapped[UUID] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(nullable=False)
    price_minor: Mapped[int] = mapped_column(nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        UniqueConstraint("hold_id", name="bookings_hold_key"),
        CheckConstraint("state IN ('PENDING', 'CONFIRMED', 'FAILED', 'EXPIRED', 'CANCELLED')",
                        name="bookings_state_valid"),
        CheckConstraint("(state = 'CANCELLED') = (cancelled_at IS NOT NULL)", name="bookings_cancellation_valid"),
        CheckConstraint("total_minor >= 0", name="bookings_total_nonnegative"),
        CheckConstraint("currency = 'INR'", name="bookings_currency_inr"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    hold_id: Mapped[UUID] = mapped_column(ForeignKey("holds.id", ondelete="RESTRICT"))
    state: Mapped[str] = mapped_column(String(10))
    total_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentAttempt(Base):
    __tablename__ = "payment_attempts"
    __table_args__ = (
        UniqueConstraint("booking_id", name="payment_attempts_booking_key"),
        CheckConstraint("state IN ('PENDING', 'SUCCEEDED', 'FAILED')", name="payment_attempts_state_valid"),
        CheckConstraint("refund_status = 'NONE' OR (refund_status = 'REQUIRED' AND state = 'SUCCEEDED')",
                        name="payment_attempts_refund_valid"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="RESTRICT"))
    state: Mapped[str] = mapped_column(String(10))
    refund_status: Mapped[str] = mapped_column(String(10), server_default=text("'NONE'"))


class PaymentCallback(Base):
    __tablename__ = "payment_callbacks"
    __table_args__ = (
        CheckConstraint("outcome IN ('SUCCEEDED', 'FAILED')", name="payment_callbacks_outcome_valid"),
        CheckConstraint("disposition IN ('APPLIED', 'REDUNDANT', 'CONFLICT')",
                        name="payment_callbacks_disposition_valid"),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(ForeignKey("payment_attempts.id", ondelete="RESTRICT"))
    outcome: Mapped[str] = mapped_column(String(10))
    disposition: Mapped[str] = mapped_column(String(10))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"))


class CheckoutRequest(Base):
    __tablename__ = "checkout_requests"
    __table_args__ = (
        CheckConstraint("key ~ '^[A-Za-z0-9._:-]+$'", name="checkout_requests_key_format"),
        CheckConstraint("scenario IN ('success', 'failure', 'delay')", name="checkout_requests_scenario_valid"),
    )

    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    # Claim the key first. The booking for this hold must exist by commit.
    hold_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.hold_id", deferrable=True, initially="DEFERRED"))
    scenario: Mapped[str] = mapped_column(String(7))
    response: Mapped[dict | None] = mapped_column(JSONB)
