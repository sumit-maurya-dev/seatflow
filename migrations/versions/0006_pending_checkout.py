"""Record one pending booking per hold and one payment attempt per booking."""

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bookings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("hold_id", sa.Uuid(), sa.ForeignKey("holds.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.UniqueConstraint("hold_id", name="bookings_hold_key"),
        sa.CheckConstraint("state = 'PENDING'", name="bookings_state_valid"),
        sa.CheckConstraint("total_minor >= 0", name="bookings_total_nonnegative"),
        sa.CheckConstraint("currency = 'INR'", name="bookings_currency_inr"),
    )
    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.UniqueConstraint("booking_id", name="payment_attempts_booking_key"),
        sa.CheckConstraint("state = 'PENDING'", name="payment_attempts_state_valid"),
    )


def downgrade():
    op.drop_table("payment_attempts")
    op.drop_table("bookings")
