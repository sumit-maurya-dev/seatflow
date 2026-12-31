"""Reserve checkout keys per customer and retain the original response."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "checkout_requests",
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("hold_id", sa.Uuid(), sa.ForeignKey("bookings.hold_id", deferrable=True, initially="DEFERRED"),
                  nullable=False),
        sa.Column("scenario", sa.String(7), nullable=False),
        sa.Column("response", JSONB(), nullable=True),
        sa.PrimaryKeyConstraint("customer_id", "key"),
        sa.CheckConstraint("key ~ '^[A-Za-z0-9._:-]+$'", name="checkout_requests_key_format"),
        sa.CheckConstraint("scenario IN ('success', 'failure', 'delay')", name="checkout_requests_scenario_valid"),
    )


def downgrade():
    op.drop_table("checkout_requests")
