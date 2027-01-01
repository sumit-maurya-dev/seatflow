"""Record simulator events and guard payment, booking and hold transitions."""

from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def change_states(table, condition):
    name = f"{table}_state_valid"
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade():
    change_states("holds", "state IN ('ACTIVE', 'EXPIRED', 'CONSUMED', 'RELEASED')")
    change_states("bookings", "state IN ('PENDING', 'CONFIRMED', 'FAILED', 'EXPIRED')")
    change_states("payment_attempts", "state IN ('PENDING', 'SUCCEEDED', 'FAILED')")
    op.add_column("payment_attempts", sa.Column("refund_status", sa.String(10), nullable=False,
                                              server_default=sa.text("'NONE'")))
    op.create_check_constraint("payment_attempts_refund_valid", "payment_attempts",
                               "refund_status = 'NONE' OR (refund_status = 'REQUIRED' AND state = 'SUCCEEDED')")
    op.create_table(
        "payment_callbacks",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("attempt_id", sa.Uuid(), sa.ForeignKey("payment_attempts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("outcome", sa.String(10), nullable=False),
        sa.Column("disposition", sa.String(10), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.CheckConstraint("outcome IN ('SUCCEEDED', 'FAILED')", name="payment_callbacks_outcome_valid"),
        sa.CheckConstraint("disposition IN ('APPLIED', 'REDUNDANT', 'CONFLICT')",
                           name="payment_callbacks_disposition_valid"),
    )


def downgrade():
    # Old constraints reject incompatible data before any callback history is removed.
    change_states("payment_attempts", "state = 'PENDING'")
    change_states("bookings", "state = 'PENDING'")
    change_states("holds", "state IN ('ACTIVE', 'EXPIRED')")
    op.drop_table("payment_callbacks")
    op.drop_constraint("payment_attempts_refund_valid", "payment_attempts", type_="check")
    op.drop_column("payment_attempts", "refund_status")
