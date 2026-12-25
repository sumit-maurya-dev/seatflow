"""Add event seats with fixed INR prices in paise."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "event_seats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(20), nullable=False),
        sa.Column("price_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), server_default=sa.text("'INR'"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("event_id", "label", name="event_seats_event_label_key"),
        sa.CheckConstraint("label ~ '^[A-Z0-9][A-Z0-9_-]{0,19}$'", name="event_seats_label_format"),
        sa.CheckConstraint("price_minor >= 0", name="event_seats_price_nonnegative"),
        sa.CheckConstraint("currency = 'INR'", name="event_seats_currency_inr"),
    )


def downgrade():
    op.drop_table("event_seats")
