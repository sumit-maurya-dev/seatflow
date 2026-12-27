"""Add hold history and one current allocation reference per seat."""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint("event_seats_id_event_key", "event_seats", ["id", "event_id"])
    op.create_table(
        "holds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "event_id", name="holds_id_event_key"),
        sa.ForeignKeyConstraint(["customer_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("state IN ('ACTIVE', 'EXPIRED')", name="holds_state_valid"),
        sa.CheckConstraint("expires_at > created_at", name="holds_expiry_after_creation"),
    )
    op.create_table(
        "hold_seats",
        sa.Column("hold_id", sa.Uuid(), nullable=False),
        sa.Column("seat_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("price_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.PrimaryKeyConstraint("hold_id", "seat_id"),
        sa.ForeignKeyConstraint(["hold_id", "event_id"], ["holds.id", "holds.event_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["seat_id", "event_id"], ["event_seats.id", "event_seats.event_id"], ondelete="RESTRICT"),
        sa.CheckConstraint("price_minor >= 0", name="hold_seats_price_nonnegative"),
        sa.CheckConstraint("currency = 'INR'", name="hold_seats_currency_inr"),
    )
    op.add_column("event_seats", sa.Column("current_hold_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("event_seats_current_hold_fkey", "event_seats", "hold_seats",
                          ["current_hold_id", "id"], ["hold_id", "seat_id"], ondelete="RESTRICT")


def downgrade():
    op.drop_constraint("event_seats_current_hold_fkey", "event_seats", type_="foreignkey")
    op.drop_column("event_seats", "current_hold_id")
    op.drop_table("hold_seats")
    op.drop_table("holds")
    op.drop_constraint("event_seats_id_event_key", "event_seats", type_="unique")
