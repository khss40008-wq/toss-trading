"""Isolate broker daily captures and their retention evidence."""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "toss_daily_snapshot",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("capture_hash", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("rights_version", sa.String(128), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retention_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("candles_json", sa.JSON(), nullable=False),
        sa.UniqueConstraint("capture_hash", name="uq_toss_daily_capture"),
        sa.CheckConstraint("retention_until > collected_at", name="toss_daily_retention"),
    )
    op.execute("""
        CREATE TRIGGER toss_daily_snapshot_immutable BEFORE UPDATE ON toss_daily_snapshot
        FOR EACH ROW EXECUTE FUNCTION reject_immutable_change()
    """)


def downgrade() -> None:
    op.drop_table("toss_daily_snapshot")
