from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, field_validator


class Registration(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[a-z0-9_]+$")
    password: SecretStr = Field(min_length=12, max_length=128)

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=200)
    venue: str = Field(min_length=1, max_length=200)
    starts_at: AwareDatetime


class EventResponse(EventInput):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organizer_id: UUID


class SeatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=20, pattern=r"^[A-Z0-9][A-Z0-9_-]{0,19}$")
    price_minor: int = Field(strict=True, ge=0, le=2_147_483_647)
    currency: Literal["INR"] = "INR"

    @field_validator("label", mode="before")
    @classmethod
    def normalize_label(cls, value):
        return value.strip().upper() if isinstance(value, str) else value


class SeatResponse(SeatInput):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID


class SeatAvailabilityResponse(SeatResponse):
    available: bool


class HoldInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MultiSeatHoldInput(HoldInput):
    seat_ids: list[UUID] = Field(min_length=1, max_length=20)

    @field_validator("seat_ids")
    @classmethod
    def unique_seats(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("seat_ids must be unique")
        return value


class HoldSeatResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seat_id: UUID
    price_minor: int
    currency: Literal["INR"]


class HoldResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    event_id: UUID
    state: Literal["ACTIVE", "EXPIRED", "CONSUMED", "RELEASED"]
    created_at: AwareDatetime
    expires_at: AwareDatetime
    seats: list[HoldSeatResponse]


PaymentScenario = Literal["success", "failure", "delay"]


class CheckoutInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: PaymentScenario


class SimulatedPayment(BaseModel):
    event_id: UUID | None = None
    attempt_id: UUID
    amount_minor: int
    currency: Literal["INR"]
    outcome: Literal["SUCCEEDED", "FAILED", "DELAYED"]


BookingState = Literal["PENDING", "CONFIRMED", "FAILED", "EXPIRED", "CANCELLED"]
PaymentState = Literal["PENDING", "SUCCEEDED", "FAILED"]


class CancellationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookingSeatResponse(HoldSeatResponse):
    label: str


class BookingResponse(BaseModel):
    booking_id: UUID
    hold_id: UUID
    event_id: UUID
    event_title: str
    venue: str
    starts_at: AwareDatetime
    created_at: AwareDatetime
    hold_expires_at: AwareDatetime
    cancelled_at: AwareDatetime | None
    booking_state: BookingState
    payment_state: PaymentState
    refund_status: Literal["NONE", "REQUIRED"]
    total_minor: int
    currency: Literal["INR"]
    seats: list[BookingSeatResponse]


class CheckoutResponse(BaseModel):
    booking_id: UUID
    hold_id: UUID
    expires_at: AwareDatetime
    booking_state: BookingState
    payment_state: PaymentState
    simulation: SimulatedPayment


class CallbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    attempt_id: UUID
    amount_minor: int = Field(strict=True, ge=0, le=20 * 2_147_483_647)
    currency: Literal["INR"]
    outcome: Literal["SUCCEEDED", "FAILED"]


class CallbackResponse(BaseModel):
    event_id: UUID
    attempt_id: UUID
    booking_id: UUID
    disposition: Literal["APPLIED", "DUPLICATE", "REDUNDANT", "CONFLICT"]
    booking_state: BookingState
    payment_state: PaymentState
    refund_status: Literal["NONE", "REQUIRED"]
