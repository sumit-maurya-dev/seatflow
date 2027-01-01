"""Record the first cancellation time and allow cancelled bookings."""

from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bookings", sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("bookings_state_valid", "bookings", type_="check")
    op.create_check_constraint("bookings_state_valid", "bookings",
                               "state IN ('PENDING', 'CONFIRMED', 'FAILED', 'EXPIRED', 'CANCELLED')")
    op.create_check_constraint("bookings_cancellation_valid", "bookings",
                               "(state = 'CANCELLED') = (cancelled_at IS NOT NULL)")


def downgrade():
    # Reject incompatible rows before removing their cancellation timestamps.
    op.drop_constraint("bookings_state_valid", "bookings", type_="check")
    op.create_check_constraint("bookings_state_valid", "bookings",
                               "state IN ('PENDING', 'CONFIRMED', 'FAILED', 'EXPIRED')")
    op.drop_constraint("bookings_cancellation_valid", "bookings", type_="check")
    op.drop_column("bookings", "cancelled_at")
