"""Separate quote-driven Paper accounts from the synthetic strategy worker."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("paper_account", sa.Column("mode", sa.String(16), nullable=False, server_default="SYNTHETIC"))
    op.create_check_constraint("paper_account_mode", "paper_account", "mode IN ('SYNTHETIC','TOSS_PAPER')")
    op.drop_constraint("source_kind", "data_source", type_="check")
    op.create_check_constraint("source_kind", "data_source", "kind IN ('SYNTHETIC','APPROVED_SAMPLE','TOSS_PAPER')")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM paper_account WHERE mode = 'TOSS_PAPER') THEN
                RAISE check_violation USING MESSAGE = 'Toss Paper accounts prevent schema downgrade';
            END IF;
        END $$
    """)
    op.drop_constraint("source_kind", "data_source", type_="check")
    op.create_check_constraint("source_kind", "data_source", "kind IN ('SYNTHETIC','APPROVED_SAMPLE')")
    op.drop_constraint("paper_account_mode", "paper_account", type_="check")
    op.drop_column("paper_account", "mode")
